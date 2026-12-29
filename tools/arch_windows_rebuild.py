"""Optional build in an offline NekoOS guest, using the exact reviewed Arch package set."""
import re
import shutil
import subprocess
import tarfile

import arch_vm as vm
from arch_windows_kit import BUILD_PACKAGES, require

FILES = ('Cargo.toml', 'Cargo.lock', 'runner/main.rs', 'runner/cli.rs', 'runner/runtime.rs',
         'runner/packages.rs', 'runner/setup.rs', 'runner/store.rs', 'runner/game_tree.rs', 'runner/games.rs',
         'runner/protocol.rs', 'runner/formats.rs', 'runner/local.rs', 'runner/planner.rs', 'runner/qa-rules.tsv')


def prepare(root, dest, work):
    src = root / 'compat/windows'
    tree = work / 'native-qa'
    (tree / 'runner').mkdir(parents=True)
    for name in FILES:
        vm.safe_regular(src / name)
        shutil.copyfile(src / name, tree / name)
    # This directory is temporary. No vendor tree or credentials enter source control.
    with (work / 'vendor.log').open('xb') as log:
        proc = subprocess.run(['cargo', 'vendor', '--frozen', '--versioned-dirs', str(tree / 'vendor')],
                              cwd=src, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=180)
    require(proc.returncode == 0, 'Missing locked sources. Run cargo fetch --locked without --target first.')
    sources = dest / 'build-tools/sources.tar'
    with tarfile.open(sources, 'x:') as tar:
        for path in sorted(tree.rglob('*')):
            require(not path.is_symlink() and (path.is_dir() or path.is_file()), 'Expected regular build inputs')
            tar.add(path, arcname=str(path.relative_to(tree)), recursive=False)
    shutil.copyfile(root / 'tools/arch_rebuild_guest.py', dest / 'build-tools/build.py')
    shutil.copyfile(src / 'probes/measure.c', dest / 'build-tools/measure.c')
    return {'inputs': {name: vm.sha256_file(tree / name) for name in FILES},
            'measure_sha256': vm.sha256_file(dest / 'build-tools/measure.c'),
            'archive_sha256': vm.sha256_file(sources),
            'packages': {name: sha for name, _, sha in BUILD_PACKAGES.values()}}


INSTALL = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test ! -e /usr/bin/rustc
test ! -e /usr/bin/cargo
test ! -e "$HOME/build-plan"
export LC_ALL=C
pacman -Q | sort > "$HOME/before-compiler"
printf '[options]\nSigLevel = Required TrustedOnly\nLocalFileSigLevel = Required TrustedOnly\n' |
    sudo -n tee /run/neko-build-qa.conf > /dev/null
sudo -n pacman --config /run/neko-build-qa.conf --noconfirm -U -- /mnt/build-tools/*.pkg.tar.zst
test "$(pacman -Q rust)" = 'rust 1:1.98.1-1'
mkdir -m 0700 "$HOME/build-plan"
cd "$HOME/build-plan"
tar --no-same-owner --no-same-permissions -xf /mnt/build-tools/sources.tar
cc -std=c17 -O2 -Wall -Wextra -Werror -fPIE -pie -Wl,-z,now,-z,relro -o measure /mnt/build-tools/measure.c
python3 -IBu /mnt/build-tools/build.py build
sudo -n pacman --config /run/neko-build-qa.conf --noconfirm -R -- rust lld compiler-rt libgit2 llhttp
pacman -Q | sort | cmp "$HOME/before-compiler" -
test ! -e /usr/bin/rustc
test ! -e /usr/bin/cargo
'''


def collect(guest):
    guest.check('python3 -IBu /mnt/build-tools/build.py measure', 'NEKO_BUILD_METRICS')
    rows = [vm.parse_json(line.split(' ', 1)[1], 'Native build measurement')
            for line in guest.content().splitlines() if line.startswith('NEKO_WIN_BUILD ')]
    verify(rows)
    return rows


def verify(rows):
    require(len(rows) == 4 and [r['case'] for r in rows] == ['build', 'help', 'exe', 'msi'],
            'Incomplete native measurements')
    first = rows[0]
    require(first['rustc'].startswith('rustc 1.98.1 ') and first['cargo'].startswith('cargo 1.98.1 ')
            and first['uid'] == 1000 and first['offline'] is True, 'Wrong build environment')
    for key in ('base', 'planner'):
        artifact = first[key]
        require(isinstance(artifact['sha256'], str) and re.fullmatch('[a-f0-9]{64}', artifact['sha256'])
                and artifact['size'] > 0 and artifact['build_ms'] > 0, 'Missing build identity')
    require(first['base']['sha256'] != first['planner']['sha256'], 'Expected two distinct artifacts')
    for row in rows[1:]:
        require(row['compiler_removed'] is True and row['planner_sha256'] == first['planner']['sha256']
                and row['baseline'] == ('plain-help' if row['case'] == 'help' else 'sha256sum'),
                'Missing build comparison')
        for side in ('base', 'planner'):
            samples = row[side]
            require(len(samples) == 10 and type(row['fork_kib']) is int and row['fork_kib'] >= 0
                    and all(len(pair) == 2 and all(type(x) is int and x > 0 for x in pair)
                            and pair[1] > row['fork_kib'] for pair in samples), 'Invalid time or memory')
