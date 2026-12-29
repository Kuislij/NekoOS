"""Verify independent Windows applications in Xfce on a throwaway offline disk."""
import hashlib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time

import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_runner as runner
from arch_windows_kit import require

SRC = 'compat/windows/seamless/'
DEST = '/usr/local/share/nekoos/window-qa'
REFERENCE = 'docs/validation/window-fixture-2026-12-29.json'
PREFIX = 'arch-windows-seamless'
HELPERS = {'presentation.py': SRC + 'presentation.py', 'desktop.py': SRC + 'desktop.py',
           'boundary.py': 'tools/arch_window_access_guest.py', 'exercise.py': 'tools/arch_seamless_guest.py',
           'arch_seamless_checks.py': 'tools/arch_seamless_checks.py'}
ENTRIES = tuple('neko-' + app + '.desktop' for app in ('folio', 'large', 'separate', 'tally'))
PROGRAMS = {'x64': ('Folio.exe',), 'x86': ('Guide.exe', 'Tally.exe')}
PROBES = ['compat/windows/probes/seamless/' + name for name in ('desk.h', 'folio.c', 'tally.c', 'guide.c')]
INPUTS = [REFERENCE, SRC + 'transport.rs', SRC + 'xpra_session.py', *HELPERS.values(), *PROBES,
          *(SRC + item for item in ENTRIES),
          *('compat/windows/runner/' + s for s in runner.SOURCES),
          *('tools/' + s for s in ('arch_vm.py', *kit.KIT_TOOLS,
             'arch_windows_seamless.py', 'arch_windows_runner.py', 'arch_windows_test.py', 'Build-WindowsProbes.ps1'))]
SHOTS = {'prepare': ('child', 'popup', 'dialog', 'wizard', 'applications', 'consent', 'full'), 'reopen': ('large',)}
BOUNDARY = ['private-display', 'separate-roots', 'separate-input', 'active-window-type', 'clipboard-opt-in',
            'read-only-copy', 'revoke', 'peer-independent', 'crash-cleanup', 'reopen']
ORDER = ['separate', 'windows', 'windows', 'separate', 'windows', 'separate', 'separate', 'windows']
EXTRAS = kit.DISPLAY_PACKAGES | kit.WINDOW_PACKAGES
PACKAGES = {n: sha for n, _, sha in (kit.PACKAGES | EXTRAS).values()}
SETUP = r"""
test ! -e /usr/local/share/nekoos/window-qa
test ! -e /usr/bin/xpra
test ! -e /usr/bin/Xvfb
sudo -n pacman --config /run/neko-win-qa.conf --noconfirm -U -- /mnt/display/*.pkg.tar.zst
LC_ALL=C pacman -Q | LC_ALL=C sort > "$HOME/windows-display"
test -z "$(comm -23 "$HOME/windows-after" "$HOME/windows-display")"
comm -13 "$HOME/windows-after" "$HOME/windows-display" | cmp /mnt/additions -
mv "$HOME/windows-display" "$HOME/windows-after"
target=/usr/local/share/nekoos/window-qa
for f in /mnt/files/*.py /mnt/files/qa-only; do
    sudo -n install -D -m 0644 "$f" "$target/$(basename "$f")"
done
sudo -n install -D -m 0755 /mnt/files/transport "$target/transport"
for p in x64/Folio.exe x86/Tally.exe x86/Guide.exe; do
    sudo -n install -D -m 0644 "/mnt/files/$p" "$target/$p"
done
for file in /mnt/files/*.desktop; do
    test ! -e "/usr/local/share/applications/$(basename "$file")"
    sudo -n install -D -m 0644 "$file" "/usr/local/share/applications/$(basename "$file")"
done
sudo -n update-desktop-database /usr/local/share/applications
"""


def sources(root):
    return {path: vm.sha256_file(root / path) for path in INPUTS}


def fixture(root, base, area):
    reference = vm.read_json(root / REFERENCE)
    require(reference == vm.read_json(base / 'manifest.json') and reference['suite'] == 'neko-seamless-1'
            and reference['schema'] == 1 and reference['sources'] ==
            {p.removeprefix('compat/windows/probes/'): vm.sha256_file(root / p) for p in PROBES},
            'Use the reviewed Windows window probes')
    binaries = {}
    for arch, names in PROGRAMS.items():
        (area / arch).mkdir()
        for exe in names:
            path = base / arch / 'kit' / exe
            require(0 < vm.safe_regular(path).st_size <= 1024**2, 'Invalid probe size')
            data = vm.read_regular(path)
            kit.check_pe(data, arch, exe)
            digest = kit.digest(data)
            require(digest == reference['binaries'][arch][exe], 'Original Windows executable required')
            (area / arch / exe).write_bytes(data)
            binaries[arch + '/' + exe] = digest
    return binaries


