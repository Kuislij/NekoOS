"""Compare Desk/Relay in a Wine-free Linux worker and stock Wine. Never boot a user disk."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_native as native
import arch_windows_test as qa
import windows_collisions as col
import windows_pair as pair
import windows_pair_report as report
from arch_windows_kit import require

PREFIX = 'arch-windows-pair'
WORKER = 'neko-pair-qa'
INPUTS = (['compat/windows/pair/' + n for n in ('Cargo.toml', 'Cargo.lock', 'main.rs', 'store.rs', 'handles.rs',
                                                 'abi.rs', 'registry.rs')]
          + ['compat/windows/native/sealed.rs']
          + ['compat/windows/probes/' + n for n in pair.SOURCES]
          + ['tools/' + n for n in ('arch_vm.py', *kit.KIT_TOOLS, 'arch_windows_test.py',
                                     'arch_windows_native.py', 'arch_windows_pair.py', 'arch_pair_guest.py',
                                     'windows_pair.py', 'windows_pair_report.py', 'windows_native_report.py',
                                     'Build-WindowsProbes.ps1')])

FRESH = r'''
test ! -e /opt/neko-pair-qa
test ! -e "$HOME/.pair-qa"
test ! -e /var/lib/neko-pair-peer
! getent passwd neko-pair-peer
! getent passwd 1101
'''
INSTALL = r'''
test ! -e /opt/neko-pair-qa
sudo -n install -d -m 0755 /opt/neko-pair-qa
for f in Desk.exe Relay.exe windows_pair.py arch_pair_guest.py; do
    sudo -n install -m 0444 "/mnt/$f" "/opt/neko-pair-qa/$f"
    cmp "/mnt/$f" "/opt/neko-pair-qa/$f"
done
'''
NATIVE = r'''
test -z "$(find /mnt -maxdepth 1 -name '*.pkg.tar.zst' -print -quit)"
sudo -n useradd -M -u 1101 -d /var/lib/neko-pair-peer -s /usr/bin/nologin neko-pair-peer
sudo -n install -d -m 0700 -o neko-pair-peer -g neko-pair-peer /var/lib/neko-pair-peer
for v in 1 2; do
    dir=/opt/neko-pair-qa/$v
    sudo -n install -d -m 0755 "$dir"
    sudo -n install -m 0555 "/mnt/worker-$v" "$dir/neko-pair-qa"
    sudo -n install -m 0444 "/mnt/digest-$v" "$dir/digest"
    cmp "/mnt/worker-$v" "$dir/neko-pair-qa"
done
'''
GAUGE = r'''
for f in Gauge.exe windows_collisions.py; do
    sudo -n install -m 0444 "/mnt/$f" "/opt/neko-pair-qa/$f"
    cmp "/mnt/$f" "/opt/neko-pair-qa/$f"
done
'''
FINISH = r'''
test -z "$(pgrep -x neko-pair-qa || true)"
test -z "$(pgrep -ix 'desk.exe|relay.exe|gauge.exe|wineserver' || true)"
'''


def prepare(root, base, *, collisions=False):
    vm.safe_directory(base / 'x64/kit')
    reference = report.read(base / 'reference.json')
    if collisions:
        numbers = col.check_reference(reference, root)
        fixture, samples = col.fixture(base, root)
        expected = 'collisions-windows-2026-12-29.json'
    else:
        numbers = report.check_reference(reference)
        fixture, samples = pair.fixture(base, root)
        expected = 'pair-windows-2026-12-29.json'
    # A new Windows measurement generates two fresh document contents.
    # Derive the observations from those numbers, never from the log.
    recorded = report.read(root / 'docs/validation' / expected)
    steps = (col if collisions else pair).expected(numbers)
    report.same(reference, dict(recorded, documents=numbers, steps=steps),
                'Expected the same Windows environment, programs and observations')
    report.same(fixture, recorded['fixture'], 'Expected the reviewed fixture')
    return samples, numbers


def compile_workers(root, base, work):
    target = work / 'target'
    result = {}
    src = root / 'compat/windows/pair'
    env = dict(os.environ, CARGO_TARGET_DIR=str(target), NEKO_PAIR_KIT=str(base),
               CARGO_ENCODED_RUSTFLAGS='\x1f'.join(('-Dwarnings', '--remap-path-prefix', f'{root}=.')))
    for generation in ('1', '2'):
        flags = ['--release', '--frozen', '-j2']
        if generation == '2':
            flags += ['--features', 'next-profile']
        subprocess.run(['cargo', 'test', *flags, '--', '--include-ignored'], cwd=src, env=env, check=True, timeout=600)
        subprocess.run(['cargo', 'build', *flags], cwd=src, env=env, check=True, timeout=600)
        file = target / 'release' / WORKER
        vm.safe_regular(file)
        dest = work / ('worker-' + generation)
        shutil.copyfile(file, dest)
        result[generation] = dict(bytes=dest.stat().st_size, sha256=vm.sha256_file(dest))
    require(result['1']['sha256'] != result['2']['sha256'], 'Expected two different generations')
    return result


def pack(root, work, stage, programs, workers):
    area = work / stage
    files = area / 'files'
    files.mkdir(parents=True)
    for name in ('windows_pair.py', 'arch_pair_guest.py'):
        shutil.copyfile(root / 'tools' / name, files / name)
    approved = col.APPROVED if stage == 'collisions' else pair.APPROVED
    require(set(programs) == set(approved), 'Wrong program set')
    if stage == 'collisions':
        shutil.copyfile(root / 'tools/windows_collisions.py', files / 'windows_collisions.py')
    for name, blob in programs.items():
        (files / name).write_bytes(blob)
        require(vm.sha256_file(files / name) == approved[name], 'Wrong program')
    if stage == 'wine':
        kit.packages(root, files)
        return kit.pack(area, files)
    for key, meta in workers.items():
        name = 'worker-' + key
        shutil.copyfile(work / name, files / name)
        require(vm.sha256_file(files / name) == meta['sha256'], 'Changed worker')
        (files / ('digest-' + key)).write_text(meta['sha256'] + '\n', encoding='ascii')
    return kit.pack(area, files, size='16M')


def collect(guest):
    return [json.loads(line[len('NEKO_PAIR '):]) for line in guest.content().splitlines()
            if line.startswith('NEKO_PAIR ')]


def run(base, timeout, *, collisions=False):
    root = vm.ROOT
    logs = vm.safe_directory(root / 'build/logs', create=True)
    images, hashes, boot = vm.verify_images(root)
    require(boot == 'grub', 'The pair experiment needs a GRUB desktop')
    programs, numbers = prepare(root, base, collisions=collisions)
    reference = base / 'reference.json'
    scope = secrets.token_hex(8)
    prefix = 'arch-windows-collisions' if collisions else PREFIX
    modes = ('collisions',) if collisions else report.MODES
    suite = col if collisions else pair
    summary = logs / f'{prefix}-summary.json'

    def inputs():
        names = INPUTS + (report.COLLISION_INPUTS if collisions else [])
        return {name: vm.sha256_file(root / name) for name in names}

    result = dict(schema=1, suite=suite.SUITE, result='running', network='none', windows_guest=False,
                  reference_sha256=vm.sha256_file(reference), programs=suite.APPROVED,
                  system_sha256=hashes['system-template.img'], packages_sha256=hashes['packages.lock'],
                  inputs=inputs(), boots=[], media={}, events={}, native_without_wine=False, restored=False,
                  wine_packages={} if collisions else {name: sha for name, _, sha in kit.PACKAGES.values()})

    def save():
        with vm.open_guarded_log(summary) as f:
            f.write((json.dumps(result, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='win-pair-', dir=root / 'build') as name:
        work = Path(name)
        result['workers'] = compile_workers(root, base, work)
        for stage in modes:
            fresh = stage in ('initial', 'wine', 'clean', 'collisions')
            attach = stage in ('initial', 'wine', 'collisions')
            disk = work / ((stage if fresh else 'initial') + '.qcow2')
            if fresh:
                vm.create_qcow(disk, images / 'system-template.img')
            firmware = vm.uefi_firmware(work) if stage == 'upgrade' else None
            cmd = vm.qemu_command(disk, boot, headless=True, offline=True, no_reboot=True, firmware=firmware)
            result['boots'].append('uefi' if firmware else 'bios')
            if attach:
                media, checksum = pack(root, work, stage, programs, result['workers'])
                result['media'][stage] = checksum
                cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
            print('NEKO_PAIR_STAGE', stage, flush=True)
            with vm.Guest(cmd, logs / f'{prefix}-{stage}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.check(vm.DESKTOP_CHECK + '\n' + native.CLEAN + (FRESH if fresh else ''), 'NEKO_PAIR_DESKTOP')
                if attach:
                    guest.check(qa.MOUNT.replace('@SHA@', checksum) + INSTALL, 'NEKO_PAIR_MEDIA')
                    if stage != 'wine':
                        guest.check(NATIVE + (GAUGE if collisions else ''), 'NEKO_PAIR_WORKERS')
                    else:
                        guest.check('test ! -e /opt/neko-pair-qa/1\ntest ! -e /opt/neko-pair-qa/2\n'
                                    + qa.INSTALL + qa.CHECK, 'NEKO_PAIR_STOCK_WINE')
                if stage == 'clean':
                    guest.check('test ! -e /dev/vdb\n' + FINISH + r'''
python3 -IB - <<'PY'
import json
from pathlib import Path
print('NEKO_PAIR', json.dumps(dict(label="boot", stage="clean", uid=1000,
      kernel=__import__('os').uname().release, boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())))
print('NEKO_PAIR', json.dumps(dict(label="finish", stage="clean", unchanged=True, media=False)))
PY
''', 'NEKO_PAIR_RESTORED')
                else:
                    try:
                        guest.check('desktop_environment\ncd "$HOME"\n'
                                    f'python3 -IBu /opt/neko-pair-qa/arch_pair_guest.py {stage} {scope} '
                                    f'{numbers[0]} {numbers[1]}\n', 'NEKO_PAIR_ACTION')
                        guest.check((qa.CHECK if stage == 'wine' else native.CLEAN) + FINISH, 'NEKO_PAIR_END')
                    finally:
                        result['events'][stage] = collect(guest)
                        save()
                result['events'][stage] = collect(guest)
                guest.poweroff()
            if stage in ('return', 'collisions'):
                result['native_without_wine'] = True
            save()
    require(not work.exists() and inputs() == result['inputs']
            and prepare(root, base, collisions=collisions) == (programs, numbers)
            and vm.sha256_file(images / 'system-template.img') == result['system_sha256']
            and vm.sha256_file(images / 'packages.lock') == result['packages_sha256']
            and vm.sha256_file(reference) == result['reference_sha256'], 'Template, fixture or source changed')
    result.update(restored=True, result='passed')
    save()
    try:
        counts = (report.replay_collisions if collisions else report.replay)(reference, summary)
    except Exception:
        result['result'] = 'mismatch'
        save()
        raise
    print('NEKO_PAIR_PASSED', counts, flush=True)
    return 0
