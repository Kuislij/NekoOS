"""Build the unprivileged Linux launcher and two PE helpers for disposable tests only."""
import os
from pathlib import Path
import shutil
import subprocess
import time

import arch_vm as vm

SOURCES = ('main.rs', 'cli.rs', 'protocol.rs', 'runtime.rs', 'bridge.c', 'lifecycle.c')
OUTPUTS = ('neko', 'neko-win32.exe', 'Lifecycle.exe')


def build(root, dest, work):
    src = root / 'compat/windows/runner'
    before = {name: vm.sha256_file(src / name) for name in SOURCES}
    cc = os.environ.get('WINCC', 'x86_64-w64-mingw32-gcc')
    if not shutil.which(cc) or not shutil.which('rustc'):
        raise RuntimeError('The optional runner test needs rustc and x86_64-w64-mingw32-gcc (WINCC)')
    dest.mkdir()
    rust = ['rustc', '--edition=2024', '-D', 'warnings', '--remap-path-prefix', f'{root}=.', 'main.rs']
    test = work / 'runner-tests'
    subprocess.run([*rust, '--test', '-o', str(test)], cwd=src, check=True, timeout=120)
    subprocess.run([str(test)], check=True, timeout=60)
    start = time.monotonic()
    subprocess.run([*rust, '-C', 'opt-level=s', '-C', 'strip=symbols', '-C', 'panic=abort',
                    '-o', str(dest / 'neko')], cwd=src, check=True, timeout=180)
    for code, exe in [('bridge.c', 'neko-win32.exe'), ('lifecycle.c', 'Lifecycle.exe')]:
        subprocess.run([cc, '-std=c17', '-O2', '-Wextra', '-Wall', '-Werror', '-municode', '-s',
                        '-Wl,--no-insert-timestamp', '-o', str(dest / exe), code], cwd=src, check=True, timeout=90)
    elapsed = round(1000 * (time.monotonic() - start))
    if before != {name: vm.sha256_file(src / name) for name in SOURCES}:
        raise RuntimeError('Runner sources changed during compilation')
    return {'sources': before, 'build_ms': elapsed,
            'rustc': subprocess.check_output(['rustc', '--version'], text=True).strip(),
            'mingw': subprocess.check_output([cc, '-dumpfullversion'], text=True).strip(),
            'outputs': {name: {'size': (dest / name).stat().st_size,
                               'sha256': vm.sha256_file(dest / name)} for name in OUTPUTS}}
