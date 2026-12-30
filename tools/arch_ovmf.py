#!/usr/bin/env python3
"""Exercise a signed Live chain, key rollover, revocation and rescue on a throwaway OVMF only."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_iso as iso
import arch_live_disks as guards
import arch_ovmf_keys as keys
import arch_ovmf_media as media
import arch_ovmf_report as report
from arch_report import replay, require
from arch_ventoy_stage import bundle
import arch_vm as vm

ROOT = vm.ROOT


def machine(usb, variables, socket, probes, token):
    usb.check()
    require(re.fullmatch('[a-f0-9]{32}', token) and socket.parent == variables.parent, 'Wrong OVMF test session')
    media.private(variables.parent)
    require(variables.name == 'vars.fd' and vm.safe_regular(variables, writable=True).st_uid == os.getuid()
            and vm.safe_regular(variables).st_size == vm.safe_regular(media.TEMPLATE).st_size, 'Unexpected NVRAM file')
    cmd = iso.qemu_command(usb.file, True, True, (media.FIRMWARE, variables), socket, test=True)
    cmd[cmd.index('-nic') + 1] = 'none'
    cmd[cmd.index('-machine') + 1] = 'q35,smm=on'
    cmd.extend(['-global', 'driver=cfi.pflash01,property=secure,value=on', '-global', 'ICH9-LPC.disable_s3=1',
                '-smbios', 'type=1,product=NekoOSOVMFQA,serial=' + token])
    require(not {'-kernel', '-initrd', '-append'} & set(cmd)
            and cmd[cmd.index('-drive') + 1].endswith('format=raw,readonly=on')
            and 'usb-storage,drive=live,removable=on,bootindex=1' in cmd,
            'Boot the read-only virtual USB through OVMF')
    for probe in probes:
        cmd.extend(probe.arguments())
    return cmd


def denied(content):
    require(not any(marker in content for marker in ('NEKO_QA_', 'NEKO_ARCH_READY', 'Kernel panic',
                                                      'running early hook', 'BdsDxe: starting Boot')),
            'Firmware ran a rejected boot file')
    return next((line for line in content.splitlines() if report.DENIAL.fullmatch(line)), None)


def transport_stalled(elapsed, count, text):
    """Only before the firmware has read even 1 MiB of the 250+ MiB boot file."""
    return (elapsed >= 40 and type(count) is int and 0 <= count < media.MIB
            and not any(word in text for word in ('Access Denied', 'Security Violation', 'starting Boot',
                                                   'running early hook', 'Kernel panic', 'NEKO_')))


@contextmanager
def connected(cmd, socket, log, timeout, variables, before, probes, stalls):
    # On nested KVM the USB controller can stop at the partition table.
    # Only retry this transport failure, on the same pflash, before the
    # kernel starts. Never retry a signature, root or guest check.
    deadline = time.monotonic() + timeout
    for attempt in range(3):
        require(not os.path.lexists(socket), 'Stale QMP socket')
        started = time.monotonic()
        require(deadline > started, 'OVMF timeout')
        with vm.Guest(cmd, log, timeout=deadline - started) as guest:
            while not socket.exists():
                require(guest.process.poll() is None and time.monotonic() < guest.deadline, 'No QMP socket')
                time.sleep(.1)
            guest.qmp = vm.QMP(socket)
            while True:
                require(guest.process.poll() is None and time.monotonic() < deadline, 'Early OVMF exit or timeout')
                stats = guest.qmp.execute('query-blockstats')
                count, = (r['stats']['rd_bytes'] for r in stats if r['device'] == 'live')
                text = guest.content()
                if count >= media.MIB or 'Access Denied' in text or 'Security Violation' in text:
                    yield guest
                    return
                elapsed = time.monotonic() - started
                if transport_stalled(elapsed, count, text):
                    require(attempt < 2, 'OVMF could not read the virtual USB after two retries')
                    for probe in probes:
                        probe.counters(stats)
                    guest.qmp.execute('quit')
                    require(guest.process.wait(timeout=20) == 0, 'Failed to stop an unreadable USB boot')
                    break
                time.sleep(.4)
        store = keys.digests(keys.variables(variables))
        require(store == before, 'Signature databases changed before loading the USB')
        disks = {disk.bus: disk.unchanged() for disk in probes}
        stalls.append(dict(read=count, elapsed_ms=int(elapsed * 1000), databases=store, disks=disks))
        print('NEKO_OVMF_USB_RETRY', log.stem, count, 'bytes before the kernel', flush=True)


def rejection(guest, image):
    # A missing USB device, timeout or firmware boot menu proves nothing about trust.
    while time.monotonic() < guest.deadline and guest.process.poll() is None:
        reason = denied(guest.content())
        if reason:
            guest.qmp.screenshot(image)
            guest.qmp.execute('quit')
            require(guest.process.wait(timeout=20) == 0, 'Failed to close OVMF')
            return dict(reason=reason, kernel=False, screen=vm.sha256_file(image))
        time.sleep(.2)
    raise RuntimeError(f'No explicit OVMF rejection in {guest.log}')


def wrong_root(guest):
    guest.wait('NEKO_QA_REJECTED_ROOT')
    require(guest.process.wait(timeout=50) == 0, 'Bad root did not shut down')
    text = guest.content()
    require('Power down' in text and 'NEKO_QA_MEASURING_ROOT' in text and 'NEKO_QA_VERIFIED_ROOT' not in text
            and 'NEKO_ARCH_READY' not in text, 'The signed initramfs did not reject the mismatched root')
    return dict(root='NEKO_QA_REJECTED_ROOT', desktop=False, poweroff=True)


def desktop(guest, token, info, before, after, update, probes, image):
    guest.wait_for_shell()
    text = guest.content()
    marker = 'NEKO_QA_VERIFIED_ROOT ' + info['root_sha512']
    require(text.splitlines().count(marker) == 1 and 'NEKO_QA_REJECTED_ROOT' not in text
            and text.index(marker) < text.index('NEKO_ARCH_READY'), 'Root not verified before userspace')
    guest.check(vm.DESKTOP_CHECK, 'NEKO_TRUST_XFCE')
    internal = dict(desktop=guards.guest_check(guest, probes, 'desktop'))
    gpu = ui.inventory(guest)
    card, = gpu['cards']
    require(gpu['firmware'] == 'uefi' and gpu['live'] is True and gpu['kernel'] == info['kernel']
            and gpu['default_route'] is False and gpu['can_install'] is False, 'Unexpected Live guest')
    graphics = dict(pci=card['pci'], driver=card['driver'], gl=gpu['gl']['mode'])
    guest.qmp.screenshot(image)
    internal['access'] = guards.guest_check(guest, probes, 'access')
    internal['end'] = guards.guest_check(guest, probes, 'end')
    runtime = keys.observe(guest, token, info['kernel'], before, after, update)
    stats = guest.qmp.execute('query-blockstats')
    internal['qmp'] = {disk.bus: disk.counters(stats) for disk in probes}
    guest.poweroff(timeout=125)
    return dict(runtime=runtime, graphics=graphics, root=info['root_sha512'], screen=vm.sha256_file(image),
                desktop=True, poweroff=True, internal=internal)


def boot(folder, trial, media_set, updates, probes, data, timeout):
    case, signer, build, phase, outcome = trial
    usb = media_set[build]
    usb.select(folder / (signer + '.efi'), data['signed'][signer])
    variables = folder / 'vars.fd'
    before = keys.digests(keys.variables(variables))
    after = data['states'][phase]
    nv_in = vm.sha256_file(variables)
    last = data['boots'][-1] if data['boots'] else None
    require(before == (last['after'] if last else data['states']['initial'])
            and nv_in == (last['nvram_out'] if last else data['initial_nvram']), 'Lost NVRAM between boots')
    socket = folder / (case + '.sock')
    token = uuid.uuid4().hex
    cmd = machine(usb, variables, socket, probes, token)
    image = ROOT / f'out/previews/arch-ovmf-{case}.png'
    log = ROOT / f'build/logs/arch-ovmf-{case}.log'
    print('NEKO_OVMF_BOOT', case, signer, build, flush=True)
    stalls = []
    with connected(cmd, socket, log, timeout, variables, before, probes, stalls) as guest:
        try:
            if outcome == 'firmware-denied':
                evidence = rejection(guest, image)
            elif outcome == 'root-denied':
                evidence = wrong_root(guest)
            else:
                update = updates.get(report.ACTIONS.get(case))
                evidence = desktop(guest, token, data['files'][build], before, after, update, probes, image)
        except Exception:
            if guest.process.poll() is None:
                try:
                    guest.qmp.screenshot(image.with_name('arch-ovmf-failure.png'))
                except (OSError, RuntimeError, ValueError):
                    pass
            raise
    usb.check()
    disks = {disk.bus: disk.unchanged() for disk in probes}
    if outcome == 'xfce':
        evidence['internal']['after_sha256'] = disks
    require(keys.digests(keys.variables(variables)) == after, 'Guest and OVMF database readback differ')
    print('NEKO_OVMF_PASSED_STEP', case, outcome, phase, flush=True)
    return dict(case=case, outcome=outcome, before=before, after=after, nvram_in=nv_in, stalls=stalls,
                nvram_out=vm.sha256_file(variables), evidence=evidence, disks=disks,
                uki=data['signed'][signer], iso=data['files'][build]['sha256'])


def platform():
    for tool in ('virt-fw-vars', 'openssl', 'sbsign', 'sbverify', 'cert-to-efi-sig-list', 'sign-efi-sig-list',
                 'ukify', 'unsquashfs', 'xorriso', 'zstd', 'cpio', 'mmd', 'mcopy', 'mtype', 'qemu-system-x86_64'):
        require(shutil.which(tool), 'Missing ' + tool)
    guards.preflight()
    version = media.run('qemu-system-x86_64', '--version').decode().split()[3]
    return dict(machine='q35', arch='x86_64', smm=True, network='none', physical=False, firmware='OVMF',
                usb='readonly', production=False, key_storage='temporary-tmpfs', qemu=version,
                accelerator=vm.acceleration()[1])


def firmware_hashes():
    result = {}
    for key, path in (('code', media.FIRMWARE), ('template', media.TEMPLATE)):
        vm.safe_regular(path)
        result[key] = vm.sha256_file(path)
    return result


def exercise(folder, args):
    data = dict(schema=1, platform=platform(), firmware=firmware_hashes(), boots=[], files={},
                sources={p: vm.sha256_file(ROOT / p) for p in report.SOURCES})
    kits = {'previous': bundle(args.previous), 'candidate': bundle(args.candidate)}
    require(kits['previous'].commit != kits['candidate'].commit, 'Need different versions')
    volumes = {}
    for name, kit in kits.items():
        dest = folder / name
        dest.mkdir(mode=0o700)
        print('NEKO_OVMF_PREPARE', name, kit.commit, flush=True)
        data['files'][name] = media.unsigned(dest, kit)
        volumes[name] = media.Medium(dest, kit)
    report.check_builds(data['files'])
    certs, signed, updates = media.sign(folder)
    data['signed'] = signed
    data['certificates'] = keys.digests(certs)
    data['updates'] = {k: v.metadata() for k, v in updates.items()}
    path = folder / 'vars.fd'
    data['states'] = keys.plans(keys.variables(path), certs)
    report.check_states(data)
    data['initial_nvram'] = vm.sha256_file(path)
    probes = [guards.create(folder, bus) for bus in guards.BUSES]
    data['fixtures'] = {p.bus: dict(serial=p.identifier, partitions=p.partitions, before_sha256=p.sha256)
                        for p in probes}
    for trial in report.TRIALS:
        data['boots'].append(boot(folder, trial, volumes, updates, probes, data, args.timeout))
    require(data['firmware'] == firmware_hashes(), 'OVMF file or template changed')
    require(all(vm.sha256_file(ROOT / p) == h for p, h in data['sources'].items()), 'Scripts changed')
    require(all(bundle(kit.file.parent) == kit for kit in kits.values()), 'Input kit changed')
    data['result'] = 'passed'
    return data


def run(args):
    require(sys.platform == 'linux' and os.geteuid() and not str(ROOT).startswith('/mnt/'),
            'Run as an ordinary Linux user in the Linux filesystem')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    vm.safe_directory(ROOT / 'out/previews', create=True)
    base = vm.safe_directory(ROOT / 'build/archiso', create=True)
    require(shutil.disk_usage(base).free >= 12 * 1024**3, 'Need 12 GiB of temporary Linux space')
    summary = logs / 'arch-ovmf-summary.json'
    vm.safe_directory(ROOT / 'build/arch', create=True)
    with vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True), vm.file_lock(base / '.vm.lock'):
        with vm.open_guarded_log(summary) as out:
            out.write(b'{"result":"running"}\n')
        with tempfile.TemporaryDirectory(prefix='efi-', dir=base) as temp:
            data = exercise(Path(temp), args)
        result = report.validate(data)
        with vm.open_guarded_log(summary) as out:
            out.write((json.dumps(data, indent=2) + '\n').encode())
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--previous', type=Path, help='Trusted clean prior Live kit in Linux')
    parser.add_argument('--candidate', type=Path, help='Trusted clean new Live kit in Linux')
    parser.add_argument('--timeout', type=int, default=900, help='Maximum seconds per boot')
    parser.add_argument('--verify', type=Path, help='Read a saved report without booting')
    parser.add_argument('--commit', help='Verify test sources against this full commit with --verify')
    args = parser.parse_args()
    if args.verify:
        if args.previous or args.candidate:
            parser.error('the offline verifier takes no Live media')
        result = replay(args.verify, report.validate, lambda d: report.check_sources(d, args.commit), args.commit is not None)
    else:
        if not args.previous or not args.candidate or args.timeout < 1 or args.commit:
            parser.error('provide --previous, --candidate and a positive timeout')
        result = run(args)
    print('NEKO_OVMF_PASSED', json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, sp.SubprocessError) as error:
        raise SystemExit('Secure Boot QA failed: ' + str(error))