def build(root, base, work):
    dest = work / 'files'
    area = dest / 'files'
    area.mkdir(parents=True)
    identity = fixture(root, base, area)
    files = {**HELPERS, **{name: SRC + name for name in ENTRIES}}
    for name, path in files.items():
        shutil.copyfile(root / path, area / name)
        require(vm.sha256_file(area / name) == vm.sha256_file(root / path), 'Changed window controller')
    (area / 'qa-only').write_bytes(b'NekoOS disposable display test\n')
    rust = ['rustc', '--edition', '2024', '-D', 'warnings', '--remap-path-prefix', f'{root}=.',
            root / SRC / 'transport.rs']
    subprocess.run([*rust, '--test', '-o', work / 'test'], check=True, timeout=160)
    subprocess.run([work / 'test'], check=True, timeout=60)
    subprocess.run([*rust, '-C', 'opt-level=s', '-C', 'strip=symbols', '-o', area / 'transport'],
                   check=True, timeout=160)
    launcher = runner.build(root, dest / 'runner', work)
    kit.packages(root, dest)
    folder = dest / 'display'
    folder.mkdir()
    kit.packages(root, folder, display=True)
    kit.packages(root, folder, seamless=True)
    additions = sorted('%s %s-%s\n' % tuple(name.rsplit('-', 2)) for name in EXTRAS)
    (dest / 'additions').write_text(''.join(additions))
    medium, checksum = kit.pack(work, dest, '144M')
    return medium, checksum, launcher, vm.sha256_file(area / 'transport'), identity


def installed():
    commands = ['test "$(ls -1 /sys/class/net)" = lo', 'test ! -e "$HOME/.wine"']
    files = [*HELPERS, 'qa-only', 'transport', *ENTRIES,
             *(a + '/' + exe for a, names in PROGRAMS.items() for exe in names)]
    for name in files:
        dest = '/usr/local/share/applications' if name.endswith('.desktop') else DEST
        commands.append(f'cmp /mnt/files/{name} {dest}/{name}')
    return '\n'.join(commands) + '\n'


