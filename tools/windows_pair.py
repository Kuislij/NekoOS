"""Capture and replay a private two-program Win32 document handoff. No user documents."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time

SUITE = 'neko-pair-1'
SOURCES = ('pair/pair.h', 'pair/desk.c', 'pair/relay.c')
PROGRAMS = ('Desk.exe', 'Relay.exe')
TITLES = ('Первая заметка.txt', 'Другой проект.txt')
APPROVED = {
    'Desk.exe': '86f85f1765cce3845316e8a0bf68e3a4cef0c91079f395968b4393ed52a4d271',
    'Relay.exe': '01b836cd4b7e5a05ab3fa684539d270ced9901b2f884d42d14f7bf811a129068',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixture(kit, root):
    meta = json.loads((kit / 'manifest.json').read_bytes())
    require(meta['schema'] == 1 and meta['suite'] == SUITE and set(meta['sources']) == set(SOURCES)
            and meta['binaries'] == {'x64': APPROVED} and set(APPROVED) == set(PROGRAMS), 'Unreviewed program pair')
    for src in SOURCES:
        require(sha((root / 'compat/windows/probes' / src).read_bytes()) == meta['sources'][src], 'Changed source')
    programs = {}
    for name in PROGRAMS:
        path = kit / 'x64/kit' / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 65536, 'Invalid program')
        programs[name] = path.read_bytes()
        require(sha(programs[name]) == APPROVED[name], 'Different executable')
    return meta, programs


def prepare(work, programs, numbers):
    require(set(programs) == set(PROGRAMS) and all(sha(data) == APPROVED[name] for name, data in programs.items()),
            'Expected the reviewed files')
    require(len(numbers) == 2 and all(type(n) is int and 0 < n < 2**31 for n in numbers)
            and numbers[0] != numbers[1], 'Two distinct four-byte documents required')
    cwd = work / 'Workspace'
    cwd.mkdir()
    (cwd / 'Pages').mkdir()
    (cwd / 'Docs').mkdir()
    for name, payload in programs.items():
        (cwd / name).write_bytes(payload)
    for name, n in zip(TITLES, numbers):
        (cwd / 'Docs' / name).write_bytes(n.to_bytes(4, 'little'))
    return cwd


def unchanged(cwd, numbers):
    for name in PROGRAMS:
        require(sha((cwd / name).read_bytes()) == APPROVED[name], 'Modified program')
    for name, n in zip(TITLES, numbers):
        require((cwd / 'Docs' / name).read_bytes() == n.to_bytes(4, 'little'), 'Modified sample')


def wire(role, scope):
    require(role in tuple('ASRKPTUI') and re.fullmatch('[a-f0-9]{16}', scope), 'Invalid QA operation')
    return scope + '-' + role


def packet(index):
    require(type(index) is int and index in (0, 1), 'Invalid document')
    return ('Docs\\' + TITLES[index] + '\0').encode('utf-16-le')


class Program:
    """Read complete records while another instance runs, without assuming pipe timing."""
    def __init__(self, process, role, data):
        self.process, self.role = process, role
        self.queue = queue.Queue()
        self.rows = []
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        if data:
            process.stdin.write(data)
        process.stdin.close()

    def read(self):
        try:
            for _ in range(32):
                data = self.process.stdout.readline(80)
                if not data:
                    return
                self.queue.put(data)
            self.queue.put(b'invalid')
        finally:
            self.queue.put(None)

    def next(self):
        try:
            raw = self.queue.get(timeout=70)
        except queue.Empty as exc:
            raise TimeoutError(f'{self.role} stalled after {self.rows}') from exc
        if raw is None:
            return False
        match = re.fullmatch(rb'([a-z]{2,12}) ([0-9]{1,10})\n', raw)
        require(match is not None, f'Invalid event in {self.role}')
        self.rows.append([match[1].decode('ascii'), int(match[2])])
        return True

    def ready(self):
        while self.next():
            if self.rows[-1][0] == 'ready':
                return self.rows[-1][1]
        raise RuntimeError(f'{self.role} exited before readiness ({self.process.wait(10)}), events {self.rows}')

    def finish(self, expected=0):
        while self.next():
            pass
        status = self.process.wait(timeout=30)
        self.reader.join(2)
        require(not self.reader.is_alive() and self.process.stderr.read(1) == b'', f'{self.role} extra diagnostics')
        require(status == expected, f'{self.role} returned {status} instead of {expected} after {self.rows}')
        return dict(role=self.role, exit=status, events=self.rows)


class Scenario:
    def __init__(self, launch, scope, numbers):
        self.launch, self.scope, self.numbers = launch, scope, numbers
        self.steps = []

    @contextlib.contextmanager
    def program(self, role, data=b''):
        command, options = self.launch(wire(role, self.scope))
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, **options) as process:
            try:
                yield Program(process, role, data)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(10)

    def once(self, role, status=0, data=b''):
        with self.program(role, data) as child:
            row = child.finish(status)
        self.steps.append(row)
        return row['events']

    def released(self):
        deadline = time.monotonic() + 15
        while True:
            result = self.once('I')
            if result == [['released', 4]]:
                return
            require(result == [['held', 1]] and time.monotonic() < deadline, 'Named handles still alive')
            self.steps.pop()
            time.sleep(.05)

    def handoff(self, role, index, setting):
        with self.program(role) as owner:
            require(owner.ready() == setting, 'Wrong typed setting')
            self.steps.append(dict(role=role, ready=setting, events=owner.rows.copy()))
            require(self.once('A') == [['existing', 183]], 'Two owners in one scope')
            require(self.once('S', data=packet(index)) == [['scale', setting], ['ack', 0]], 'Sender failed')
            result = owner.finish()
            require(result['events'][-2:] == [['wait', 0], ['document', self.numbers[index]]],
                    'Wrong document delivered')
            self.steps.append(result)
        self.released()
        require(self.once('R') == [['scale', setting]], 'Wrong setting on next launch')

    def baseline(self):
        require(self.once('R') == [['absent', 2]], 'Nonempty sample profile')
        require(self.once('S') == [['absent', 2]], 'Unexpected primary')
        self.once('P', status=73)
        self.released()
        self.once('K')
        self.released()
        self.handoff('A', 0, 125)
        self.once('T')
        self.released()
        self.handoff('U', 1, 150)
        self.handoff('A', 0, 150)
        return self.steps


def expected(numbers):
    def row(role, *events, code=0):
        return dict(role=role, exit=code, events=list(events))

    ready = ['missing', 2]
    pending = ['pending', 258]
    released = row('I', ['released', 4])
    result = [row('R', ['absent', 2]), row('S', ['absent', 2]),
              row('P', ready, ['before', 0], pending, code=73), released,
              row('K', ready, ['before', 0], pending, ['child', 74], ['finished', 258]), released]
    for role, index, before, scale in [('A', 0, 0, 125), ('U', 1, 125, 150), ('A', 0, 150, 150)]:
        events = [ready, ['before', before], pending, ['child', 37], ['finished', 0],
                  ['readonly', 5], ['ready', scale]]
        result.extend([dict(role=role, ready=scale, events=events), row('A', ['existing', 183]),
                       row('S', ['scale', scale], ['ack', 0]),
                       row(role, *events, ['wait', 0], ['document', numbers[index]]),
                       released, row('R', ['scale', scale])])
        if scale == 125:
            result.extend([row('T', ready, ['before', 125], *events[2:], ['wait', 258]), released])
    return result


def compare(rows, numbers):
    reference = expected(numbers)
    require(len(rows) == len(reference), 'Missing pair step')
    for index, (observed, wanted) in enumerate(zip(rows, reference)):
        require(json.dumps(observed, sort_keys=True) == json.dumps(wanted, sort_keys=True),
                f'Win32 step {index + 1} differs from {wanted}')
    return len(rows)


@contextlib.contextmanager
def temporary_scope():
    """Only our randomly named, previously absent HKCU subkey can be used or removed."""
    import winreg
    token = secrets.token_hex(8)
    key = 'Software\\NekoDesk-QA-' + token
    hive = winreg.HKEY_CURRENT_USER
    try:
        with winreg.OpenKey(hive, key):
            raise FileExistsError('Refusing to reuse an existing registry entry')
    except FileNotFoundError:
        pass
    try:
        yield token
    finally:
        try:
            with winreg.OpenKey(hive, key) as handle:
                children, count, _ = winreg.QueryInfoKey(handle)
                fields = {winreg.EnumValue(handle, index)[0] for index in range(count)}
                require(not children and fields <= {'Incoming', 'Scale'}, 'Unknown data in the test registry key')
            winreg.DeleteKey(hive, key)
        except FileNotFoundError:
            pass


def windows(kit, work):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from windows_trace import ntfs_directory
    parent = ntfs_directory(work)
    meta, programs = fixture(kit, Path(__file__).resolve().parents[1])
    output = kit / 'reference.json'
    require(not os.path.lexists(output), 'Choose a new kit')
    numbers = [secrets.randbelow(2**30) + 1, secrets.randbelow(2**30) + 2**30]
    with tempfile.TemporaryDirectory(prefix='neko-pair-', dir=parent) as d, temporary_scope() as token:
        cwd = prepare(Path(d), programs, numbers)

        def launch(arg):
            return [str(cwd / 'Desk.exe'), arg], dict(cwd=cwd, creationflags=subprocess.CREATE_NO_WINDOW)

        rows = Scenario(launch, token, numbers).baseline()
        unchanged(cwd, numbers)
        compare(rows, numbers)
    require(not Path(d).exists(), 'Temporary documents left behind')
    report = dict(schema=1, suite=SUITE, environment='windows-host', filesystem='NTFS',
                  windows='.'.join(str(n) for n in sys.getwindowsversion()[:3]),
                  fixture=meta, documents=numbers, steps=rows)
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')
    print('NEKO_PAIR_WINDOWS', len(rows), 'steps')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--kit', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    windows(args.kit, args.work)
