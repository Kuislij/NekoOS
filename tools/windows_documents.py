"""Reference saves with the two approved Windows editor fixtures. No user paths in reports."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

NAMES = ('Письмо 1.TxT', 'описание.TXT', 'Field notes.txt')
CONTENT = b'changed'
SOURCES = {'documents/' + s for s in ('direct.c', 'swap.c', 'document.h')}
APPROVED = {
    'x86': {'Direct.exe': '012088584ab44d5506021f0d97c95e86116754956834d8c1982068cdfde9d045',
            'Swap.exe': '4c5de40c858297353d3b51a49b14b37d10acd91a047913e8be56f97e16c2b66f'},
    'x64': {'Direct.exe': 'c7cbade7c367505b489bd23fd6092fb410eaedc73aed3dfae2486df6932e9bc5',
            'Swap.exe': '93b0aaa464058ad7d27bb1b24f6fe55bcf8cd76f27c885ef4f70996a3a0a5df3'},
}
FIELDS = ('exit', 'parent_neighbor', 'child_neighbor', 'opened', 'written', 'flushed', 'closed',
          'replaced', 'reopened', 'error')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path, limit=1024**2):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= limit, 'Unsafe fixture')
    with path.open('rb') as f:
        data = f.read(limit + 1)
    require(len(data) <= limit, 'Fixture too big')
    return data


def fixture(root, kit):
    manifest = json.loads(read(kit / 'manifest.json'))
    require(set(manifest) == {'schema', 'suite', 'compiler', 'sdk', 'sources', 'binaries'}
            and manifest['schema'] == 1 and manifest['suite'] == 'neko-documents-1'
            and set(manifest['sources']) == SOURCES and manifest['binaries'] == APPROVED
            and all(re.fullmatch(r'[0-9.]{4,40}', manifest[k]) for k in ('compiler', 'sdk')),
            'Unreviewed Windows editor fixture')
    for s in SOURCES:
        require(sha(read(root / 'compat/windows/probes' / s)) == manifest['sources'][s], 'Editor source changed')
    return manifest


def editor(kit, arch, exe):
    digest = APPROVED[arch][exe]
    data = read(kit / arch / 'kit' / exe)
    require(sha(data) == digest, 'Editor binary differs from the reviewed build')
    return data


def parse(data):
    require(re.fullmatch(rb'DOC1(?: [0-9]{1,10}){10}\n', data), 'Invalid editor status')
    result = dict(zip(FIELDS, map(int, data.split()[1:]), strict=True))
    require(all(result[name] in (0, 1) for name in FIELDS[1:-1]) and result['error'] <= 2**32 - 1,
            'Invalid editor flags')
    return result


def success(exe):
    return dict(exit=0, parent_neighbor=0, child_neighbor=0, opened=1, written=1, flushed=1, closed=1,
                replaced=int(exe == 'Swap.exe'), reopened=1, error=0)


def expected():
    return [dict(arch=arch, exe=exe, name=name, status=success(exe), document=sha(CONTENT))
            for arch in APPROVED for exe in APPROVED[arch] for name in NAMES]


def verify(data):
    require(data['environment'] == 'windows-host' and data['filesystem'] == 'NTFS' and
            re.fullmatch(r'[0-9.]{5,32}', data['version']) and data['fixture']['binaries'] == APPROVED
            and data['schema'] == 1 and data['result'] == 'passed'
            and json.dumps(data['cases'], sort_keys=True) == json.dumps(expected(), sort_keys=True),
            'Incomplete Windows editor reference')


def windows(args):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from windows_trace import ntfs_directory
    work = ntfs_directory(args.work)
    target = args.kit / 'reference.json'
    require(not os.path.lexists(target), 'Use a fresh kit')
    root = Path(__file__).resolve().parents[1]
    manifest = fixture(root, args.kit)
    results = []
    for case in expected():
        arch, exe, name = (case[k] for k in ('arch', 'exe', 'name'))
        with tempfile.TemporaryDirectory(prefix='neko-editor-', dir=work) as folder:
            base = Path(folder)
            binary = base / exe
            binary.write_bytes(editor(args.kit, arch, exe))
            source = base / name
            status = base / 'result.log'
            source.write_bytes('начало'.encode())
            child = subprocess.run([binary, '--batch', name, status, CONTENT.decode()], stdin=subprocess.DEVNULL,
                                   cwd=base, capture_output=True, timeout=40)
            record = parse(read(status, 256))
            require(child.returncode == 0 and record == success(exe) and set(base.iterdir()) == {binary, source, status},
                    f'Unexpected save for {arch}/{exe}: {record}')
            results.append(dict(arch=arch, exe=exe, name=name, status=record, document=sha(read(source))))
    data = dict(schema=1, result='passed', environment='windows-host', filesystem='NTFS',
                version='.'.join(map(str, sys.getwindowsversion()[:3])), fixture=manifest, cases=results)
    verify(data)
    with target.open('x', encoding='utf-8', newline='\n') as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    print('NEKO_EDITOR_WINDOWS', data['version'], len(results), 'saves')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    reference = commands.add_parser('windows')
    reference.add_argument('--kit', type=Path, required=True)
    reference.add_argument('--work', type=Path, required=True)
    check = commands.add_parser('verify')
    check.add_argument('report', type=Path)
    args = parser.parse_args()
    if args.operation == 'windows':
        windows(args)
    else:
        verify(json.loads(read(args.report)))
        print('NEKO_EDITOR_REFERENCE_MATCH')


if __name__ == '__main__':
    main()
