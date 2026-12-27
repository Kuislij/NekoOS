#!/usr/bin/env python3
"""Check two signed Arch Wine versions with one HOME and independent registries."""
import os
from pathlib import Path
import shutil
import stat
import sys

sys.path.insert(0, '/mnt')
from run_tests import Runner
from exercise import DOCUMENT, SAVE, event, output, require, sha

FIRST = 'wine-11.17-1'
SECOND = 'wine-11.18-1'


def fresh(arch):
    job = Runner(arch)
    job.root = job.root.parent / ('updated-' + arch)
    job.bin = job.root / 'kit'
    return job


def prefix(job, version):
    return Path.home() / '.neko-windows' / ('named-' + job.profile) / version / 'prefix'


def settings(directory):
    require(directory.is_dir() and not directory.is_symlink() and
            stat.S_IMODE(directory.stat().st_mode) == 0o700, 'Profile permissions changed')
    drive = directory / 'drive_c'
    mappings = directory / 'dosdevices'
    require((mappings / 'c:').resolve(strict=True) == drive and
            (mappings / 'z:').resolve(strict=True) == Path('/'), 'Unexpected drive mapping')
    return {
        'system': sha((directory / 'system.reg').read_bytes()),
        'user': sha((directory / 'user.reg').read_bytes()),
        'canary': sha((drive / 'neko-version-data').read_bytes()),
    }


def check_files(job, label):
    editor, game = (('Installed/NekoPad.exe', 'Installed/Game.exe') if label == 'switch'
                    else ('kit/NekoPad2.exe', 'kit/Game.exe'))
    job.verify_file(editor, 'NekoPad2.exe')
    job.verify_file(game, 'Game.exe')
    for case, exe in (('reopen', editor), ('load', game)):
        result, record, _ = job.invoke(label + '-' + case, [exe, '--verify'])
        require(dict(exit=record['win32'], stdout=sha(result.stdout), stderr=sha(result.stderr))
                == job.expected['cases'][case], 'Cannot use files created by the other runtime')
    return {'document': sha((job.root / DOCUMENT).read_bytes()), 'game': sha((job.root / SAVE).read_bytes())}


def exercise(arch, stage):
    job = Runner(arch)
    new = fresh(arch)
    version, inactive = (SECOND, FIRST) if stage == 'switch' else (FIRST, SECOND)
    current = prefix(job, version)
    other = prefix(job, inactive)
    before = settings(other) if stage != 'prepare' else None
    if stage == 'return':
        restored = settings(current)
    else:
        require(not current.exists(), 'Profile already present before first use')
        restored = None
    shared = None
    if stage == 'prepare':
        job.install()
    elif stage == 'switch':
        # The updated runtime has its own registry and C:, but still sees the
        # exact application documents and installed files on the Linux side.
        shared = check_files(job, 'switch')
        new.install()
        new.remove()
    else:
        shared = check_files(new, 'return')
        job.remove()
    target = new if stage == 'switch' else job
    refused, _, _ = target.invoke('missing-' + stage, ['--runtime', inactive, 'probe.exe', '--wide-exit'],
                                   expect='unavailable', code=None)
    require(refused.returncode == 125 and not refused.stdout and refused.stderr, 'Runtime changed silently')
    exact, _, _ = target.invoke('exact-' + stage, ['--runtime', version, 'probe.exe', '--wide-exit'], code=4660)
    require(not exact.stdout and not exact.stderr, 'Unexpected output for pinned runtime')
    require(job.finish(version) == current, 'Unexpected runtime profile path')
    canary = current / 'drive_c/neko-version-data'
    if stage != 'return':
        with canary.open('xb') as data:
            data.write(os.urandom(32))
    active = settings(current)
    if stage == 'prepare':
        require(not other.exists(), 'Missing runtime created another profile')
    else:
        require(settings(other) == before and not current.samefile(other), 'Inactive registry changed')
    if restored:
        require(active['canary'] == restored['canary'], 'Original runtime state lost')
    event(arch=arch, selected=version, exact_exit=4660, unavailable=inactive, registry=active,
          previous=before, restored=restored, shared=shared, mode='0700', drives={'C': 'per-version', 'Z': '/'},
          render_nodes=len(list(Path('/dev/dri').glob('renderD*'))),
          font=output('fc-match', '--format', '%{family}', 'sans-serif:lang=ru'),
          package=output('pacman', '-Q', 'wine', 'ntsync-autoload'), implementation=output('wine', '--version'),
          user_locale='C.UTF-8', ntsync=os.access('/dev/ntsync', os.R_OK | os.W_OK),
          remaining_bytes=shutil.disk_usage(Path.home()).free)


def main():
    require(os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}, 'Expected local offline QA user')
    stage = sys.argv[1]
    require(stage in ('prepare', 'switch', 'return'), 'Unexpected profile stage')
    for arch in ('x86', 'x64'):
        exercise(arch, stage)


if __name__ == '__main__':
    main()
