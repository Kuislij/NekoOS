"""Exercise four reviewed Python releases inside an offline, disposable NekoOS VM."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time

MEDIA = Path('/mnt')
STATE = Path.home() / 'historical-qa'
TOOL = '/usr/local/bin/neko'
RUNTIME = 'wine-11.18-1'
DOCUMENT = Path('Мои проекты/Тест 01.txt')
ORIGINAL = 'NekoOS • Привет, мир!'
EDITED = ORIGINAL + ' — изменено в Python'


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def regular(path, expected):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and path.resolve() == path and 0 < info.st_size < 32 * 2**20,
            'Invalid test file')
    data = path.read_bytes()
    require(digest(data) == expected, 'Unexpected test file contents')
    return data


def matches(folder, filename):
    return [p for p in folder.iterdir() if p.name.casefold() == filename.casefold()]


def component(folder, filename):
    items = matches(folder, filename)
    require(len(items) == 1, 'Expected one ' + filename)
    return items[0]


def win32_path(path):
    require(path.is_absolute() and path.resolve() == path and path.is_relative_to(STATE), 'Invalid test path')
    return 'Z:' + str(path).replace('/', '\\')


def octal(text):
    return "'" + ''.join('\\%03o' % b for b in text.encode()) + "'"


def sample(ancient, install):
    # 1.5.2 predates Python's Unicode strings. Exercise those bytes explicitly
    # and keep that result separate from an actual Unicode filename.
    if ancient:
        name = "'Record.txt'"
        original, edited = map(octal, (ORIGINAL, EDITED))
    else:
        name = 'u' + ascii(str(DOCUMENT))
        original, edited = ('u' + ascii(text) + ".encode('utf-8')" for text in (ORIGINAL, EDITED))
    code = ['import sys', 'f=open(' + name + ",'rb')", 'data=f.read()', 'f.close()',
            'assert data==' + (original if install else edited)]
    if install:
        code.extend(['f=open(' + name + ",'wb')", 'f.write(' + edited + ')', 'f.close()'])
    code.append("sys.stdout.write('NekoOS '+sys.version.split()[0])" if not ancient else
                "sys.stdout.write('NekoOS '+sys.version[:5])")
    return ';'.join(code)


def wizard(process):
    """Drive only the original 1.5.2 wizard, on the private Xfce QA display."""
    title = 'Python 1.5.2 (final) Installation'

    def active(expected):
        deadline = time.monotonic() + 70
        while process.poll() is None and time.monotonic() < deadline:
            handle = subprocess.run(['xdotool', 'getactivewindow'], timeout=5, capture_output=True)
            if handle.returncode == 0:
                listing = subprocess.check_output(['wmctrl', '-lx'], text=True, timeout=5)
                for line in listing.splitlines():
                    parts = line.split(None, 4)
                    if (len(parts) == 5 and int(parts[0], 16) == int(handle.stdout)
                            and parts[2].lower() == 'py152.exe.py152.exe' and parts[4] == expected):
                        return
            time.sleep(.2)
        raise RuntimeError('No matching wizard page ' + expected)

    def key(name, expected=title):
        active(expected)
        subprocess.run(['xdotool', 'key', '--clearmodifiers', '--delay', '100', name],
                       check=True, timeout=5)
        time.sleep(.55)

    active(title)
    time.sleep(.5)
    key('Return')  # Welcome.
    key('Return')  # Default directory.
    # The optional Tcl/Tk 8.0.5 setup is a second, interactive Win16 program.
    # Select just the Python distribution in the stock component chooser.
    key('shift+Tab')
    key('space')
    print('NEKO_HISTORY_COMPONENTS', flush=True)
    time.sleep(1.5)
    key('alt+n')
    key('Return', 'Select Start Menu Group')
    key('Return')  # Ready.
    active('Installing')
    active(title)
    print('NEKO_HISTORY_FINISH', flush=True)
    time.sleep(1.5)
    key('Return')


class Release:
    def __init__(self, spec, stage):
        self.spec = spec
        self.stage = stage
        self.arch = spec['architecture']
        self.version = spec['version']
        self.profile = 'python-' + self.version.replace('.', '-')
        self.root = STATE / self.profile
        self.prefix = Path.home() / '.neko-windows' / ('named-' + self.profile) / RUNTIME / 'prefix'
        self.drive = self.prefix / 'drive_c'
        self.probe = self.root / 'Probe.exe'
        self.installer = self.root / spec['material']
        self.msi = self.drive / 'windows' / 'system32' / 'msiexec.exe'
        self.ancient = 'product' not in spec
        self.document = self.root / DOCUMENT
        self.record = self.root / 'Record.txt' if self.ancient else self.document
        self.codes = {}

    def invoke(self, step, exe, *args, cwd=None, interact=None):
        print('NEKO_HISTORY_STEP', self.version, self.stage, step, flush=True)
        status = self.root / (step + '.json')
        require(not status.exists() and not status.is_symlink(), 'Reused output')
        cmd = [TOOL, 'run', '--profile', self.profile, '--runtime', RUNTIME, '--cwd', str(cwd or self.root),
               '--timeout', '150', '--status', str(status), '--', str(exe), *args]
        # A resident Wine helper can retain an inherited pipe after neko has
        # returned. Wait for the runner and verify its Win32 status. Read only
        # the small fixture outputs from unlinked temporary files.
        with (tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr,
              subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, cwd=self.root) as proc):
            try:
                if interact is not None:
                    interact(proc)
                proc.wait(timeout=180)
                output = os.pread(stdout.fileno(), 4096, 0)
                error = os.pread(stderr.fileno(), 160, 0)
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                raise
        saved = json.loads(status.read_bytes()) if status.is_file() else {}
        require(proc.returncode == 0 and saved == dict(schema=1, kind='program', win32=0, shell=0),
                f'{step} failed: {saved}, {error[:160]!r}')
        self.codes[step] = saved['win32']
        return output

    def prepare(self):
        if self.stage == 'install':
            require(not self.prefix.exists(), 'Profile already present')
            self.root.mkdir(mode=0o700, parents=True)
            (self.root / '.neko-test-root').write_bytes(b'NekoOS QA 1')
            shutil.copyfile(MEDIA / self.arch / 'kit' / 'Probe.exe', self.probe)
            shutil.copyfile(MEDIA / 'historical' / self.spec['material'], self.installer)
        regular(self.probe, self.spec['probe_sha256'])
        regular(self.installer, self.spec['sha256'])
        require(not os.access(self.installer, os.X_OK), 'Unexpected Unix execute permission')
        if self.stage == 'install':
            self.invoke('create', self.probe, '--write')
            require(self.document.read_bytes() == ORIGINAL.encode(), 'Wrong initial Win32 document')
            if self.ancient:
                self.record.write_bytes(ORIGINAL.encode())
                self.invoke('setup', self.installer, interact=wizard)
            else:
                self.invoke('setup', self.msi, '/i', win32_path(self.installer), '/qn', '/norestart',
                            'ADDLOCAL=DefaultFeature', 'TARGETDIR=C:\\' + self.spec['folder'])

    def installed(self):
        folder = self.drive
        for part in self.spec['folder'].split('/'):
            folder = component(folder, part)
        program = component(folder, 'python.exe')
        data = regular(program, self.spec['exe_sha256'])
        offset, = struct.unpack_from('<I', data, 60)
        machine, = struct.unpack_from('<H', data, offset + 4)
        require(data[:2] == b'MZ' and data[offset:offset+4] == b'PE\0\0'
                and machine == {'x86': 0x14c, 'x64': 0x8664}[self.arch], 'Unexpected interpreter architecture')
        libraries = []
        for location in (folder, self.drive / 'windows/system32', self.drive / 'windows/syswow64'):
            libraries.extend(matches(location, self.spec['library']))
        require(len(libraries) == 1, 'Missing or ambiguous interpreter library')
        regular(libraries[0], self.spec['library_sha256'])
        return program, libraries[0]

    def remove(self, exe, dll):
        if self.ancient:
            unwise = component(exe.parent, 'unwise.exe')
            regular(unwise, self.spec['uninstall_sha256'])
            log = component(exe.parent, 'install.log')
            # Wise cannot parse the quoted, long INSTALL.LOG path. Its default
            # silent removal also retains shared DLLs and removal metadata.
            require(log.is_file() and log.resolve() == log, 'Invalid Wise log')
            self.invoke('uninstall', unwise, '/S', log.name, cwd=exe.parent)
        else:
            self.invoke('uninstall', self.msi, '/x', self.spec['product'], '/qn', '/norestart')
        require(not os.path.lexists(exe), 'Interpreter left behind')
        if self.ancient:
            regular(dll, self.spec['library_sha256'])
            regular(unwise, self.spec['uninstall_sha256'])
            require(log.is_file() and log.resolve() == log, 'Unrecognized Wise cleanup')
        else:
            require(not os.path.lexists(dll), 'Library left behind')
        expected = ORIGINAL if self.ancient else EDITED
        require(self.invoke('after', self.probe, '--read') == expected.encode(), 'Win32 probe lost the document')

    def exercise(self):
        self.prepare()
        exe, dll = self.installed()
        install = self.stage == 'install'
        out = self.invoke('edit' if install else 'reopen', exe, '-S', '-c', sample(self.ancient, install))
        require(out == ('NekoOS ' + self.version).encode(), 'Incorrect Python version or output')
        if not install:
            self.remove(exe, dll)
        require(self.record.read_bytes() == EDITED.encode(), 'Python document did not survive')
        regular(self.installer, self.spec['sha256'])
        return dict(material=self.spec['material'], version=self.version, runtime=RUNTIME,
                    executable=self.spec['exe_sha256'], library=self.spec['library_sha256'],
                    installer=self.spec['sha256'], architecture=self.arch, codes=self.codes,
                    document_sha256=digest(EDITED.encode()), unicode_path=not self.ancient,
                    launch='neko run', uninstalled=not install and not self.ancient,
                    removal='pending' if install else 'executable-only' if self.ancient else 'exe-and-dll',
                    retained=['python15.dll', 'UNWISE.EXE', 'INSTALL.LOG'] if self.ancient and not install else [])


class QuickWin(Release):
    """Keep the original 16-bit binary, arguments and files within DOS 8.3 names."""
    banner = b'1.0.1 (Feb 11 1994) built by Guido van Rossum'

    def __init__(self, spec, stage):
        super().__init__(spec, stage)
        self.root = Path.home() / 'WIN16'
        self.record = self.root / 'RECORD.TXT'
        self.exe = self.root / 'QWPYTHON.EXE'
        self.marker = self.root / ('DONE.TXT' if stage == 'install' else 'AGAIN.TXT')

    def program(self):
        install = self.stage == 'install'
        # 1.0.1 has no assert statement or Unicode literals.
        commands = ['import sys', "f=open('RECORD.TXT','rb')", 'data=f.read()', 'f.close()',
                    'if data != ' + octal(ORIGINAL if install else EDITED) + ':', '    sys.exit(1)']
        if install:
            commands += ["f=open('RECORD.TXT','wb')", 'f.write(' + octal(EDITED) + ')', 'f.close()']
        commands += [f"f=open('{self.marker.name}','wb')", 'f.write(sys.version)', 'f.close()', 'print sys.version']
        return '\n'.join(commands) + '\n'

    def close_finished(self, process):
        deadline = time.monotonic() + 120
        while process.poll() is None and time.monotonic() < deadline:
            if self.marker.is_file() and self.marker.stat().st_size:
                regular(self.marker, digest(self.banner))
                listing = subprocess.check_output(['wmctrl', '-lx'], text=True, timeout=5)
                for line in listing.splitlines():
                    parts = line.split(None, 4)
                    if (len(parts) == 5 and parts[2].lower() == 'winevdm.exe.winevdm.exe'
                            and parts[4] == 'QWPYTHON'):
                        print('NEKO_HISTORY_QUICKWIN', self.stage, flush=True)
                        time.sleep(3)
                        subprocess.run(['wmctrl', '-ic', parts[0]], check=True, timeout=5)
                        return
            time.sleep(.2)
        raise RuntimeError('No matching QuickWin result and application window')

    def exercise(self):
        install = self.stage == 'install'
        if install:
            require(not self.prefix.exists(), 'QuickWin profile already present')
            self.root.mkdir(mode=0o700)
            shutil.copyfile(MEDIA / 'historical' / self.spec['program'], self.exe)
            self.record.write_bytes(ORIGINAL.encode())
        else:
            regular(self.root / 'DONE.TXT', digest(self.banner))
        regular(self.exe, self.spec['exe_sha256'])
        require(not os.access(self.exe, os.X_OK) and not os.path.lexists(self.marker),
                'Unexpected permissions or reused output')
        regular(self.record, digest((ORIGINAL if install else EDITED).encode()))
        script = self.root / ('TEST.PY' if install else 'READ.PY')
        with script.open('x', encoding='ascii') as fp:
            fp.write(self.program())
        self.invoke('edit' if install else 'reopen', self.exe, script.name, interact=self.close_finished)
        regular(self.marker, digest(self.banner))
        regular(self.exe, self.spec['exe_sha256'])
        if not install:
            self.exe.unlink()
            require(not os.path.lexists(self.exe), 'Portable program still present')
        regular(self.record, digest(EDITED.encode()))
        return dict(material=self.spec['material'], version=self.version, runtime=RUNTIME,
                    executable=self.spec['exe_sha256'], architecture=self.arch, codes=self.codes,
                    archive=self.spec['sha256'], document_sha256=digest(EDITED.encode()),
                    unicode_path=False, launch='neko run', window='winevdm.exe', uninstalled=not install,
                    removal='pending' if install else 'portable-exe')


def main(stage):
    require(stage in ('install', 'reopen') and os.geteuid() == 1000 and not os.access(MEDIA, os.W_OK)
            and {p.name for p in Path('/sys/class/net').iterdir()} == {'lo'}, 'Not an offline guest')
    rows = json.loads((MEDIA / 'history.json').read_bytes())
    for spec in rows:
        case = QuickWin if spec.get('format') == 'win16-ne' else Release
        result = case(spec, stage).exercise()
        print('NEKO_WIN_EVENT ' + json.dumps(result, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:])
