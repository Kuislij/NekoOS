#!/usr/bin/env python3
"""Exercise neko run as the normal Xfce user, including real pipes, process trees and a terminal."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, '/mnt')
from exercise import DOCUMENT, MEDIA, Run, event, output, require, sha

LAUNCHER = '/usr/local/bin/neko'


def until(predicate, seconds=45):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.1)
    raise RuntimeError('Timed out waiting for a runner checkpoint')


class Runner(Run):
    def __init__(self, arch):
        super().__init__(arch)
        self.root = Path.home() / 'runner-qa' / arch
        self.bin = self.root / 'kit'
        self.env = os.environ.copy()
        self.env.update(NEKO_TEST_PRIVATE='not-forwarded', SSH_AUTH_SOCK='/not/a/socket')
        self.profile = 'run-' + arch
        self.base = [LAUNCHER, 'run', '--profile', self.profile]

    def prepare(self):
        self.root.mkdir(parents=True, mode=0o700)
        (self.root / '.neko-test-root').write_bytes(b'NekoOS QA 1')
        shutil.copytree(MEDIA / self.arch / 'kit', self.bin)
        shutil.copyfile(MEDIA / 'runner/Lifecycle.exe', self.root / 'Lifecycle.exe')
        shutil.copyfile(self.bin / 'Probe.exe', self.root / 'probe.exe')
        (self.root / 'Unpacked').mkdir()
        with zipfile.ZipFile(MEDIA / self.arch / 'Orbit.zip') as archive:
            require(archive.namelist() == ['Game.exe'], 'Unexpected archive layout')
            (self.root / 'Unpacked/Game.exe').write_bytes(archive.read('Game.exe'))
        self.verify_file('Unpacked/Game.exe', 'Game.exe')
        self.verify_file('probe.exe', 'Probe.exe')
        for path in self.bin.iterdir():
            self.verify_file(path, path.name)
        require(not os.access(self.root / 'probe.exe', os.X_OK), 'Unexpected executable bit')
        event(arch=self.arch, runtime=output('wine', '--version'), kernel=output('uname', '-r'),
              locale='C.UTF-8', profile=self.profile, archive_extracted=True, executable_bit=False)

    def invoke(self, name, args, data=b'', *, env=None, expect='program', code=0, wd=None):
        report = self.root / (name + '.json')
        start = time.monotonic()
        result = subprocess.run([*self.base, '--status', str(report), *args], input=data, capture_output=True,
                                env=env or self.env, cwd=wd or self.root, timeout=300)
        elapsed = round(1000 * (time.monotonic() - start))
        if not report.is_file():
            raise RuntimeError(f'{name} missing status, stderr={result.stderr[:200]!r}')
        saved = json.loads(report.read_bytes())
        if saved != dict(schema=1, kind=expect, win32=code, shell=result.returncode):
            raise RuntimeError(f'{name} incorrect status {saved}, stderr={result.stderr[:200]!r}')
        if expect == 'program':
            require(result.returncode == code & 255, 'Wrong shell code')
        return result, saved, elapsed

    def case(self, name, program, *args, data=b''):
        expected = self.expected['cases'][name]
        result, status, elapsed = self.invoke(name, [program, *args], data=data, code=expected['exit'])
        observed = {'exit': status['win32'], 'stdout': sha(result.stdout), 'stderr': sha(result.stderr)}
        event(arch=self.arch, case=name, observed=observed, shell=status['shell'], elapsed_ms=elapsed)
        if observed != expected:
            raise RuntimeError(f'{self.arch}/{name} stream mismatch: {result.stdout[:120]!r} {result.stderr[:200]!r}')

    def tree(self, interrupt):
        tag = 'ctrl-c' if interrupt else 'timeout'
        folder = self.root / tag
        folder.mkdir()
        report = folder / 'status.json'
        lock = folder / 'child.lock'
        seconds = '45' if interrupt else '8'
        with subprocess.Popen([*self.base, '--timeout', seconds, '--status', str(report), '--cwd', str(folder),
                               str(self.root / 'Lifecycle.exe'), '--tree'], env=self.env, cwd=self.root,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                until(lambda: process.poll() is not None or (lock.exists() and lock.read_bytes() == b'ready'), 30)
                require(process.poll() is None and lock.exists(), 'Child process did not acquire the mark')
                if interrupt:
                    process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=18)
            finally:
                if process.poll() is None:
                    process.kill()
        status = json.loads(report.read_bytes())
        expected, rc = ('interrupted', 130) if interrupt else ('timeout', 124)
        require(status == dict(schema=1, kind=expected, shell=rc, win32=None)
                and process.returncode == rc and not stdout and stderr, f'Unexpected {tag} result {status}')
        # A living child holds an exclusive Win32 handle to this exact file.
        require(lock.read_bytes() == b'ready', 'Child marker missing')
        self.invoke(tag + '-released', ['--cwd', str(folder), './Lifecycle.exe', '--check'])
        event(arch=self.arch, lifecycle=tag, status=status, child_released=True)

    def extra(self):
        result, _, _ = self.invoke('mapped', ['--cwd', str(self.root), '--path-arg', '2',
                                              str(self.root / 'Lifecycle.exe'), '--read', str(DOCUMENT)],
                                   wd=Path.home())
        require(result.stdout == (self.root / DOCUMENT).read_bytes() and not result.stderr, 'Mapped file differs')
        result, _, _ = self.invoke('wide32', ['./Lifecycle.exe', '--large'], code=0x80000007)
        require(not result.stdout and not result.stderr, 'Extra output in wide exit case')
        result, _, _ = self.invoke('reserved', ['./Lifecycle.exe', '--reserved'], code=125)
        require(not result.stdout and not result.stderr, 'Unexpected output for program code 125')
        result, _, _ = self.invoke('none', ['--runtime', 'unavailable', 'probe.exe', '--write'],
                                   expect='unavailable', code=None)
        require(result.returncode == 125 and not result.stdout and result.stderr, 'Silent fallback')
        original = (self.root / 'reserved.json').read_bytes()
        denied = subprocess.run([*self.base, '--status', 'reserved.json', 'probe.exe', '--write'],
                                env=self.env, cwd=self.root, input=b'', capture_output=True, timeout=6)
        require(denied.returncode == 125 and (self.root / 'reserved.json').read_bytes() == original,
                'Overwrote an existing report')
        # Invalid file must be distinguishable from a process that actually returned 125.
        (self.root / 'bad.exe').write_bytes(b'This is not a PE program\n')
        bad = subprocess.run([*self.base, '--status', 'failed.json', 'bad.exe'], cwd=self.root,
                             env=self.env, input=b'', capture_output=True, timeout=90)
        failure = json.loads((self.root / 'failed.json').read_bytes())
        require(bad.returncode == 125 and failure['kind'] == 'launch-error' and failure['win32'],
                'Expected a separate CreateProcess error')
        event(arch=self.arch, mapped_path=True, redirected=True, blocked_env=True,
              reserved_exit=125, large_exit=0x80000007, unavailable=True, existing_status_preserved=True,
              invalid_exe=failure)
        self.tree(interrupt=False)
        self.tree(interrupt=True)
        self.association()

    def association(self):
        executable = self.root / 'probe.exe'
        try:
            subprocess.run([str(executable), '--wide-exit'], env=self.env, cwd=self.root, timeout=30)
        except PermissionError:
            pass
        else:
            raise RuntimeError('A downloaded file ran directly without execute permission')

        # Scope the default handler and its registration to this one disposable
        # XDG environment. Never change the actual user's MIME database.
        with tempfile.TemporaryDirectory(dir=self.root) as name:
            sandbox = Path(name)
            apps = sandbox / 'data/applications'
            config = sandbox / 'config'
            apps.mkdir(parents=True)
            config.mkdir()
            env = dict(self.env, XDG_DATA_HOME=str(apps.parent), XDG_CONFIG_HOME=str(config),
                       XDG_CACHE_HOME=str(sandbox / 'cache'), LC_ALL='C.UTF-8')
            def invoke(*args):
                return subprocess.check_output(args, cwd=self.root, env=env, encoding='utf-8', timeout=60).strip()

            info = invoke('gio', 'info', '-a', 'standard::content-type', str(executable))
            types = [line.partition('standard::content-type: ')[2] for line in info.splitlines()
                     if line.lstrip().startswith('standard::content-type: ')]
            require(len(types) == 1, 'No unambiguous desktop content type')
            mime = types[0].strip()
            require(mime in ('application/x-ms-dos-executable', 'application/vnd.microsoft.portable-executable',
                             'application/x-dosexec'), 'Unexpected EXE type ' + mime)
            handler = 'neko-probe-qa.desktop'
            report = sandbox / 'association.json'
            previous = invoke('gio', 'mime', mime).splitlines()[0]
            (apps / handler).write_text(
                '[Desktop Entry]\nType=Application\nName=NekoOS QA\nNoDisplay=true\n'
                f'Exec={LAUNCHER} run --profile {self.profile} --status {report} %f --wide-exit\n'
                f'MimeType={mime};\nTerminal=false\n', encoding='utf-8')
            invoke('update-desktop-database', str(apps))
            invoke('gio', 'mime', mime, handler)
            require(invoke('gio', 'mime', mime).splitlines()[0].endswith(handler), 'Association not active')
            # Only open our known, hash-matched QA fixture after explicit selection.
            self.verify_file('probe.exe', 'Probe.exe')
            subprocess.run(['gio', 'open', str(executable)], cwd=self.root, env=env, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            until(lambda: report.is_file() and report.stat().st_size)
            require(json.loads(report.read_bytes()) == dict(schema=1, kind='program', win32=4660, shell=52),
                    'GIO did not use the selected launcher')
            (config / 'mimeapps.list').unlink()
            (apps / handler).unlink()
            invoke('update-desktop-database', str(apps))
            require(invoke('gio', 'mime', mime).splitlines()[0] == previous,
                    'Could not restore the previous association')
            event(arch=self.arch, mime=mime, direct_denied=True, association_used=True, association_restored=True)

    def terminal(self):
        target = self.root / 'received'
        title = 'NekoOS Win32 QA'
        with subprocess.Popen(['xfce4-terminal', '--disable-server', '--title', title, '--geometry=98x16',
                               '--working-directory', str(self.root), '-x', '/bin/bash', '--noprofile', '--norc', '-i'],
                              cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as terminal:
            try:
                win = subprocess.check_output(['xdotool', 'search', '--sync', '--onlyvisible', '--name', title],
                                              timeout=40, encoding='ascii').splitlines()[0]
                output('xdotool', 'windowactivate', '--sync', win)
                time.sleep(1)
                require(output('xdotool', 'getactivewindow') == win, 'Terminal lost focus')
                print('NEKO_RUNNER_PROMPT', flush=True)
                until(lambda: target.is_file() and target.read_bytes() == (self.root / DOCUMENT).read_bytes(), 100)
                time.sleep(1)
                print('NEKO_RUNNER_VISIBLE', flush=True)
                require(terminal.wait(timeout=45) == 0, 'Terminal did not exit cleanly')
                event(arch=self.arch, terminal_sha256=sha(target.read_bytes()), real_keyboard=True)
            finally:
                if terminal.poll() is None:
                    terminal.terminate()

    def finish(self, version='wine-11.18-1'):
        root = Path.home() / '.neko-windows' / ('named-' + self.profile)
        require((root / 'identity').read_text() == 'suite:' + self.profile, 'Wrong local profile')
        prefix = root / version
        # A live wineserver may still be holding the registry in memory. Wait for
        # this prefix only, then insist on durable files before the VM reboots.
        env = dict(self.env, WINEPREFIX=str(prefix / 'prefix'), WINEDEBUG='-all',
                   WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=')
        # A terminal or shell integration can leave a session service alive
        # after all of the checked processes have returned. End only this
        # disposable session through Wine before testing the on-disk files.
        try:
            subprocess.run(['/usr/bin/wineserver', '-w'], env=env, check=True, timeout=10)
        except subprocess.TimeoutExpired:
            print('NEKO_CLOSE_SESSION', self.arch, version, flush=True)
            subprocess.run(['/usr/bin/wineboot', '--end-session', '--shutdown'], env=env,
                           stdin=subprocess.DEVNULL, check=True, timeout=90)
            try:
                subprocess.run(['/usr/bin/wineserver', '-w'], env=env, check=True, timeout=15)
            except subprocess.TimeoutExpired:
                # Only this disposable test owns the prefix. Never use a
                # service shutdown to hide a still-running test application.
                for proc in Path('/proc').glob('[0-9]*/comm'):
                    try:
                        name = proc.read_text().strip().casefold()
                    except (FileNotFoundError, ProcessLookupError, PermissionError):
                        continue
                    require(name not in ('game.exe', 'nekopad.exe', 'nekopad2.exe', 'probe.exe', 'setup.exe',
                                         'neko-win32.exe', 'lifecycle.exe'), 'A test program outlived its launcher')
                require(prefix.resolve() == prefix and prefix.parent.parent == Path.home() / '.neko-windows'
                        and self.profile in ('run-x86', 'run-x64'), 'Unexpected QA prefix')
                print('NEKO_CLOSE_IDLE_SERVER', self.arch, version, flush=True)
                subprocess.run(['/usr/bin/wineserver', '-k2'], env=env, check=True, timeout=10)
                subprocess.run(['/usr/bin/wineserver', '-w'], env=env, check=True, timeout=30)
        require((prefix / 'prefix/system.reg').is_file(), 'No local execution profile')
        require(not list(prefix.glob('request-*')), 'Leaked request arguments')
        return prefix / 'prefix'


def main():
    require(os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}, 'Expected offline QA desktop')
    for arch in ('x86', 'x64'):
        job = Runner(arch)
        if sys.argv[1] == 'install':
            job.install()
            if arch == 'x64':
                job.extra()
                job.terminal()
        elif sys.argv[1] == 'remove':
            job.remove()
        else:
            raise RuntimeError('Unknown runner stage')
        job.finish()


if __name__ == '__main__':
    main()
