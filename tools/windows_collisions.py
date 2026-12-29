"""Reference for two independent programs using the same event and setting names."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import windows_pair as pair
from windows_pair import require

SUITE = 'neko-collisions-1'
GAUGE = 'Gauge.exe'
DIGEST = 'b6e3a403a527ec0c890b4a001e161951deebdbdd2a99b0d0413f1231eebef849'
APPROVED = {**pair.APPROVED, GAUGE: DIGEST}
SOURCES = (*pair.SOURCES, 'gauge/gauge.c')


def check_reference(record, root):
    numbers = record['documents']
    require(len(numbers) == 2 and all(type(n) is int and 0 < n < 2**31 for n in numbers)
            and numbers[0] != numbers[1], 'Two distinct sample documents required')
    expected_meta = dict(schema=1, suite=SUITE, compiler='19.44.35228.0', sdk='10.0.26100.0',
                         sources={n: pair.sha((root / 'compat/windows/probes' / n).read_bytes())
                                  for n in SOURCES}, binaries={'x64': APPROVED})
    reference = dict(schema=1, suite=SUITE, environment='windows-host', filesystem='NTFS',
                     windows='10.0.26300', independent='distinct-names', fixture=expected_meta,
                     documents=numbers, steps=expected(numbers))
    require(json.dumps(record, sort_keys=True) == json.dumps(reference, sort_keys=True),
            'Wrong collision reference, program or outcome')
    return numbers


def fixture(folder, root):
    meta = json.loads((folder / 'manifest.json').read_bytes())
    require(meta['schema'] == 1 and meta['suite'] == SUITE and meta['binaries'] == {'x64': APPROVED}
            and meta['sources'] == {n: pair.sha((root / 'compat/windows/probes' / n).read_bytes())
                                    for n in SOURCES}, 'Unreviewed collision fixtures')
    programs = {}
    for name, digest in APPROVED.items():
        path = folder / 'x64/kit' / name
        require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 65536, 'Invalid test file')
        data = path.read_bytes()
        require(pair.sha(data) == digest, 'Different test executable')
        programs[name] = data
    return meta, programs


def expected(numbers):
    rows = pair.expected(numbers)
    # First test for a leak using the shared namespace. The editor must
    # continue to receive its own requests after the control exits.
    return [rows[6], dict(role='M', profile='shared-event', exit=74),
            dict(role='M', profile='independent', exit=0), dict(role='N', profile='independent', exit=0),
            rows[11], rows[8], rows[9], rows[10],
            dict(role='M', profile='shared-key', exit=66), rows[11]]


def exercise(editor, gauge):
    steps = editor.steps

    def meter(mode, source, code):
        command, options = gauge(mode, source)
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, **options)
        require(not result.stdout and not result.stderr and result.returncode == code,
                f'Unexpected gauge result in {source} ({result.returncode} instead of {code})')
        steps.append(dict(role=mode, profile=source, exit=code))

    with editor.program('A') as owner:
        require(owner.ready() == 125, 'Wrong starting scale')
        steps.append(dict(role='A', ready=125, events=owner.rows.copy()))
        meter('M', 'shared-event', 74)
        meter('M', 'independent', 0)
        meter('N', 'independent', 0)
        require(owner.process.poll() is None, 'Foreign event reached the editor')
        require(editor.once('R') == [['scale', 125]], 'Foreign key reached the editor')
        editor.once('S', data=pair.packet(0))
        steps.append(owner.finish())
    editor.released()
    meter('M', 'shared-key', 66)
    editor.once('R')
    require(steps == expected(editor.numbers), 'Wrong order, setting or document')
    return steps


def windows(folder, work):
    from windows_trace import ntfs_directory
    import winreg
    base = ntfs_directory(work)
    meta, programs = fixture(folder, Path(__file__).resolve().parents[1])
    output = folder / 'reference.json'
    require(not os.path.lexists(output), 'Choose a new test directory')
    numbers = [secrets.randbelow(2**30) + 1, secrets.randbelow(2**30) + 2**30]
    with tempfile.TemporaryDirectory(prefix='neko-gauge-', dir=base) as tmp, \
            pair.temporary_scope() as token, pair.temporary_scope() as other:
        require(other != token, 'Expected distinct test names')
        binary = programs.pop(GAUGE)
        cwd = pair.prepare(Path(tmp), programs, numbers)
        with (cwd / GAUGE).open('xb') as f:
            f.write(binary)
        opts = dict(cwd=cwd, creationflags=subprocess.CREATE_NO_WINDOW)

        def launch(wire):
            return [str(cwd / 'Desk.exe'), wire], opts

        def gauge(mode, source):
            # Windows shares a user's named events and HKCU by default.
            # Use two random names for the independent positive case on NT.
            name = other if source == 'independent' else token
            return [str(cwd / GAUGE), name + '-' + mode], opts

        rows = exercise(pair.Scenario(launch, token, numbers), gauge)
        pair.unchanged(cwd, numbers)
        require(pair.sha((cwd / GAUGE).read_bytes()) == DIGEST, 'Changed gauge')
        for scope, amount in ((token, 125), (other, 200)):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Software\\NekoDesk-QA-' + scope) as key:
                require(winreg.QueryValueEx(key, 'Scale') == (amount, winreg.REG_DWORD), 'Wrong final value')
    require(not Path(tmp).exists(), 'Temporary documents left behind')
    record = dict(schema=1, suite=SUITE, environment='windows-host', filesystem='NTFS',
                  windows='.'.join(str(n) for n in sys.getwindowsversion()[:3]),
                  independent='distinct-names', fixture=meta, documents=numbers, steps=rows)
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(record, stream, indent=2)
        stream.write('\n')
    print('NEKO_COLLISIONS_WINDOWS', len(rows), 'steps')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--kit', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    windows(args.kit, args.work)
