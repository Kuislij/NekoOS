"""Windows reference for the two original x64 NekoOS QA programs. No user files are accepted."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import time

SUITE = 'neko-native-1'
NAMES = ('Upper.exe', 'Append.exe')
SOURCES = ('native/io.h', 'native/upper.c', 'native/append.c')
NOTE = b'saved by Win32\n'
ERROR = b'operation failed\n'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def scenarios(challenge):
    """Only these generated inputs, including the challenge, are published."""
    require(len(challenge) == 32 and bytes.fromhex(challenge).hex() == challenge, 'Bad challenge')
    sample = b'NekoOS\n' + 'Первая строка\n'.encode()
    extra = b'NekoOS\n' + challenge.encode() + b'\n'
    return [
        ('stream', 'Upper.exe', b'abc\x00NekoOS \xff\n', None, None),
        ('more', 'Filter 02.exe', bytes(range(256)) * 3 + bytes.fromhex(challenge), None, None),
        ('empty', 'Upper.exe', b'', None, None),
        ('edit', 'Append.exe', b'', 'Первый документ.txt', sample),
        ('another', 'Editor 02.exe', b'', 'Запись 02.txt', extra),
        ('missing', 'Append.exe', b'', 'Отсутствует.txt', None),
        ('readonly', 'Append.exe', b'', 'Просмотр.txt', sample),
        ('unmarked', 'Append.exe', b'', 'Образец.txt', b'leave alone\n'),
    ]


def expected(case, stream, document):
    if case in ('stream', 'more'):
        return 0x12000000 | len(stream), stream.upper(), b'', None
    if case in ('edit', 'another'):
        return 0x23000000 | len(document + NOTE), b'verified\n', b'', document + NOTE
    code = {'empty': 38, 'missing': 2, 'readonly': 5, 'unmarked': 13}[case]
    return 0x41000000 | code, b'', ERROR, document


def observed(code, stdout, stderr, doc):
    return dict(exit=code, stdout_sha256=sha(stdout), stderr_sha256=sha(stderr),
                document_sha256=None if doc is None else sha(doc))


def fixture(kit, root):
    meta = json.loads((kit / 'manifest.json').read_bytes())
    require(meta['schema'] == 1 and meta['suite'] == SUITE and set(meta['sources']) == set(SOURCES)
            and set(meta['binaries']) == {'x64'} and set(meta['binaries']['x64']) == set(NAMES),
            'Expected the original x64 pair')
    for src in SOURCES:
        check = (root / 'compat/windows/probes' / src).read_bytes()
        require(sha(check) == meta['sources'][src], 'Changed probe source')
    binaries = {}
    for name in NAMES:
        path = kit / 'x64/kit' / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2**20, 'Invalid fixture file')
        binaries[name] = path.read_bytes()
        require(sha(binaries[name]) == meta['binaries']['x64'][name], 'Changed binary')
    return meta, binaries


def windows(kit, parent):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from windows_trace import ntfs_directory
    work = ntfs_directory(parent)
    output = kit / 'reference.json'
    require(not os.path.lexists(output), 'Use a new kit for a new reference')
    meta, programs = fixture(kit, Path(__file__).resolve().parents[1])
    challenge = secrets.token_hex(16)
    version = '.'.join(str(n) for n in sys.getwindowsversion()[:3])
    data = dict(schema=1, suite=SUITE, environment='windows-host', windows=version, filesystem='NTFS',
                fixture=meta, challenge=challenge, cases={})
    for case, filename, stream, title, document in scenarios(challenge):
        source = NAMES[int(title is not None)]
        with tempfile.TemporaryDirectory(prefix='neko-native-', dir=work) as directory:
            cwd = Path(directory)
            exe = cwd / filename
            exe.write_bytes(programs[source])
            args = [str(exe)]
            doc = cwd / 'Docs' / title if title else None
            if doc:
                doc.parent.mkdir()
                args.append('Docs\\' + title)
                if document is not None:
                    doc.write_bytes(document)
                if case == 'readonly':
                    doc.chmod(stat.S_IREAD)
            try:
                start = time.monotonic_ns()
                child = subprocess.run(args, cwd=cwd, input=stream, capture_output=True, timeout=15)
                duration = (time.monotonic_ns() - start) // 1000
                final = doc.read_bytes() if doc and doc.is_file() else None
            finally:
                if case == 'readonly':
                    doc.chmod(stat.S_IWRITE | stat.S_IREAD)
            result = observed(child.returncode, child.stdout, child.stderr, final)
            require(result == observed(*expected(case, stream, document)), f'{case} failed with {result}')
            require(exe.read_bytes() == programs[source], 'Test changed the Windows program')
            data['cases'][case] = dict(program=source, filename=filename, input_hex=stream.hex(), title=title,
                                       initial_hex=None if document is None else document.hex(),
                                       elapsed_us=duration, **result)
            print('NEKO_WIN32_REFERENCE', case, hex(child.returncode), flush=True)
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write('\n')


def pipe_reference(kit, parent):
    """Confirm synchronous binary delivery before EOF using the same audited Upper.exe."""
    from concurrent.futures import ThreadPoolExecutor
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from windows_trace import ntfs_directory
    work = ntfs_directory(parent)
    output = kit / 'pipe-reference.json'
    require(not os.path.lexists(output), 'Pipe observation already exists')
    _, programs = fixture(kit, Path(__file__).resolve().parents[1])
    binary = programs['Upper.exe']
    require(sha(binary) == '5915e6dae2db36156bd6d2fdc70117a0355611dc0b698593f2593897b7342529',
            'Expected the reviewed Upper.exe')
    request = b'wait for input\0'
    with tempfile.TemporaryDirectory(prefix='neko-pipe-', dir=work) as directory:
        path = Path(directory) / 'Upper.exe'
        path.write_bytes(binary)
        with ThreadPoolExecutor(max_workers=1) as pool, subprocess.Popen(
                [str(path)], cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE) as child:
            try:
                child.stdin.write(request)
                child.stdin.flush()
                response = pool.submit(child.stdout.read, len(request)).result(timeout=5)
                require(response == request.upper() and child.poll() is None, 'Expected response before EOF')
                child.stdin.close()
                code = child.wait(timeout=5)
                require(code == (0x12000000 | len(request)) and not child.stdout.read() and not child.stderr.read(),
                        'Unexpected final status')
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
        require(path.read_bytes() == binary, 'Original test program changed')
    data = dict(schema=1, suite=SUITE, environment='windows-host', filesystem='NTFS',
                windows='.'.join(str(n) for n in sys.getwindowsversion()[:3]), sha256=sha(binary),
                request_hex=request.hex(), response_before_eof_hex=response.hex(), exit=code)
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(data, stream, indent=2)
        stream.write('\n')
    print('NEKO_PIPE_BEFORE_EOF', len(response), hex(code))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--kit', type=Path, required=True, help='trusted output of Build-WindowsProbes.ps1 -Native')
    parser.add_argument('--work', type=Path, required=True, help='local NTFS directory for temporary tests')
    parser.add_argument('--pipe', action='store_true', help='record a separate read before closing the input')
    args = parser.parse_args()
    (pipe_reference if args.pipe else windows)(args.kit, args.work)
