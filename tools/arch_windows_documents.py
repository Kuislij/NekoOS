"""Document save and conflict checks in three offline Xfce sessions on one disposable disk."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_profiles as profiles
import arch_windows_runner as runner
import windows_documents as ref
from arch_windows_kit import require

SRC = 'compat/windows/documents/'
DEST = '/usr/local/share/nekoos/document-qa'
REFERENCE = 'docs/validation/editors-windows-2026-12-29.json'
PREFIX = 'arch-windows-documents'
HELPERS = {'desktop.py': SRC + 'desktop.py', 'prompt.c': SRC + 'prompt.c',
           'neko-documents.desktop': SRC + 'neko-documents.desktop',
           'boundary.py': 'tools/arch_window_access_guest.py', 'exercise.py': 'tools/arch_document_guest.py',
           'arch_document_checks.py': 'tools/arch_document_checks.py', 'windows_documents.py': 'tools/windows_documents.py'}
INPUTS = [*HELPERS.values(), 'tools/arch_windows_documents.py', 'tools/arch_windows_profiles.py',
          'tools/arch_windows_kit.py', 'tools/arch_windows_test.py', 'tools/arch_windows_runner.py', 'tools/arch_vm.py',
          REFERENCE, *(SRC + s for s in ('Cargo.toml', 'Cargo.lock', 'src/main.rs', 'src/anchor.rs', 'src/tests.rs')),
          *('compat/windows/probes/' + s for s in sorted(ref.SOURCES))]
SHOTS = {'prepare': ('access', 'direct'), 'switch': ('replace', 'conflict', 'copy'), 'return': ('return',)}
CHECKS = ['cancel', 'read', 'project', 'direct', 'replace', 'locked', 'locked-posix', 'conflict', 'link',
          'revoked', 'crash', 'limited', 'enospc']
PACKAGES = {n: sha for n, _, sha in (kit.PACKAGES | kit.OLDER_PACKAGES | kit.DISPLAY_PACKAGES).values()}
SETUP = r'''
test ! -e /usr/local/share/nekoos/document-qa
test ! -e /usr/local/share/applications/neko-documents.desktop
sudo -n pacman --config /run/neko-win-qa.conf --noconfirm -U -- /mnt/display/*.pkg.tar.zst
target=/usr/local/share/nekoos/document-qa
for f in /mnt/files/*.py /mnt/files/enabled; do
    sudo -n install -D -m 0644 "$f" "$target/$(basename "$f")"
done
for arch in x86 x64; do
    for exe in Direct.exe Swap.exe; do
        sudo -n install -D -m 0644 "/mnt/files/$arch/$exe" "$target/$arch/$exe"
    done
done
sudo -n install -D -m 0755 /mnt/files/broker "$target/broker"
cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now -o "$HOME/.qa-document-prompt" \
    /mnt/files/prompt.c $(pkg-config --cflags --libs gtk+-3.0)
sudo -n install -D -m 0755 "$HOME/.qa-document-prompt" "$target/prompt"
sudo -n install -D -m 0644 /mnt/files/neko-documents.desktop /usr/local/share/applications/neko-documents.desktop
sudo -n update-desktop-database /usr/local/share/applications
mkdir -m 0700 "$HOME/.qa-tiny"
sudo -n mount -t tmpfs -o size=256k,nosuid,nodev,noexec,uid=1000,mode=0700 tmpfs "$HOME/.qa-tiny"
'''


def sources(root):
    return {name: vm.sha256_file(root / name) for name in INPUTS}


def build(root, base, work):
    manifest = ref.fixture(root, base)
    reference = json.loads(ref.read(root / REFERENCE))
    ref.verify(reference)
    require(manifest == reference['fixture'] and json.loads(ref.read(base / 'reference.json')) == reference,
            'Use the same editors that ran on Windows')
    target = vm.safe_directory(root / 'build/arch/documents-target', create=True)
    for op in ('test', 'build'):
        subprocess.run(['cargo', op, '--release', '--frozen', '-j1', '--target-dir', target], cwd=root / SRC,
                       env=dict(os.environ, CARGO_NET_OFFLINE='true'), check=True, timeout=360)
    dest = work / 'files'
    area = dest / 'files'
    area.mkdir(parents=True)
    for name, path in HELPERS.items():
        shutil.copyfile(root / path, area / name)
        require(vm.sha256_file(area / name) == vm.sha256_file(root / path), 'Changed desktop component')
    for arch, binaries in ref.APPROVED.items():
        (area / arch).mkdir()
        for exe in binaries:
            data = ref.editor(base, arch, exe)
            kit.check_pe(data, arch, exe)
            (area / arch / exe).write_bytes(data)
    (area / 'enabled').write_bytes(b'NekoOS document QA 1\n')
    broker = target / 'release/neko-document-qa'
    shutil.copyfile(broker, area / 'broker')
    require(vm.sha256_file(area / 'broker') == vm.sha256_file(broker), 'Broker changed')
    launcher = runner.build(root, dest / 'runner', work)
    kit.packages(root, dest)
    for sub in ('older', 'display'):
        (dest / sub).mkdir()
        kit.packages(root, dest / sub, older=sub == 'older', display=sub == 'display')
    medium, checksum = kit.pack(work, dest, '224M')
    return medium, checksum, launcher, vm.sha256_file(broker)


def installed():
    script = 'test "$(ls -1 /sys/class/net)" = lo\n'
    for name in (*HELPERS, 'enabled', 'broker', *(f'{a}/{n}' for a, files in ref.APPROVED.items() for n in files)):
        if name != 'prompt.c':
            path = '/usr/local/share/applications' if name.endswith('.desktop') else DEST
            script += f'cmp /mnt/files/{name} {path}/{name}\n'
    return script


def rows(guest, name):
    marker = 'NEKO_DOCUMENT_' + name + ' '
    return [vm.parse_json(line[len(marker):], 'Document test') for line in guest.content().splitlines()
            if line.startswith(marker)]


def session(phase, media, checksum, disk, work, logs, previews, timeout, data):
    import arch_windows_test as qa
    folder = work / phase
    folder.mkdir()
    sock = folder / 'q.sock'
    firmware = vm.uefi_firmware(folder) if phase != 'prepare' else None
    cmd = vm.qemu_command(disk, 'grub', headless=True, offline=True, no_reboot=True, firmware=firmware, qmp_path=sock)
    cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
    with vm.Guest(cmd, logs / f'{PREFIX}-{phase}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(sock)
        try:
            guest.check(vm.DESKTOP_CHECK, 'NEKO_DOC_DESKTOP')
            guest.check(qa.MOUNT.replace('@SHA@', checksum), 'NEKO_DOC_MEDIA')
            package = profiles.package_command(phase)
            if phase == 'prepare':
                package += qa.RUNNER_INSTALL + SETUP
            guest.check(package + qa.RUNNER_CHECK + installed(), 'NEKO_DOC_READY')
            script = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
                f'python3 -IBu {DEST}/exercise.py {phase}\n' + vm.marker_command('NEKO_DOC_COMPLETE'))
            guest.send('bash -c ' + shlex.quote(script) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
            for label in SHOTS[phase]:
                guest.wait('NEKO_DOCUMENT_SHOT ' + label)
                guest.qmp.screenshot(previews / f'arch-documents-{label}.png')
                data['shots'].append(label)
                print('NEKO_DOCUMENT_STEP', label, flush=True)
            guest.wait('NEKO_DOC_COMPLETE')
            guest.check(qa.RUNNER_CHECK + installed(), 'NEKO_DOC_END')
            guest.poweroff()
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
            if guest.process.poll() is None:
                guest.qmp.screenshot(previews / f'{PREFIX}-failed.png')
            raise
        finally:
            data['phases'].extend(rows(guest, 'PHASE'))
            data['events'].extend(rows(guest, 'EVENT'))
            data['checks'].extend(rows(guest, 'CHECKS'))


def verify(data, root=vm.ROOT, *, current=False):
    require(data['schema'] == 1 and data['suite'] == 'neko-documents-1' and data['network'] == 'none'
            and data['result'] == ('running' if current else 'passed') and 'failure' not in data
            and data['qa_packages'] == PACKAGES and data['editors'] == ref.APPROVED and data['checks'] == [CHECKS]
            and data['shots'] == [s for phase in profiles.STAGES for s in SHOTS[phase]]
            and set(data['inputs']) == set(INPUTS), 'Incomplete document test')
    if current:
        require(sources(root) == data['inputs'], 'Document test sources changed')
    reference = json.loads(ref.read(root / REFERENCE))
    ref.verify(reference)
    require(data['inputs'][REFERENCE] == vm.sha256_file(root / REFERENCE)
            and all(re.fullmatch('[a-f0-9]{64}', s) for s in (
                data['system_sha256'], data['packages_sha256'], data['broker'], data['media'],
                data['runner']['outputs']['neko']['sha256'], data['runner']['outputs']['neko-win32.exe']['sha256'],
                *data['inputs'].values())), 'Missing fixture identity')
    phases = data['phases']
    require([p['phase'] for p in phases] == list(profiles.STAGES)
            and len({p['boot'] for p in phases}) == 3 and all(p['uid'] == 1000 and
                re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', p['boot'])
                and p['runtime'] == 'wine ' + profiles.RELEASES[p['phase']] for p in phases), 'Wrong runtime path')
    initial = ref.sha('начало'.encode())
    revised = ref.sha(ref.CONTENT)
    cases = [('direct', 'thunar', 'edit', 'x86', 'Direct.exe', 0, 'saved', initial, revised),
             ('read', 'handler', 'read', 'x86', 'Direct.exe', 0, 'read-only', revised, revised),
             ('project', 'handler', 'project', 'x64', 'Swap.exe', 0, 'read-only', revised, revised),
             ('conflict', 'handler', 'edit', 'x64', 'Swap.exe', 1, 'copied', initial, revised),
             ('copy', 'handler', 'copy', 'x64', 'Direct.exe', 0, 'copied', revised, revised),
             ('return', 'menu', 'edit', 'x86', 'Swap.exe', 2, 'saved', revised, ref.sha(b'changedx'))]
    require(len(data['events']) == len(cases), 'Unexpected document case count')
    for event, spec in zip(data['events'], cases, strict=True):
        name, route, mode, arch, exe, file, result, before, document = spec
        want = dict(case=name, route=route, mode=mode, arch=arch, exe=exe, name=ref.NAMES[file],
                    result=result, before=before, document=document)
        if result == 'read-only':
            code = event['status']['error']
            require(type(code) is int and 0 < code <= 2**32 - 1, 'Missing Win32 failure code')
            seen = int(mode == 'project')
            want.update(exit=17, status=dict(exit=17, parent_neighbor=seen, child_neighbor=seen, opened=0,
                                             written=0, flushed=0, closed=0, replaced=0, reopened=0, error=code))
        else:
            win = next(row for row in reference['cases'] if (row['arch'], row['exe'], row['name']) ==
                       (arch, exe, ref.NAMES[file]))
            want.update(exit=0, first={'conflict': 'conflict', 'copy': 'copy'}.get(name, 'saved'), status=win['status'])
            require(name == 'return' or document == win['document'], 'Different document than on Windows')
        require(json.dumps(event, sort_keys=True) == json.dumps(want, sort_keys=True), 'Different document event ' + name)


def run(base, timeout):
    root = vm.ROOT
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    images, hashes, boot = vm.verify_images(root)
    require(boot == 'grub', 'Document tests require a GRUB disk')
    data = dict(schema=1, suite='neko-documents-1', result='running', network='none',
                system_sha256=hashes['system-template.img'], packages_sha256=hashes['packages.lock'],
                inputs=sources(root), qa_packages=PACKAGES, editors=ref.APPROVED, checks=[], phases=[], events=[], shots=[])

    def save():
        with vm.open_guarded_log(logs / f'{PREFIX}-summary.json') as out:
            out.write((json.dumps(data, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='win-documents-', dir=root / 'build') as name:
        work = Path(name)
        try:
            media, data['media'], data['runner'], data['broker'] = build(root, base, work)
            disk = work / 'system.qcow2'
            vm.create_qcow(disk, images / 'system-template.img')
            for phase in profiles.STAGES:
                print('NEKO_DOCUMENT_PHASE', phase, flush=True)
                session(phase, media, data['media'], disk, work, logs, previews, timeout, data)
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
    print('NEKO_WINDOWS_DOCUMENTS_PASSED')
    return 0
