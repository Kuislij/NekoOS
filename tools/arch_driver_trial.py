"""Driver-specific transaction for a throwaway managed VM. Uses the normal boot selector and recovery."""
from contextlib import contextmanager
import re
import shlex
import time
import uuid

import arch_driver_kit as kit
import arch_graphics_test as graphics
from arch_release_qa import signed_fixture
from arch_report import require
import arch_update as update
import arch_vm as vm

NAMES = {kit.BASE: 'before', kit.NEXT: 'after'}
INSTALL = 'tools/arch_driver_install.py'
GUARD = 'tools/arch_driver_guard.py'
XCONF = '/etc/X11/xorg.conf.d/99-neko-driver-qa.conf'
PREVIOUS_FAILURES = ('module', 'firmware', 'library32', 'library64', 'initramfs-file', 'adapters')
FAILURES = (*PREVIOUS_FAILURES[:4], 'nvml32', 'intel-dri64', 'intel-gallium32', 'prime-layer', *PREVIOUS_FAILURES[4:])
OBSERVE = r'''test "$(id -u)" = 1000
cards=$(/usr/bin/python3 -IB /usr/local/lib/nekoos/graphics/diagnostics.py --driver-group)
printf 'NEKO_DRIVER_GROUP %s\n' "$cards"
'''
CHECK = '/usr/bin/python3 -IB ' + update.DRIVER_ROOT + '/driver-guard.py'
MODES = 'software,software,software,software'
BOOT_ID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'


def one(text, pattern):
    hits = re.findall('^' + pattern + '$', text, re.M)
    require(len(hits) == 1, 'Expected one guest observation for ' + pattern[:57])
    return hits[0]


def observed(text):
    rows = one(text, r'NEKO_DRIVER_GROUP ([a-z0-9:=,]+)').split(',')
    require(0 < len(rows) <= 64 and rows == sorted(rows)
            and all(re.fullmatch('[a-f0-9]{4}:[a-f0-9]{4}=(?:virtual|intel|615)', row) for row in rows),
            'Missing GPU inventory')
    return rows


def bind_profile(profile, report):
    # The package medium stays unchanged. Bind the installed guard to the
    # inventory captured *before* staging, including two cards of one model.
    inputs = {name: report['sources']['arch/airootfs' + update.DRIVER_ROOT + '/' + name]
              for name in ('diagnostics.py', 'catalog.json', 'frames.py', 'window.py')}
    inputs['probe'] = report['adapters']['probe']
    if graphics.OUTPUTS in report['sources']:
        for name in ('renderer.py', 'video.py'):
            inputs[name] = report['sources']['arch/airootfs' + update.DRIVER_ROOT + '/' + name]
        return dict(profile, schema=4 if report['schema'] in (3, 4) else 3, adapters=report['adapters']['seed'], inputs=inputs,
                    launcher=report['sources']['arch/airootfs/usr/local/bin/neko-graphics'])
    return dict(profile, schema=2, adapters=report['adapters']['seed'], inputs=inputs)


def check(guest, script):
    guest.check(script, 'NEKO_DQ_' + uuid.uuid4().hex)


def root(guest, script):
    check(guest, "printf 'neko\\n' | sudo -k -S -p '' bash -ec " + shlex.quote('set -euo pipefail\n' + script))


def put(manager, guest, data, name):
    package = '/run/neko-package-qa'
    manager.upload_script(guest, data, package)
    target = update.DRIVER_ROOT + '/' + name
    check(guest, f'sudo -n install -m0644 {package} {target}\n'
                 f'echo "{kit.audit.digest(data)}  {target}" | sha256sum --status -c -')


