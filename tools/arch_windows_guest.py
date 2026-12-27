#!/usr/bin/env python3
"""Offline guest-side comparison against the same Windows executables."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile


MEDIA = Path('/mnt')
STATE = Path.home() / 'windows-qa'
DOCS = Path('Мои проекты')
DOCUMENT = DOCS / 'Тест 01.txt'
SAVE = DOCS / 'Orbit.sav'


def require(value, message):
    if not value:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def event(**values):
    print('NEKO_WIN_EVENT ' + json.dumps(values, separators=(',', ':')), flush=True)


def output(*args):
    return subprocess.check_output(args, encoding='utf-8', timeout=30).strip()


class Run:
    def __init__(self, arch):
        self.arch = arch
        self.root = STATE / arch
        self.bin = self.root / 'kit'
        self.reference = json.loads((MEDIA / 'reference.json').read_text(encoding='utf-8'))
        self.expected = self.reference['samples'][arch]
        self.hashes = self.reference['fixture']['binaries'][arch]
        self.env = {k: os.environ[k] for k in ('DISPLAY', 'XAUTHORITY', 'HOME', 'XDG_RUNTIME_DIR') if k in os.environ}
        self.env.update(PATH='/usr/bin', LANG='C.UTF-8', LC_ALL='C.UTF-8', WINEDEBUG='-all',
                        WINEPREFIX=str(STATE / ('prefix-' + arch)),
                        WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=')

    def verify_file(self, rel, source):
        require(sha((self.root / rel).read_bytes()) == self.hashes[source], f'Unexpected file {rel}')

    def prepare(self):
        require(set(p.name for p in Path('/sys/class/net').iterdir()) == {'lo'}, 'Not an offline guest')
        self.root.mkdir(parents=True, mode=0o700)
        (self.root / '.neko-test-root').write_bytes(b'NekoOS QA 1')
        shutil.copytree(MEDIA / self.arch / 'kit', self.bin)
        (self.root / 'Unpacked').mkdir()
        with zipfile.ZipFile(MEDIA / self.arch / 'Orbit.zip') as archive:
            require(archive.namelist() == ['Game.exe'], 'Unexpected archive layout')
            (self.root / 'Unpacked/Game.exe').write_bytes(archive.read('Game.exe'))
        self.verify_file('Unpacked/Game.exe', 'Game.exe')
        for path in self.bin.iterdir():
            self.verify_file(path, path.name)
        require(not os.access(self.root / 'Unpacked/Game.exe', os.X_OK), 'Unexpected executable bit')
        print('NEKO_WIN_BOOTSTRAP', self.arch, flush=True)
        subprocess.run(['/usr/bin/wineboot', '--init'], cwd=self.root, env=self.env, check=True,
                       stdin=subprocess.DEVNULL, timeout=300)
        subprocess.run(['/usr/bin/wineserver', '-w'], env=self.env, check=True, timeout=180)
        event(arch=self.arch, runtime=output('wine', '--version'), kernel=output('uname', '-r'),
              locale=self.env['LANG'], ntsync=os.access('/dev/ntsync', os.R_OK | os.W_OK),
              profile=Path(self.env['WINEPREFIX']).name, packages=output('pacman', '-Q', 'wine', 'ntsync-autoload'),
              archive_extracted=True, executable_bit=False)

    def case(self, name, program, *args, data=b''):
        def invoke(stdin, stdout, stderr):
            return subprocess.run(['/usr/bin/wine', str(self.root / program), *args], cwd=self.root,
                                  env=self.env, stdin=stdin, stdout=stdout, stderr=stderr, timeout=150)

        with tempfile.TemporaryFile() as inp, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            inp.write(data)
            inp.seek(0)
            start = time.monotonic()
            result = invoke(inp, out, err)
            elapsed = round(1000 * (time.monotonic() - start))
            out.seek(0)
            err.seek(0)
            stdout, stderr = out.read(), err.read()
        observed = {'exit': result.returncode, 'stdout': sha(stdout), 'stderr': sha(stderr)}
        expected = self.expected['cases'][name]
        status = 'match' if observed == expected else 'different'
        if name == 'wide' and expected['exit'] > 255 and observed == dict(expected, exit=expected['exit'] & 255):
            status = 'low-byte'
        event(arch=self.arch, case=name, observed=observed, status=status, elapsed_ms=elapsed)
        if status == 'different':
            print('NEKO_WIN_DIFFERENCE', name, repr(stdout[:160]), repr(stderr[:240]), flush=True)
            require(name in ('arguments', 'binary', 'wide') or result.returncode == expected['exit'],
                    f'Failed {name}, cannot continue this sequence')

    def check_docs(self):
        doc, save = sha((self.root / DOCUMENT).read_bytes()), sha((self.root / SAVE).read_bytes())
        require(doc == self.expected['document_sha256'] and save == self.expected['save_sha256'],
                'Reference document or save differs')
        event(arch=self.arch, document_sha256=doc, save_sha256=save)

    def install(self):
        self.prepare()
        c = self.case
        c('arguments', 'kit/Probe.exe', '--args', *self.reference['argv'])
        c('binary', 'kit/Probe.exe', '--echo', data=bytes(range(256)) * 4)
        c('wide', 'kit/Probe.exe', '--wide-exit')
        c('create', 'kit/Probe.exe', '--write')
        c('no-clobber', 'kit/Probe.exe', '--write')
        c('original', 'kit/Probe.exe', '--read')
        c('install', 'kit/Setup.exe', '--install')
        self.verify_file('Installed/NekoPad.exe', 'NekoPad.exe')
        self.verify_file('Installed/Game.exe', 'Game.exe')
        c('edit', 'Installed/NekoPad.exe', '--save')
        c('read', 'kit/Probe.exe', '--read')
        c('play', 'Unpacked/Game.exe', '--save')
        c('load', 'Installed/Game.exe', '--verify')
        c('update', 'kit/Setup.exe', '--update')
        self.verify_file('Installed/NekoPad.exe', 'NekoPad2.exe')
        self.check_docs()

    def remove(self):
        self.check_docs()
        self.verify_file('Installed/NekoPad.exe', 'NekoPad2.exe')
        self.verify_file('Installed/Game.exe', 'Game.exe')
        self.case('reopen', 'Installed/NekoPad.exe', '--verify')
        self.case('remove', 'kit/Setup.exe', '--remove')
        require(not (self.root / 'Installed').exists(), 'Unexpected files after removal')
        self.case('uninstalled-document', 'kit/NekoPad.exe', '--verify')
        self.case('uninstalled-save', 'kit/Game.exe', '--verify')
        self.check_docs()

    def visible(self):
        with contextlib.ExitStack() as stack:
            for program, title in [('NekoPad.exe', '^NekoPad 1.1 .*Тест 01.txt'), ('Game.exe', '^Orbit Tiles 1.0$')]:
                child = stack.enter_context(subprocess.Popen(
                    ['/usr/bin/wine', str(self.root / 'Installed' / program)], env=self.env, cwd=self.root,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
                stack.callback(self.close, child)
                window = subprocess.check_output(['xdotool', 'search', '--sync', '--onlyvisible', '--name', title],
                                                 timeout=120, encoding='ascii').splitlines()[0]
                wid = output('xdotool', 'getwindowpid', window)
                exe = Path('/proc', wid, 'exe').resolve(strict=True)
                require(exe.is_relative_to('/usr') and 'wine' in exe.name, 'Unexpected window owner')
                output('xdotool', 'windowactivate', '--sync', window)
                pos = ('15', '80') if program == 'NekoPad.exe' else ('400', '375')
                output('xdotool', 'windowmove', window, *pos)
                stack.callback(self.dismiss, child, window)
                event(arch=self.arch, window=program, loader=str(exe))
            output('xdotool', 'key', '--clearmodifiers', 'r', 'Right', 'Right', 'Down', 's')
            subprocess.run(['xdotool', 'search', '--sync', '--onlyvisible', '--name', '^Orbit Tiles 1.0 .*Сохранено'],
                           timeout=40, check=True, stdout=subprocess.DEVNULL)
            time.sleep(1)
            print('NEKO_WINDOWS_VISIBLE', flush=True)
            require(input() == 'NEKO_SCREEN_CAPTURED', 'No screenshot confirmation')
        self.check_docs()

    @staticmethod
    def dismiss(child, window):
        output('xdotool', 'windowactivate', '--sync', window)
        output('xdotool', 'key', '--clearmodifiers', 'alt+F4')
        require(child.wait(timeout=30) == 0, 'Window did not close normally')

    @staticmethod
    def close(child):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()

    def finish(self):
        subprocess.run(['/usr/bin/wineserver', '-w'], env=self.env, check=True, timeout=90)


def main():
    stage = sys.argv[1]
    require(os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}, 'Expected offline QA desktop')
    for arch in ('x86', 'x64'):
        job = Run(arch)
        if stage == 'install':
            job.install()
            if arch == 'x64':
                job.visible()
        elif stage == 'remove':
            job.remove()
        else:
            raise RuntimeError('Invalid stage')
        job.finish()


if __name__ == '__main__':
    main()
