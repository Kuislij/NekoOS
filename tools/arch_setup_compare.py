#!/usr/bin/env python3
"""Compare the two reviewed launchers around #52, in one disposable boot."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import textwrap

import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_rebuild as native
import arch_windows_test as windows
from arch_windows_kit import require

PREVIOUS = '299448ba4d285fb21e6d73ecf91667bc85d70f7d'
REPORTS = ('windows-native-viewer-2026-12-28.json', 'windows-native-setup-2026-12-29.json')
PAIRS = 40
CASES = ('help', 'exe', 'msi')
BUILD = r'''
test "$(pwd)" = "$HOME/build-plan"
cp runner/main.rs main.saved
base64 -d >runner/main.rs <<'RUST'
@PRIOR@
RUST
echo '@SHA@  runner/main.rs' | sha256sum -c -
env -i PATH=/usr/bin HOME="$HOME" LC_ALL=C.UTF-8 CARGO_HOME="$PWD/home" CARGO_NET_OFFLINE=true \
    cargo build --frozen --release --jobs 2 --target-dir target-planner
install -m 0700 target-planner/release/neko earlier
mv main.saved runner/main.rs
echo '@EARLIER@  earlier' | sha256sum -c -
echo '@CURRENT@  planner' | sha256sum -c -
'''

MEASURE = r'''
desktop_environment
cd "$HOME/build-plan"
python3 -IBS - <<'PY'
import os, json, runpy, subprocess
from pathlib import Path
sample = runpy.run_path('/mnt/build-tools/build.py')['sample']
assert os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}
assert not any(Path('/usr/bin', n).exists() for n in ('cargo','rustc'))
names = ('earlier','planner')
for case,path in [('help',None),('exe','/mnt/x64/kit/Game.exe'),('msi','/mnt/runner/notice-x64.msi')]:
    args = ['plan','--json','--',path] if path else ['--help']
    commands = [[str(Path.cwd()/name),*args] for name in names]
    if path:
        results = [json.loads(subprocess.check_output(c, timeout=15)) for c in commands]
        assert results[0] == results[1] and results[0]['can_launch'] is (case == 'exe')
    for cmd in commands:
        sample(cmd)
    pairs=[]
    for i in range(@PAIRS@):
        order = commands if i%2 == 0 else commands[::-1]
        values = [sample(cmd) for cmd in order]
        pairs.append(values if i%2 == 0 else values[::-1])
    print("NEKO_PAIR " + json.dumps(dict(case=case,pairs=pairs),separators=(',',':')),flush=True)
assert not (Path.home()/'.neko-windows').exists()
PY
'''


def sources(root):
    reports = [vm.read_json(root / 'docs/validation' / path) for path in REPORTS]
    inputs = [r['runner']['native_source']['inputs'] for r in reports]
    for report in reports:
        require(report['result'] == 'passed', 'Missing native evidence')
        native.verify(report['native'])
    old = subprocess.check_output(['git', 'show', PREVIOUS + ':compat/windows/runner/main.rs'],
                                  cwd=root, timeout=12)
    require(hashlib.sha256(old).hexdigest() == inputs[0]['runner/main.rs'], 'Different previous launcher')
    for path, digest in inputs[0].items():
        if path != 'runner/main.rs':
            require(inputs[1][path] == digest, 'Different shared sources')
    require(inputs[1] == {n: vm.sha256_file(root / 'compat/windows' / n) for n in native.FILES},
            'Use the source revision recorded in the comparison')
    binaries = [r['native'][0]['planner'] for r in reports]
    script = BUILD.replace('@PRIOR@', textwrap.fill(base64.b64encode(old).decode(), 76))
    script = script.replace('@SHA@', inputs[0]['runner/main.rs']).replace('@EARLIER@', binaries[0]['sha256'])
    return script.replace('@CURRENT@', binaries[1]['sha256']), binaries


def summarize(rows):
    require([r['case'] for r in rows] == list(CASES), 'Incomplete benchmark')
    medians = {}
    for case in rows:
        pairs = case['pairs']
        require(len(pairs) == PAIRS and all(len(p) == 2 and all(len(row) == 2 and all(
            type(n) is int and n > 0 for n in row) for row in p) for p in pairs), 'Invalid paired measurement')
        medians[case['case']] = {
            'us': [statistics.median(p[i][0] for p in pairs) for i in (0, 1)],
            'rss_kib': [statistics.median(p[i][1] for p in pairs) for i in (0, 1)],
            'paired_delta_us': statistics.median(p[1][0] - p[0][0] for p in pairs),
        }
    return medians


def compare(root, probes):
    script, binaries = sources(root)
    images, hashes, mode = vm.verify_images(root)
    require(mode == 'grub', 'The QA disk must use GRUB')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    with tempfile.TemporaryDirectory(prefix='win-compare-', dir=root / 'build') as name:
        work = Path(name)
        media, checksum, _, _ = kit.medium(probes, work, root, runner=True, desktop=True, rebuild=True)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=work / 'compare.sock',
                              offline=True, no_reboot=True)
        cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
        build = native.INSTALL.replace('sudo -n pacman --config /run/neko-build-qa.conf --noconfirm -R',
                                       script + '\nsudo -n pacman --config /run/neko-build-qa.conf --noconfirm -R')
        with vm.Guest(cmd, logs / 'arch-compare-setup.log', timeout=1300) as guest:
            guest.wait_for_shell()
            guest.check(vm.DESKTOP_CHECK, 'NEKO_DESKTOP_COMPARE')
            guest.check(windows.MOUNT.replace('@SHA@', checksum), 'NEKO_MEDIUM_COMPARE')
            guest.check(build, 'NEKO_BOTH_COMPILED')
            guest.check(windows.INSTALL + windows.RUNNER_INSTALL + windows.CHECK, 'NEKO_BOTH_READY')
            guest.check(MEASURE.replace('@PAIRS@', str(PAIRS)), 'NEKO_BOTH_SAMPLED')
            rows = [vm.parse_json(line.split(' ', 1)[1], 'Paired sample') for line in guest.content().splitlines()
                    if line.startswith('NEKO_PAIR ')]
            guest.poweroff()
    result = dict(schema=1, result='passed', previous=PREVIOUS, reports=REPORTS, binaries=binaries,
                  system_sha256=hashes['system-template.img'], qa_medium=checksum, network=False,
                  acceleration=vm.acceleration()[1], pairs_per_case=PAIRS, medians=summarize(rows), samples=rows)
    with vm.open_guarded_log(logs / 'arch-compare-setup.json') as f:
        f.write((json.dumps(result, separators=(',', ':')) + '\n').encode())
    print('NEKO_SETUP_COMPARISON_PASSED', result['medians'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--kit', type=Path, required=True)
    args = parser.parse_args()
    if os.getuid() == 0 or sys.platform != 'linux' or str(vm.ROOT).startswith('/mnt/'):
        parser.error('Run as an ordinary Linux user in the native workspace')
    with vm.file_lock(vm.ROOT / 'build/arch/.test.lock'), vm.file_lock(vm.ROOT / 'build/arch/.build.lock', shared=True):
        compare(vm.ROOT, vm.safe_directory(args.kit.absolute()))