def expected_failures(guest, profile):
    """Faults are confined to the private candidate, before it can be marked ready."""
    files = profile['files']

    def unique(suffix):
        path, = [name for name in files if name.endswith(suffix)]
        return '/' + path

    lib = '/libGLX_nvidia.so.' + profile['version']
    faults = [('module', unique('/nvidia-drm.ko.zst'), None),
              ('firmware', unique('/gsp_ga10x.bin'), None),
              ('library32', unique('/lib32' + lib), unique('/lib' + lib)),
              ('library64', unique('/lib' + lib), unique('/lib32' + lib)),
              ('nvml32', unique('/lib32/libnvidia-ml.so.' + profile['version']), None),
              ('intel-dri64', unique('/lib/dri/libdril_dri.so'), unique('/lib32/dri/libdril_dri.so')),
              ('intel-gallium32', unique('/lib32/libgallium-26.2.3-arch1.2.so'), None),
              ('prime-layer', unique('/nvidia_layers.json'), None),
              ('initramfs-file', '/boot/initramfs-linux.img', '/var/tmp/driver-previous.img')]
    for reason, path, replacement in faults:
        # Keep the original file safe. A bind mount simulates a library of
        # the opposite ABI or an old but otherwise intact boot image.
        script = 'test -f "$target" && ! test -L "$target" || exit 2\n'
        if replacement:
            script += 'mount --bind ' + shlex.quote(replacement) + ' "$target"\n'
            script += """trap 'umount "$target"' EXIT\n"""
        else:
            script += r'''test ! -e "$target.qa" && ! test -L "$target.qa" || exit 3
mv -T "$target" "$target.qa"
trap 'mv -T "$target.qa" "$target"' EXIT
'''
        root(guest, 'target=' + shlex.quote(path) + '\n' + script +
             'status=0\noutput=$(' + CHECK + ' preflight ' + profile['plan'] + ' 2>&1) || status=$?\n'
             'printf "%s\\n" "$output"\ntest "$status" = 1\n'
             'grep -Fxq "NEKO_DRIVER_REFUSED ' + reason + '" <<< "$output"\n')
        print('NEKO_DRIVERS_BLOCKED', reason, flush=True)
    # Only the validation process in this disposable guest sees an empty
    # PCI directory. The kernel, display service and real host keep their view.
    private = 'mount -t tmpfs -o ro,nosuid,nodev,noexec tmpfs /sys/bus/pci/devices\nexec ' + CHECK
    root(guest, 'status=0\noutput=$(unshare --mount --propagation private bash -ec ' +
         shlex.quote(private + ' preflight ' + profile['plan']) + ' 2>&1) || status=$?\n'
         'printf "%s\\n" "$output"\ntest "$status" = 1\n'
         'grep -Fxq "NEKO_DRIVER_REFUSED adapters" <<< "$output"\n')
    print('NEKO_DRIVERS_BLOCKED adapters', flush=True)
    root(guest, CHECK + ' preflight ' + profile['plan'])
    text = guest.content()
    actual = re.findall(r'^NEKO_DRIVER_REFUSED (\S+)$', text, re.M)
    require(tuple(actual) == FAILURES, 'Wrong reason for an incomplete stack')
    return actual


class RehearsalFailure(RuntimeError):
    """Only for the deliberate staging rejection. Ordinary failures must be propagated."""


