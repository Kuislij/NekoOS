#!/usr/bin/env python3
"""Measure a fresh process for each observation. Only invoked on the disposable build disk."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

BUILD = Path.home() / 'build-plan'
PLANNER = '/usr/local/bin/neko'


def require(test):
    if not test:
        raise RuntimeError('Native build check failed')


def emit(**values):
    print('NEKO_WIN_BUILD ' + json.dumps(values, separators=(',', ':')), flush=True)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build():
    os.chdir(BUILD)
    env = dict(PATH='/usr/bin', HOME=str(Path.home()), LC_ALL='C.UTF-8',
               CARGO_HOME=str(BUILD / 'home'), CARGO_NET_OFFLINE='true')
    (BUILD / '.cargo').mkdir()
    (BUILD / '.cargo/config.toml').write_text(
        '[source.crates-io]\nreplace-with = "vendored"\n[source.vendored]\ndirectory = "vendor"\n')
    versions = {name: subprocess.check_output([name, '--version'], env=env, text=True).strip()
                for name in ('rustc', 'cargo')}
    outputs = {}
    for name in ('base', 'planner'):
        opts = ['--frozen', '--release', '--jobs', '2', '--target-dir', 'target-' + name]
        if name == 'base':
            opts.append('--no-default-features')
        start = time.monotonic_ns()
        subprocess.run(['cargo', 'build', *opts], env=env, check=True, timeout=450)
        elapsed = (time.monotonic_ns() - start) // 1000000
        src = BUILD / ('target-' + name) / 'release/neko'
        dest = BUILD / name
        shutil.copyfile(src, dest)
        dest.chmod(0o700)
        outputs[name] = dict(build_ms=elapsed, size=dest.stat().st_size, sha256=digest(dest))
        subprocess.run(['cargo', 'test', *opts], env=env, check=True, timeout=180)
    emit(case='build', uid=os.getuid(), offline=True, **versions, **outputs)


def sample(cmd):
    # Avoid a shell and do not include the Python parent's peak RSS.
    with open(os.devnull, 'wb') as sink:
        actions = [(os.POSIX_SPAWN_DUP2, sink.fileno(), 1)]
        start = time.monotonic_ns()
        pid = os.posix_spawn(cmd[0], cmd, os.environ, file_actions=actions)
        _, code, usage = os.wait4(pid, 0)
        elapsed = time.monotonic_ns() - start
        require(code == 0)
        return [elapsed // 1000, usage.ru_maxrss]


def measure():
    require(not Path('/usr/bin/rustc').exists() and not Path('/usr/bin/cargo').exists())
    identity = digest(PLANNER)
    require(identity == digest(BUILD / 'planner'))
    for case, path in (('help', None), ('exe', '/mnt/x64/kit/Game.exe'), ('msi', '/mnt/runner/notice-x64.msi')):
        if path:
            commands = {'base': ['/usr/bin/sha256sum', path], 'planner': [PLANNER, 'plan', '--json', '--', path]}
            plan = json.loads(subprocess.check_output(commands['planner'], timeout=16))
            require(plan['sha256'] == digest(path) and plan['can_launch'] is (case == 'exe')
                    and plan['format'] == ('msi' if case == 'msi' else 'pe-gui'))
        else:
            commands = {'base': [str(BUILD / 'base'), '--help'], 'planner': [PLANNER, '--help']}
        for cmd in commands.values():
            sample(cmd)  # One unrecorded warm-up per command.
        samples = {'base': [], 'planner': []}
        for n in range(10):
            for key in (reversed(commands) if n % 2 else commands):
                samples[key].append(sample(commands[key]))
        emit(case=case, compiler_removed=True, planner_sha256=identity,
             baseline='sha256sum' if path else 'plain-help', **samples)
    require(not (Path.home() / '.neko-windows').exists())


if __name__ == '__main__':
    require(os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'})
    {'build': build, 'measure': measure}[sys.argv[1]]()