def session(phase, media, disk, work, logs, previews, timeout, data):
    import arch_windows_test as qa
    folder = work / phase
    folder.mkdir()
    sock = folder / 'q.sock'
    firmware = vm.uefi_firmware(folder) if phase == 'reopen' else None
    cmd = vm.qemu_command(disk, 'grub', headless=True, offline=True, no_reboot=True, firmware=firmware, qmp_path=sock)
    cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
    with vm.Guest(cmd, logs / f'{PREFIX}-{phase}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(sock)
        try:
            guest.check(vm.DESKTOP_CHECK, 'NEKO_WINDOW_DESKTOP')
            guest.check(qa.MOUNT.replace('@SHA@', data['media']), 'NEKO_WINDOW_MEDIA')
            package = qa.INSTALL + qa.RUNNER_INSTALL + SETUP if phase == 'prepare' else ''
            guest.check(package + qa.CHECK + qa.RUNNER_CHECK + installed(), 'NEKO_WINDOW_READY')
            script = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
                f'python3 -IBu {DEST}/exercise.py {phase}\n' + vm.marker_command('NEKO_WINDOW_COMPLETE'))
            guest.send('bash -c ' + shlex.quote(script) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
            if phase == 'prepare':
                # Exercise the keyboard device used by Xfce. Require confirmation
                # of the active XKB group before sending each run of key positions.
                for layout, keys in (('us', 'hi '), ('ru', 'ghbdtn')):
                    guest.wait('NEKO_WIN_DESK_INPUT ' + layout)
                    guest.qmp.type_ascii(keys)
                    guest.qmp.key('alt-shift')
                    time.sleep(.2)
            for label in SHOTS[phase]:
                guest.wait('NEKO_WIN_DESK_SHOT ' + label)
                guest.qmp.screenshot(previews / f'arch-window-{label}.png')
                data['shots'].append(label)
                print('NEKO_WINDOW_VERIFIED', label, flush=True)
            if phase == 'prepare':
                # Only the public lab account on the disposable QEMU guest.
                guest.wait('NEKO_WIN_DESK_LOCK')
                guest.qmp.key('ctrl-alt-l')
                guest.wait('NEKO_WIN_DESK_WAKE')
                guest.qmp.key('shift')
                guest.wait('NEKO_WIN_DESK_PROMPT')
                time.sleep(.8)
                guest.qmp.screenshot(previews / 'arch-window-locked.png')
                guest.qmp.type_ascii('neko')
                guest.qmp.key('ret')
                data['shots'].append('locked')
            guest.wait('NEKO_WINDOW_COMPLETE')
            guest.check(qa.CHECK + qa.RUNNER_CHECK + installed(), 'NEKO_WINDOW_END')
            guest.poweroff()
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
            if guest.process.poll() is None:
                guest.qmp.screenshot(previews / f'{PREFIX}-failed.png')
            raise
        finally:
            for marker, key in [('BOUNDARY', 'boundary'), ('SAMPLE', 'samples'), ('PHASE', 'phases')]:
                prefix = 'NEKO_WIN_DESK_' + marker + ' '
                data[key].extend(vm.parse_json(line[len(prefix):], 'Window test') for line in
                                 guest.content().splitlines() if line.startswith(prefix))


def verify(data, root=vm.ROOT, *, current=False):
    reference = vm.read_json(root / REFERENCE)
    require(data['schema'] == 1 and data['suite'] == 'neko-seamless-1' and data['network'] == 'none'
            and data['result'] == ('running' if current else 'passed') and 'failure' not in data and not data['remote']
            and data['qa_packages'] == PACKAGES and data['binaries'] == {
                arch + '/' + exe: reference['binaries'][arch][exe] for arch, names in PROGRAMS.items() for exe in names}
            and data['boundary'] == [BOUNDARY] and set(data['inputs']) == set(INPUTS)
            and data['shots'] == [*SHOTS['prepare'], 'locked', *SHOTS['reopen']], 'Incomplete window report')
    if current:
        require(sources(root) == data['inputs'], 'Desktop inputs changed')
    require(data['inputs'][REFERENCE] == vm.sha256_file(root / REFERENCE)
            and all(re.fullmatch('[a-f0-9]{64}', s) for s in (
                data['system_sha256'], data['packages_sha256'], data['transport'], data['media'],
                data['runner']['outputs']['neko']['sha256'], data['runner']['outputs']['neko-win32.exe']['sha256'],
                *data['inputs'].values())), 'Missing fixture identity')
    phases = data['phases']
    require([p['phase'] for p in phases] == list(SHOTS) and len({p['boot'] for p in phases}) == 2,
            'No repeat boot')
    for p, suffix in zip(phases, ('', 'x')):
        require(p['uid'] == 1000 and re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', p['boot'])
                and p['wine'] == 'wine 11.18-1' and len(p['size']) == 2
                and all(type(n) is int and 100 <= n <= 1200 for n in p['size'])
                and p['documents'] == [hashlib.sha256(text.encode()).hexdigest() for text in
                    ('hi привет!' + suffix, 'Выбрана только эта копия' + ('y' if suffix else ''))],
                'Unexpected application or document state')
    require(all(1.20 <= y / x <= 1.30 for x, y in zip(phases[0]['size'], phases[1]['size'])),
            'Unconfirmed window scale')
    require([row['mode'] for row in data['samples']] == ORDER, 'Incomplete comparison or wrong order')
    for row in data['samples']:
        require(len(row['events_us']) == 20 and len(row['warmup_us']) == len(row['memory']) == 2
                and all(type(n) is int and 0 < n < 5_000_000 for n in row['events_us'] + row['warmup_us'])
                and all(type(n) is int and n > 0 for n in
                        [*row['memory'], row['peak'], row['elapsed_us'], row['cpu_us']])
                and max(row['memory']) <= row['peak'] and 4_000_000 <= row['elapsed_us'] < 10_000_000,
                'Incomplete idle measurements')


def run(base, timeout):
    root = vm.ROOT
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    images, hashes, boot = vm.verify_images(root)
    require(boot == 'grub', 'Window tests require a GRUB disk')
    data = dict(schema=1, suite='neko-seamless-1', result='running', network='none', remote=False,
                system_sha256=hashes['system-template.img'], packages_sha256=hashes['packages.lock'],
                inputs=sources(root), qa_packages=PACKAGES, boundary=[], phases=[], samples=[], shots=[])

    def save():
        with vm.open_guarded_log(logs / f'{PREFIX}-summary.json') as out:
            out.write((json.dumps(data, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='win-x11-', dir=root / 'build') as name:
        work = Path(name)
        try:
            media, data['media'], data['runner'], data['transport'], data['binaries'] = build(root, base, work)
            disk = work / 'system.qcow2'
            vm.create_qcow(disk, images / 'system-template.img')
            for phase in SHOTS:
                print('NEKO_WINDOW_PHASE', phase, flush=True)
                session(phase, media, disk, work, logs, previews, timeout, data)
                save()
            require(vm.sha256_file(images / 'system-template.img') == data['system_sha256']
                    and vm.sha256_file(images / 'packages.lock') == data['packages_sha256'], 'Template changed')
            verify(data, current=True)
            data['result'] = 'passed'
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
            data.update(result='failed', failure=str(error)[:350])
            raise
        finally:
            save()
    print('NEKO_WINDOWS_SEAMLESS_PASSED')
    return 0