class DriverManager(update.Manager):
    readiness_target = 'desktop and graphics'

    def __init__(self, path, timeout, medium, data, report):
        super().__init__(path, directory=path / 'vm', timeout=timeout)
        self.medium, self.data, self.report = medium, data, report

    def select_catalog(self, stamp):
        # The standard testing catalog covers core and extra. The separate
        # reviewed kit also pins multilib and every signed archive. Neither
        # the private approval nor the QA policy leaves the test directory.
        repo = self.data['plans'][stamp]
        kit.validate(repo, stamp)
        release = dict(format=1, channel='testing', architecture='x86_64', snapshot=stamp,
                       databases={k: repo['repos'][k] for k in ('core', 'extra')})
        sequence = 1 if stamp == kit.BASE else 2
        policy, approval = signed_fixture(release, sequence, 'qa-drivers')
        for file, value in ((update.catalog.CATALOG, release), (update.catalog.APPROVAL, approval),
                            (update.catalog.POLICY, policy)):
            update.atomic_json(self.root / file, value)
        checked, accepted = self.approved_release()
        require(checked == release and accepted['sequence'] == sequence, 'Catalog mismatch')
        self.report['catalogs'][NAMES[stamp]] = dict(snapshot=stamp, sequence=sequence,
                                                    expires=accepted['expires_utc'], approval=accepted['sha256'],
                                                    plan=kit.PROFILES[stamp]['plan'])

    def boot_cpus(self, tag):
        if self.report.get('schema') == 4:
            import arch_driver_video
            if tag in arch_driver_video.TAGS:
                return self.report['platform']['playback_cpus']
        return 2

    def observe(self, guest, tag, firmware):
        command = guest.command
        require(all(command[command.index(flag) + 1] == value for flag, value in
                    (('-machine', 'q35'), ('-nic', 'none'), ('-smp', str(self.boot_cpus(tag))), ('-m', '2048M'),
                     ('-accel', self.report['platform']['accelerator']))) and 'virtio-vga' in command,
                'Unexpected test VM')
        check(guest, 'test "$(ls /sys/class/net)" = lo\n'
                     'printf "NEKO_DRIVERS_BOOT %s %s %s\\n" "$(cat /proc/sys/kernel/random/boot_id)" '
                     '"$(uname -r)" "$(if test -d /sys/firmware/efi; then echo uefi; else echo bios; fi)"')
        session, kernel, actual = one(guest.content(), r'NEKO_DRIVERS_BOOT (' + BOOT_ID + r') (\S+) (bios|uefi)')
        require(firmware == actual, 'Wrong firmware')
        entry = dict(tag=tag, boot=session, kernel=kernel, firmware=actual)
        self.report['boots'].append(entry)
        print('NEKO_DRIVERS_BOOT', tag, kernel, actual, flush=True)
        return entry

    @contextmanager
    def boot(self, disk, home, tag, uefi=False, offline=False, *args, **kwargs):
        require(offline and disk.parent == self.directory and home.parent == self.directory,
                'Only offline, private roots are allowed')
        with super().boot(disk, home, tag, uefi, offline, *args, cpus=self.boot_cpus(tag), **kwargs) as guest:
            entry = self.observe(guest, tag, 'uefi' if uefi else 'bios')
            try:
                yield guest
            finally:
                text = guest.content()
                if re.search(r'^NEKO_DRIVER_DESKTOP ', text, re.M):
                    entry['renderer'] = one(text, r'NEKO_DRIVER_RENDER (\S+)')
                    entry['checked'] = one(text, r'NEKO_DRIVER_DESKTOP (\S+) frames')
                entry['shutdown'] = 'Power down' in text

    def raise_boot_error(self, guest, error):
        # Capture the server's own error, even if LightDM exits before a
        # normal session can access its logs. Do not retry the failed boot.
        if guest.log.stem == 'arch-update-xorg' and guest.process.poll() is None:
            marker = 'NEKO_XORG_' + uuid.uuid4().hex
            guest.send("printf 'neko\\n' | sudo -k -S -p '' grep -iE "
                       "'Parse error|Problem parsing|99-neko-driver-qa|NekoInvalidDirective' "
                       '/var/log/Xorg.0.log /var/log/lightdm/x-0.log 2>/dev/null; ' + vm.marker_command(marker))
            end = time.monotonic() + 10
            while marker not in guest.content().splitlines() and time.monotonic() < end:
                time.sleep(.2)
        super().raise_boot_error(guest, error)

    def stage_guest(self, identifier, private_home, release, checkpoint, *, downloads, cache_id, change, fault, progress):
        require(not any((downloads, cache_id, change, progress)) and fault in (None, 'incomplete')
                and private_home == self.private_home(identifier), 'Unexpected driver transaction')
        stamp = release['snapshot']
        profile = self.data['profiles'][stamp]
        kit.validate(self.data['plans'][stamp], stamp)
        require(profile['plan'] == kit.PROFILES[stamp]['plan']
                and release['databases'] == {k: profile['repos'][k] for k in ('core', 'extra')}
                and self.data['sha256'] == vm.sha256_file(self.medium), 'Unapproved driver kit')
        key = fault or NAMES[stamp]
        checkpoint('startup')
        token = uuid.uuid4().hex
        # All three are implicit virtio devices, in system, private HOME and
        # read-only library disk order. No user-supplied disk is accepted.
        cmd = vm.qemu_command(self.disk(identifier), 'grub', headless=True, offline=True, no_reboot=True)
        cmd += ['-drive', f'file={str(private_home).replace(",", ",,")},format=qcow2,if=virtio',
                '-drive', f'file={str(self.medium).replace(",", ",,")},format=raw,if=virtio,readonly=on',
                '-smbios', 'type=1,product=NekoDriverQA,serial=' + token]
        script = vm.read_regular(vm.ROOT / GUARD)
        medium_profile = kit.audit.digest(kit.encode(profile))
        raw = kit.encode(bind_profile(profile, self.report))
        proof = dict(guard=kit.audit.digest(script), profile=kit.audit.digest(raw), require='frames')
        with vm.Guest(cmd, self.logs / f'arch-update-stage-{key}.log', timeout=self.timeout) as guest:
            guest.wait_for_shell()
            entry = self.observe(guest, 'stage-' + key, 'bios')
            check(guest, update.HOME_CHECK + 'grep -Fxq NekoDriverQA /sys/class/dmi/id/product_name')
            root(guest, f'grep -Fxq {token} /sys/class/dmi/id/product_serial')
            check(guest, OBSERVE)
            current = observed(guest.content())
            require(current == self.report['adapters']['seed'], 'GPU group changed before the transaction')
            self.report['adapters'][key] = current
            if fault:
                require(stamp == kit.NEXT, 'Negative controls need a prior kernel')
                root(guest, 'test ! -e /var/tmp/driver-previous.img && test ! -L /var/tmp/driver-previous.img\n'
                            'cp /boot/initramfs-linux.img /var/tmp/driver-previous.img')
            self.upload_script(guest, vm.read_regular(vm.ROOT / INSTALL), '/run/neko-package-qa')
            self.mark_generation(guest, identifier)
            check(guest, 'sudo -n /usr/bin/python3 -IB /run/neko-package-qa ' +
                  ' '.join([token, self.data['sha256'], stamp, profile['plan'], medium_profile]))
            installed, kernel, count, total = one(guest.content(), r'NEKO_DRIVERS_INSTALLED (\S+) (\S+) (\d+) (\d+)')
            require(installed == stamp and kernel == profile['kernel'] and int(count) == len(profile['packages']),
                    'Unexpected package transaction')
            print('NEKO_DRIVERS_PACKAGES', key, count, total, flush=True)
            put(self, guest, script, 'driver-guard.py')
            put(self, guest, raw, 'driver-profile.json')
            command = CHECK + ' preflight ' + profile['plan']
            if fault:
                refused = expected_failures(guest, profile)
                # Leave the private root inconsistent for the normal preflight.
                module, = [name for name in profile['files'] if name.endswith('/nvidia-drm.ko.zst')]
                root(guest, f'test ! -e /{module}.disabled && test ! -L /{module}.disabled || exit 3\n'
                            f'mv -T /{module} /{module}.disabled')
            try:
                root(guest, command)
            except RuntimeError as error:
                if fault and re.findall(r'^NEKO_DRIVER_REFUSED (\S+)$', guest.content(), re.M) == refused + ['module']:
                    self.report['refused'] = refused
                    guest.poweroff(timeout=125)
                    entry['shutdown'] = True
                    raise RehearsalFailure('Preflight refused the missing kernel module') from error
                raise
            require(not fault, 'An incomplete candidate passed preflight')
            kernel, plan, n, digest = one(guest.content(), r'NEKO_DRIVER_PREFLIGHT (\S+) (\w+) (\d+) ([0-9a-f]{64})')
            require((kernel, plan, int(n)) == (profile['kernel'], profile['plan'], len(profile['files'])),
                    'Unexpected file verification')
            proof['initrd'] = digest
            guest.poweroff(timeout=125)
            entry['shutdown'] = True
        print('NEKO_DRIVERS_PREFLIGHT', stamp, kernel, digest, flush=True)
        extra = update.graphics_check(dict(graphics=proof))
        checks = []
        for firmware in ('bios', 'uefi'):
            checkpoint(firmware)
            checks.append(self.health(identifier, private_home, f'{key}-{firmware}', uefi=firmware == 'uefi',
                                      extra=extra, home_format='qcow2'))
        require(checks[0] == checks[1] and checks[0]['KERNEL'] == kernel, 'Booted the wrong kernel or package set')
        self.report['verified'][key] = dict(facts=checks[0], graphics=proof, archive_count=int(count),
                                            installed=int(total), checked=int(n))
        return dict(checks[0], GRAPHICS=proof)
