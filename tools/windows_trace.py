"""Replay traces from the same x86/x64 Windows fixtures. Standard library only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SUITE = 'neko-trace-1'
ARCHES = ('x86', 'x64')
CASES = ('exclusive', 'read', 'read_write', 'delete', 'all')
FILES = 'hold open_delete replace valid held_bytes path_bytes temp_bytes close retry final_bytes final_temp'.split()
SYNC = ('spawn valid ready timeout alive start first both priority reset after_reset pending release joined '
        'process exit child_timeout child_ready child_start left right child_release close').split()
ORDER = [f'{case}.{step}' for case in CASES for step in FILES] + ['sync.' + step for step in SYNC]
SOURCES = ('fixture.h', 'trace.c')
LABELS = {'windows-host': 'NTFS', 'wine': 'ext4', 'neko': 'ext4'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(payload):
    return hashlib.sha256(payload).hexdigest()


def read(path):
    def fields(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), 'Повторяющийся ключ JSON')
        return obj

    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 4 * 1024**2,
            'Нужен обычный файл отчёта до 4 МиБ')
    return json.loads(path.read_bytes(), object_pairs_hook=fields)


def number(n):
    return type(n) is int and 0 <= n <= 0xffffffff


def check_fixture(meta):
    require(set(meta) == {'schema', 'suite', 'compiler', 'sdk', 'sources', 'binaries'}
            and number(meta['schema']) and meta['schema'] == 1 and meta['suite'] == SUITE
            and all(re.fullmatch(r'[0-9.]{3,48}', meta[k]) for k in ('compiler', 'sdk'))
            and set(meta['sources']) == set(SOURCES) and set(meta['binaries']) == set(ARCHES),
            'Неизвестный комплект Trace.exe')
    hashes = list(meta['sources'].values())
    for spec in meta['binaries'].values():
        require(set(spec) == {'Trace.exe'}, 'Нужна только тестовая программа Trace.exe')
        hashes.append(spec['Trace.exe'])
    require(all(re.fullmatch(r'[0-9a-f]{64}', value) for value in hashes), 'Неверная сумма SHA-256')


def check_trace(row):
    require(set(row) == {'arch', 'round', 'events', 'final'} and row['arch'] in ARCHES and number(row['round'])
            and isinstance(row['events'], list) and len(row['events']) <= len(ORDER) + 1
            and isinstance(row['final'], list) and len(row['final']) == 2 * len(CASES)
            and all(number(n) and n <= 3 for n in row['final']), 'Неверная запись измерения')
    for event in row['events']:
        require(isinstance(event, list) and len(event) == 3 and event[0] in ORDER
                and number(event[1]) and number(event[2]), 'Неизвестное событие или код')


def check_report(report):
    require(set(report) == {'schema', 'suite', 'environment', 'platform', 'filesystem', 'fixture',
                            'repetitions', 'runs'} and number(report['schema']) and report['schema'] == 1
            and report['suite'] == SUITE and report['environment'] in LABELS
            and report['filesystem'] == LABELS[report['environment']]
            and re.fullmatch(r'[a-zA-Z0-9._+ -]{1,64}', report['platform']), 'Неверные сведения о среде')
    check_fixture(report['fixture'])
    count = report['repetitions']
    require(number(count) and 1 <= count <= 30 and isinstance(report['runs'], list)
            and len(report['runs']) == len(ARCHES) * count, 'Пропущен запуск EXE')
    for i, row in enumerate(report['runs']):
        check_trace(row)
        require((row['arch'], row['round']) == (ARCHES[i // count], i % count + 1),
                'Нарушена последовательность запусков')


def ordered(row):
    # Only the two independent pipe messages commute. Neither may disappear.
    events = row['events'].copy()
    i = ORDER.index('sync.left')
    if [v[0] for v in events[i:i+2]] == ['sync.right', 'sync.left']:
        events[i:i+2] = events[i:i+2][::-1]
    return events


def complete(row):
    return [v[0] for v in ordered(row)] == ORDER


def compare(reference, candidate):
    check_report(reference)
    check_report(candidate)
    require(all(complete(r) for r in reference['runs']), 'Неполная последовательность событий в эталоне')
    require(reference['repetitions'] == candidate['repetitions'], 'Разное число повторов')
    for arch in ARCHES:
        before, after = (r['fixture']['binaries'][arch]['Trace.exe'] for r in (reference, candidate))
        if before != after:
            return dict(status='incomparable', arch=arch, step='Trace.exe', expected=before, observed=after)
    require(reference['fixture'] == candidate['fixture'], 'Не совпадает происхождение EXE')
    checked = 0
    for left, right in zip(reference['runs'], candidate['runs']):
        locus = dict(arch=left['arch'], round=left['round'])
        expected, observed = ordered(left), ordered(right)
        for i in range(max(len(expected), len(observed))):
            a = expected[i] if i < len(expected) else None
            b = observed[i] if i < len(observed) else None
            if not a or not b or a[0] != b[0]:
                return dict(status='incomplete', **locus, step=(a or b)[0], expected=a, observed=b)
            # With only one signal guaranteed, either object may be first.
            # Once both are signalled, sync.priority must still match exactly.
            race = a[0] == 'sync.first' and all(v[1] in (0, 1) and v[2] == 0 for v in (a, b))
            if a != b and not race:
                return dict(status='different', **locus, step=a[0], expected=a, observed=b,
                            same_final_bytes=left['final'] == right['final'])
            checked += 1
        if left['final'] != right['final']:
            return dict(status='different', **locus, step='final', expected=left['final'], observed=right['final'])
    return dict(status='match', events=checked, runs=len(reference['runs']))


def classify(path):
    if not os.path.lexists(path):
        return 0
    require(not path.is_symlink() and path.is_file(), 'Неожиданный тип тестового файла')
    with path.open('rb') as stream:
        return {b'old!': 1, b'new!': 2}.get(stream.read(5), 3)


def run_one(base, work, meta, arch, repetition, mode):
    source = base / arch / 'kit/Trace.exe'
    require(source.is_file() and not source.is_symlink() and source.stat().st_size <= 2**20, 'Неверный Trace.exe')
    binary = source.read_bytes()
    require(sha(binary) == meta['binaries'][arch]['Trace.exe'], 'Изменился тестовый EXE')
    with tempfile.TemporaryDirectory(prefix='neko-trace-', dir=work) as directory:
        cwd = Path(directory)
        (cwd / '.neko-test-root').write_bytes(b'NekoOS QA 1')
        exe = cwd / 'Trace.exe'
        exe.write_bytes(binary)
        args = [str(exe), '--qa']
        env = None
        if mode == 'wine':
            env = {k: os.environ[k] for k in ('DISPLAY', 'XAUTHORITY', 'HOME', 'XDG_RUNTIME_DIR') if k in os.environ}
            env.update(PATH='/usr/bin', LANG='C.UTF-8', LC_ALL='C.UTF-8', WINEDEBUG='-all',
                       WINEPREFIX=str(work / ('wine-' + arch)),
                       WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=')
            args = ['/usr/bin/wine', *args]
        elif mode == 'neko':
            status = cwd / 'status.json'
            args = ['/usr/local/bin/neko', 'run', '--profile', 'trace-' + arch, '--status', str(status), '--', *args]
        child = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
        require(child.returncode == 0, f'Trace.exe {arch} · {mode} · exit {child.returncode}')
        if mode == 'neko':
            require(read(status) == dict(schema=1, kind='program', win32=0, shell=0), 'Неверный статус neko run')
        events = []
        for line in child.stdout.decode('ascii').splitlines():
            case, step, outcome, error = line.split()
            events.append([case + '.' + step, int(outcome), int(error)])
        final = [classify(cwd / name) for n in range(len(CASES)) for name in (f'doc{n}.bin', f'new{n}.tmp')]
        row = dict(arch=arch, round=repetition, events=events, final=final)
        check_trace(row)
        require(complete(row) and sha(exe.read_bytes()) == sha(binary), 'Изменённый EXE или неполный протокол')
        return row


def capture(base, work, environment, platform, repetitions):
    meta = read(base / 'manifest.json')
    check_fixture(meta)
    result = dict(schema=1, suite=SUITE, environment=environment, filesystem=LABELS[environment],
                  platform=platform, fixture=meta, repetitions=repetitions, runs=[])
    for arch in ARCHES:
        for number_ in range(1, repetitions + 1):
            row = run_one(base, work, meta, arch, number_, environment)
            result['runs'].append(row)
            if environment != 'windows-host':
                print('NEKO_TRACE_EVENT', environment, json.dumps(row, separators=(',', ':')), flush=True)
    check_report(result)
    return result


def ntfs_directory(directory):
    import ctypes
    require(sys.platform == 'win32', 'Эталон нужно снять на Windows')
    work = directory.resolve(strict=True)
    fs = ctypes.create_unicode_buffer(64)
    require(work.is_dir() and ctypes.windll.kernel32.GetDriveTypeW(work.anchor) == 3 and
            ctypes.windll.kernel32.GetVolumeInformationW(work.anchor, None, 0, None, None, None, fs, len(fs))
            and fs.value == 'NTFS', 'Для эталона нужен временный каталог на локальном NTFS')
    return work


def windows(args):
    work = ntfs_directory(args.work)
    path = args.kit / 'reference.json'
    require(not os.path.lexists(path), 'Для нового эталона укажите новый комплект')
    meta = read(args.kit / 'manifest.json')
    check_fixture(meta)
    for name in SOURCES:
        local = Path(__file__).resolve().parents[1] / 'compat/windows/probes' / name
        require(sha(local.read_bytes()) == meta['sources'][name], 'Исходник отличается от комплекта')
    version = '.'.join(str(n) for n in sys.getwindowsversion()[:3])
    result = capture(args.kit, work, 'windows-host', version, args.repetitions)
    require(result['fixture'] == meta, 'Комплект изменился во время проверки')
    with path.open('x', encoding='utf-8', newline='\n') as output:
        json.dump(result, output, separators=(',', ':'))
        output.write('\n')
    print('NEKO_TRACE_WINDOWS', version, len(result['runs']), 'runs')


def guest(args):
    require(sys.platform == 'linux' and os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}
            and Path(__file__).resolve() == Path('/mnt/windows_trace.py')
            and Path('/sys/block/vdb/ro').read_text().strip() == '1', 'Only in an offline QA guest')
    work = Path.home() / ('trace-' + args.mode)
    work.mkdir(mode=0o700)
    fs = subprocess.check_output(['findmnt', '-n', '-o', 'FSTYPE', '-T', work], text=True).strip()
    require(fs == 'ext4', 'Expected a private guest filesystem')
    version = subprocess.check_output(['wine', '--version'], text=True).strip()
    result = capture(Path('/mnt'), work, args.mode, version, args.repetitions)
    print('NEKO_TRACE_RUNTIME', args.mode, result['platform'], flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest='operation', required=True)
    ref = sub.add_parser('windows')
    ref.add_argument('--kit', type=Path, required=True, help='trusted output of Build-WindowsProbes.ps1 -Trace')
    ref.add_argument('--work', type=Path, required=True, help='existing local NTFS directory for temporary files')
    live = sub.add_parser('guest')
    live.add_argument('mode', choices=('wine', 'neko'))
    for p in (ref, live):
        p.add_argument('--repetitions', type=int, default=6, choices=range(1, 31))
    diff = sub.add_parser('compare')
    diff.add_argument('reference', type=Path)
    diff.add_argument('candidate', type=Path)
    args = parser.parse_args(argv)
    if args.operation == 'compare':
        result = compare(read(args.reference), read(args.candidate))
        print(json.dumps(result, ensure_ascii=False))
        return {'match': 0, 'different': 1}.get(result['status'], 2)
    (windows if args.operation == 'windows' else guest)(args)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, KeyError, TypeError, IndexError, ValueError, RecursionError, subprocess.SubprocessError) as error:
        print('NEKO_TRACE_ERROR', error, file=sys.stderr)
        sys.exit(2)
