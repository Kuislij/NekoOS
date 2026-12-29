"""Run a closed x64 experiment on two offline overlays, then verify a clean third boot."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time

import arch_vm as vm
import arch_windows_kit as kit
from arch_windows_kit import require
import arch_windows_runner as runner
import arch_windows_test as qa
import windows_native as samples
import windows_native_report as report

PREFIX = 'arch-windows-native'
WORKERS = ('neko-native-qa', 'neko-usage-qa')
CONTROL = '0181494ddd0e1e80ab02e8bc1767b5ce06a549f1aa867f2933d5b8b37787f7da'
INPUTS = (['compat/windows/' + name for name in ('Cargo.toml', 'Cargo.lock', 'runner/formats.rs',
                                                   'native/main.rs', 'native/image.rs', 'native/win32.rs',
                                                   'native/usage.rs', 'native/sealed.rs')]
          + ['compat/windows/probes/' + name for name in samples.SOURCES]
          + ['tools/' + name for name in ('arch_vm.py', 'arch_windows_kit.py', 'arch_windows_test.py',
                                          'arch_windows_runner.py', 'arch_windows_native.py', 'arch_native_guest.py',
                                          'windows_native.py', 'windows_native_report.py', 'Build-WindowsProbes.ps1')])

CLEAN = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test "$(uname -m)" = x86_64
test ! -e /opt/neko-native-qa
test ! -e /opt/neko-usage-qa
test ! -e /usr/local/bin/neko
test ! -e /usr/local/lib/nekoos/windows/neko-win32.exe
test ! -e "$HOME/.neko-windows"
test ! -e "$HOME/.wine"
test ! -e /usr/bin/wine
test ! -e /usr/bin/wineserver
test ! -e /usr/bin/proton
test -x /usr/bin/bwrap
test -z "$(pacman -Qq | grep -Ei '^(wine($|-)|proton($|-)|ntsync-autoload$)' || true)"
test -z "$(pgrep -ix 'wine|wineserver|wine64|proton' || true)"
'''

OBSERVER = r'''
sudo -n install -m 0555 /mnt/neko-usage-qa /opt/neko-usage-qa
cmp /mnt/neko-usage-qa /opt/neko-usage-qa
'''

NATIVE_INSTALL = r'''
test ! -e /mnt/runner
test -z "$(find /mnt -maxdepth 1 -name '*.pkg.tar.zst' -print -quit)"
sudo -n install -d -m 0755 /opt/neko-native-qa
sudo -n install -m 0555 /mnt/neko-native-qa /opt/neko-native-qa/neko-native-qa
sudo -n install -m 0444 /mnt/*.exe /opt/neko-native-qa
sudo -n install -m 0444 /mnt/Upper.exe "/opt/neko-native-qa/Filter 02.exe"
sudo -n install -m 0444 /mnt/Append.exe "/opt/neko-native-qa/Editor 02.exe"
for f in /mnt/*.exe /mnt/neko-native-qa; do cmp "$f" "/opt/neko-native-qa/${f##*/}"; done
'''

NATIVE_END = r'''
test ! -e "$HOME/.wine"
test ! -e "$HOME/.neko-windows"
test -z "$(find "$HOME" -maxdepth 1 -name 'neko-x64-*' -print -quit)"
test -z "$(find /opt/neko-native-qa -name '*.exe' -perm /0111 -print -quit)"
test -z "$(pgrep -x 'neko-native-qa|neko-usage-qa|wineserver|wine' || true)"
test -z "$(find /proc/sys/fs/binfmt_misc -maxdepth 1 -type f -iname '*wine*' -print -quit)"
cmp /mnt/Upper.exe "/opt/neko-native-qa/Filter 02.exe"
cmp /mnt/Append.exe "/opt/neko-native-qa/Editor 02.exe"
for f in /mnt/*.exe /mnt/neko-native-qa; do cmp "$f" "/opt/neko-native-qa/${f##*/}"; done
'''


def prepare(base, x86, challenge, root=vm.ROOT):
    """The on-disk Windows references and expected outputs stay on the host."""
    vm.safe_directory(base / 'x64/kit')
    reference = report.read(base / 'reference.json')
    meta, programs = samples.fixture(base, root)
    require(meta == reference['fixture'] and meta['binaries']['x64'] == report.APPROVED,
            'Use the audited x64 pair from the Windows run')
    rows = [case for case, _ in report.cases(reference, challenge)]
    # Only the two original EXEs are given to Wine. These deliberately
    # rejected controls stay on the native QA medium.
    if x86 is not None:
        vm.safe_regular(x86)
        require(x86.stat().st_size <= 256 * 1024, 'Oversized x86 control')
        incompatible = vm.read_regular(x86)
        require(samples.sha(incompatible) == CONTROL, 'Expected the reviewed x86 Trace.exe from #82')
    else:
        # Valid only as format identification input. No instructions.
        header = bytearray(1024)
        header[:2] = b'MZ'
        header[24] = 64
        header[60] = 128
        header[128:132] = b'PE\0\0'
        for off, value in ((132, 0x14c), (134, 1), (148, 224), (150, 2), (152, 0x10b),
                           (212, 512), (220, 3), (392, 512), (396, 512)):
            header[off:off + 2] = value.to_bytes(2, 'little')
        incompatible = bytes(header)
    upper = programs['Upper.exe']
    require(upper.count(b'KERNEL32.dll') == upper.count(b'ReadFile\0') == 1, 'Unexpected QA layout')
    rejected = {'Incompatible.exe': incompatible,
                'Dependency.exe': upper.replace(b'KERNEL32.dll', b'MISSING0.dll'),
                'Function.exe': upper.replace(b'ReadFile\0', b'WaitFile\0'),
                'Changed.exe': upper[:-1] + bytes([upper[-1] ^ 1])}
    return reference, programs, rows, rejected


def compile_workers(root, work):
    src = root / 'compat/windows'
    target = work / 'target'
    # Never fetch dependencies inside a boot or ignore Cargo.lock.
    env = dict(os.environ, CARGO_TARGET_DIR=str(target),
               CARGO_ENCODED_RUSTFLAGS='\x1f'.join(('-Dwarnings', '--remap-path-prefix', f'{root}=.')))
    options = ['--frozen', '--no-default-features', '--features', 'native-qa',
               '--bin', WORKERS[0], '--bin', WORKERS[1]]
    started = time.monotonic_ns()
    subprocess.run(['cargo', 'build', '--release', *options], cwd=src, env=env, check=True, timeout=600)
    elapsed = (time.monotonic_ns() - started) // 1_000_000
    output = {}
    for name in WORKERS:
        file = target / 'release' / name
        vm.safe_regular(file)
        output[name] = dict(size=file.stat().st_size, sha256=vm.sha256_file(file))
    return dict(build_ms=elapsed, rustc=subprocess.check_output(['rustc', '--version'], text=True).strip(),
                outputs=output)


def medium(root, work, mode, programs, rows, rejected, result):
    folder = work / mode
    folder.mkdir()
    dest = folder / 'files'
    dest.mkdir()
    for name, blob in programs.items():
        (dest / name).write_bytes(blob)
    (dest / 'cases.json').write_text(json.dumps(rows, separators=(',', ':')), encoding='ascii')
    shutil.copyfile(root / 'tools/arch_native_guest.py', dest / 'native-guest.py')
    for exe in WORKERS if mode == 'native' else WORKERS[1:]:
        shutil.copyfile(work / 'target/release' / exe, dest / exe)
        require(vm.sha256_file(dest / exe) == result['workers']['outputs'][exe]['sha256'], 'Different QA worker')
    if mode == 'native':
        for name, blob in rejected.items():
            (dest / name).write_bytes(blob)
        return kit.pack(folder, dest, size='16M')
    result['runner'] = runner.build(root, dest / 'runner', work)
    kit.packages(root, dest)
    return kit.pack(folder, dest)


def exercise(guest, mode):
    guest.check('desktop_environment\n' + f'python3 -IB /mnt/native-guest.py {mode}', 'NEKO_WORKER_' + mode.upper())
    tag = f'NEKO_X64 {mode} '
    return [json.loads(line[len(tag):]) for line in guest.content().splitlines() if line.startswith(tag)]


def run(base, timeout, x86=None):
    root = vm.ROOT
    logs = vm.safe_directory(root / 'build/logs', create=True)
    images, hashes, boot = vm.verify_images(root)
    require(boot == 'grub', 'The x64 laboratory needs a GRUB desktop')
    challenge = secrets.token_hex(16)
    reference, programs, rows, rejected = prepare(base, x86, challenge)

    def inputs():
        return {name: vm.sha256_file(root / name) for name in INPUTS}

    result = dict(schema=2, suite=samples.SUITE, result='running', network='none',
                  original_sha256=report.APPROVED, reference_sha256=vm.sha256_file(base / 'reference.json'),
                  challenge=challenge, system_sha256=hashes['system-template.img'], packages_sha256=hashes['packages.lock'],
                  controls={k: samples.sha(v) for k, v in rejected.items()}, inputs=inputs(),
                  acceleration=vm.acceleration()[1], qemu=subprocess.check_output(
                      ['qemu-system-x86_64', '--version'], text=True, timeout=10).splitlines()[0],
                  wine_packages={name: sha for name, _, sha in kit.PACKAGES.values()},
                  native_without_wine=False, restored=False, media={}, events={}, comparison={})
    summary = logs / f'{PREFIX}-summary.json'

    def save():
        with vm.open_guarded_log(summary) as stream:
            stream.write((json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode())

    def record(guest, mode):
        print('NEKO_X64_BEGIN', mode, flush=True)
        result['events'][mode] = exercise(guest, mode)
        save()
        if mode == 'wine':
            rows = result['events'][mode]
            require(len(rows) >= 3 and set(rows[-2]) == {'wine_prefix_control'}, 'Missing profile control')
            result.update(rows.pop(-2))
            save()
            report.check_wine_prefix(result['wine_prefix_control'], rows[0])
        row = report.evaluate(reference, challenge, mode, result['events'][mode])
        result['comparison'][mode] = row
        save()
        print('NEKO_X64_CHECK', mode, row['warm_median'], 'differences', len(row['differences']), flush=True)

    save()
    with tempfile.TemporaryDirectory(prefix='win-x64-', dir=root / 'build') as name:
        work = Path(name)
        result['workers'] = compile_workers(root, work)
        for stage in ('native', 'control', 'clean'):
            disk = work / (stage + '.qcow2')
            vm.create_qcow(disk, images / 'system-template.img')
            cmd = vm.qemu_command(disk, boot, headless=True, offline=True, no_reboot=True)
            if stage != 'clean':
                media, checksum = medium(root, work, stage, programs, rows, rejected, result)
                result['media'][stage] = checksum
                cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
            with vm.Guest(cmd, logs / f'{PREFIX}-{stage}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.check(vm.DESKTOP_CHECK + '\n' + CLEAN, 'NEKO_X64_FRESH')
                if stage != 'clean':
                    guest.check(qa.MOUNT.replace('@SHA@', checksum) + OBSERVER, 'NEKO_X64_MEDIA')
                if stage == 'native':
                    guest.check(NATIVE_INSTALL, 'NEKO_X64_WORKER')
                    record(guest, 'native')
                    guest.check(NATIVE_END, 'NEKO_X64_END')
                    result['native_without_wine'] = True
                elif stage == 'control':
                    guest.check(qa.INSTALL + qa.CHECK, 'NEKO_X64_STOCK_WINE')
                    record(guest, 'wine')
                    guest.check(qa.RUNNER_INSTALL + qa.RUNNER_CHECK + qa.CHECK, 'NEKO_X64_CONTROL')
                    record(guest, 'neko')
                    guest.check(qa.CHECK + qa.RUNNER_CHECK, 'NEKO_X64_CONTROL_END')
                else:
                    guest.check(CLEAN + '\ntest ! -e /dev/vdb\n', 'NEKO_X64_RESTORED')
                guest.poweroff()
            save()
    require(not work.exists() and inputs() == result['inputs'] and
            vm.sha256_file(images / 'system-template.img') == result['system_sha256']
            and vm.sha256_file(base / 'reference.json') == result['reference_sha256'],
            'Temporary state remained or an input changed')
    for exe, sha in report.APPROVED.items():
        require(vm.sha256_file(base / 'x64/kit' / exe) == sha, 'Host fixture changed')
    result['restored'] = True
    equal = not any(r['differences'] for r in result['comparison'].values())
    result['result'] = 'match' if equal else 'differences'
    save()
    report.replay(base / 'reference.json', summary)
    print('NEKO_X64_FINISHED', result['result'], flush=True)
    return 0 if equal else 1
