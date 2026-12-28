"""Build the signed-off local QA inputs for offline setup and recovery tests."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
from arch_windows_kit import require

BUNDLE = Path('compat/windows/probes/bundle')
PROBES = ('bootstrap.c', 'support.c', 'start.c', 'package.wxs')
EDITOR = ('NekoPad.exe', 'NekoPad2.exe')
PRODUCTS = ('022EDA54-CE1A-49C7-B2AC-4AFA56E344E2', 'CD64B100-1221-4AAC-AB9B-9B9A6BEABB96',
            'B5E5D953-28AE-469C-8E0B-3731094D2434')
ORIGIN = 'NekoOS QA'
RUNTIME = 'wine-11.18-1'

INPUTS = ('tools/arch_windows_packages.py', 'tools/arch_packages_guest.py', 'tools/arch_windows_x11.py',
          'tools/arch_window_access_guest.py', 'compat/windows/runner/session.py')
INSTALL = r'''
target=/usr/local/share/nekoos/windows-qa
test ! -e "$target"
for file in catalog.json session.py boundary.py media/MsiHost.exe; do
    sudo -n install -D -m 0644 "/mnt/packages/$file" "$target/$(basename "$file")"
done
mkdir -m 0700 "$HOME/qa-tls"
openssl req -x509 -newkey rsa:2048 -noenc -days 1 -subj '/CN=NekoOS Fixture' \
    -addext 'subjectAltName=IP:127.0.0.1' -keyout "$HOME/qa-tls/server.key" \
    -out "$HOME/qa-tls/server.crt" 2>/dev/null
sudo -n install -m 0644 "$HOME/qa-tls/server.crt" "$target/qa.crt"
'''
SMALL_DISK = r'''
mkdir -m 0700 "$HOME/qa-small"
sudo -n mount -t tmpfs -o nodev,noexec,nosuid,size=32m,uid=1000,mode=0700 tmpfs "$HOME/qa-small"
'''
CHECK = r'''
target=/usr/local/share/nekoos/windows-qa
for file in catalog.json session.py boundary.py media/MsiHost.exe; do
    cmp "/mnt/packages/$file" "$target/$(basename "$file")"
done
test ! -e /usr/lib/NekoSupport.dll
test ! -e /usr/local/lib/NekoSupport.dll
'''


def identify(path):
    return {'size': vm.safe_regular(path).st_size, 'sha256': vm.sha256_file(path)}


def compile_files(source, dest):
    cc = os.environ.get('WINCC', 'x86_64-w64-mingw32-gcc')
    flags = [cc, '-std=c17', '-Wall', '-Wextra', '-Werror', '-O2', '-s', '-Wl,--no-insert-timestamp']
    for version in (1, 2):
        setup = dest / f'Setup{version}.exe'
        subprocess.run([*flags, '-DFIXTURE_VERSION=' + str(version), '-municode', '-mwindows',
                        '-o', str(setup), str(source / 'bootstrap.c'), '-luser32'], check=True, timeout=90)
        kit.check_pe(setup.read_bytes(), 'x64', 'Bundle.exe')
    subprocess.run([*flags, '-DFIXTURE_VERSION=1', '-DDIRECT_MSI', '-municode', '-mwindows',
                    '-o', str(dest / 'MsiHost.exe'), str(source / 'bootstrap.c'), '-luser32'],
                   check=True, timeout=90)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        library = Path(tmp) / 'libsupport.a'
        subprocess.run([*flags, '-shared', '-Wl,--out-implib,' + str(library), '-o',
                        str(dest / 'NekoSupport.dll'), str(source / 'support.c')], check=True, timeout=90)
        subprocess.run([*flags, '-municode', '-o', str(dest / 'Start.exe'), str(source / 'start.c'), str(library)],
                       check=True, timeout=90)
    kit.check_pe((dest / 'Start.exe').read_bytes(), 'x64', 'Probe.exe')


def payloads(root, folder, kit_root):
    """Use only the reference editors and a new pair of reviewed local build products."""
    source = root / BUNDLE
    source_hashes = {name: vm.sha256_file(source / name) for name in PROBES}
    files = folder / 'media'
    files.mkdir()
    compile_files(source, files)
    catalog = []
    for index, (arch, n) in enumerate((('x86', 1), ('x64', 1), ('x64', 2))):
        version = f'1.{n - 1}'
        filename = f'Pad-{arch}-{n}.msi'
        exe = kit_root / arch / 'kit' / EDITOR[n-1]
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            src = Path(tmp)
            shutil.copyfile(exe, src / 'NekoPad.exe')
            part, ref = '', ''
            if arch == 'x64':
                shutil.copyfile(files / 'Start.exe', src / 'Start.exe')
                part = ('<Component Id="Launcher" Guid="*">'
                        '<File Id="Runner" Source="Start.exe" KeyPath="yes"/></Component>')
                ref = '<ComponentRef Id="Launcher"/>'
            document = (source / 'package.wxs').read_text(encoding='utf-8')
            for key, value in (('VERSION', version), ('PRODUCT', PRODUCTS[index]),
                               ('COMPONENT', part), ('REFERENCE', ref)):
                document = document.replace('@' + key + '@', value)
            (src / 'package.wxs').write_text(document, encoding='utf-8')
            subprocess.run(['wixl', '-a', arch, '-o', str(files / filename), 'package.wxs'],
                           cwd=src, check=True, timeout=30)
        artifacts = {'NekoPad.exe': identify(exe)}
        record = dict(id='neko-pad-' + arch, version=version, arch=arch, msi=dict(name=filename, **identify(files / filename)),
                      files=artifacts, runtime=RUNTIME, publisher=ORIGIN, license='NekoOS QA', product=PRODUCTS[index])
        if arch == 'x64':
            artifacts['Start.exe'] = identify(files / 'Start.exe')
            artifacts['NekoSupport.dll'] = identify(files / 'NekoSupport.dll')
            record['setup'] = dict(name=f'Setup{n}.exe', **identify(files / f'Setup{n}.exe'))
        catalog.append(record)
    require(source_hashes == {name: vm.sha256_file(source / name) for name in PROBES}, 'Changed fixture sources')
    (folder / 'catalog.json').write_text(json.dumps({'schema': 1, 'releases': catalog}, sort_keys=True, indent=2)
                                         + '\n', encoding='ascii')
    return {'sources': source_hashes, 'catalog_sha256': vm.sha256_file(folder / 'catalog.json'),
            'editors': {name: identify(kit_root / 'x64/kit' / name) for name in EDITOR},
            'media': {f.name: identify(f) for f in files.iterdir()}}


def prepare(root, dest):
    folder = dest / 'packages'
    folder.mkdir()
    display = dest / 'window'
    display.mkdir()
    kit.packages(root, display, display=True)
    inputs = {path: vm.sha256_file(root / path) for path in INPUTS}
    info = payloads(root, folder, dest)
    for name, path in (('exercise.py', 'tools/arch_packages_guest.py'),
                       ('boundary.py', 'tools/arch_window_access_guest.py'),
                       ('session.py', 'compat/windows/runner/session.py')):
        shutil.copyfile(root / path, folder / name)
        require(vm.sha256_file(folder / name) == inputs[path], 'Test inputs changed')
    return dict(info, inputs=inputs)


def collect(guest, stage, previews):
    require(stage in ('install', 'reopen'), 'Unknown setup stage')
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu /mnt/packages/exercise.py {stage}\n' + vm.marker_command('NEKO_SETUP_COMPLETE'))
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    for shot in (('wizard', 'saved', 'update') if stage == 'install' else ('reopen', 'rollback')):
        guest.wait('NEKO_SETUP_PREVIEW ' + shot)
        guest.qmp.screenshot(previews / f'arch-setup-{shot}.png')
    guest.wait('NEKO_SETUP_COMPLETE')
    events = [vm.parse_json(line.split(' ', 1)[1], 'Setup event') for line in guest.content().splitlines()
              if line.startswith('NEKO_SETUP_EVENT ')]
    require(len(events) == 1, 'Expected one installation event')
    return events


def verify(data):
    bundle = data['runner']['installers']
    media = bundle['media']
    require(data['boots'] == ['bios', 'uefi'] and data['remote'] is False
            and data['windows_guest'] == 'not-tested'
            and data['execution'] == 'NekoOS on QEMU, local Wine, network disabled'
            and data['qa_packages'] == {name: sha for name, _, sha in
                                        [*kit.PACKAGES.values(), *kit.DISPLAY_PACKAGES.values()]},
            'Wrong guest, package set or boot sequence')
    require(len(data['events']) == 2, 'Expected installation and reopening')
    first, last = data['events']
    one, two, dll = 'Pad-x64-1.msi', 'Pad-x64-2.msi', 'NekoSupport.dll'
    require(first['requests'] == [[one, 'cut'], [one, 'corrupt'], [one, 'ok'], [dll, 'ok'], [two, 'ok']],
            'Unexpected requests or failure to reuse cached components')
    doc = kit.digest('NekoOS • Привет, мир! 025'.encode())
    sizes = first['measurements']
    def size(name):
        return media[name]['size']

    editors = bundle['editors']
    require(all(editors[name]['sha256'] == data['binaries']['x64'][name] for name in EDITOR),
            'Changed reference application')
    expected = [editors[name]['size'] + size(dll) + size('Start.exe') for name in EDITOR]
    require(all(type(number) is int for number in [*sizes.values(), first['write_exit'], last['program_bytes'],
                                                   last['cache_bytes'], last['remaining_bytes']]),
            'Invalid setup metrics')
    require(first['stage'] == 'install' and last['stage'] == 'reopen' and first['uid'] == last['uid'] == 1000
            and first['document'] == last['document'] == doc and first['current'] == '1.0'
            and first['pending'] == 'restart' and last['current'] is None and last['pending'] is None
            and first['write_exit'] in (125, -25) and sizes['download'] == size(one) + size(dll)
            and sizes['free'] >= sizes['required'] > sizes['small'] > 0
            and last['cache_bytes'] == size(one) + size(two) + size(dll)
            and last['program_bytes'] == sum(expected) and sizes['program'] == expected[0]
            and last['remaining_bytes'] == 0, 'Invalid profile, storage or restart evidence')
    require(first['checks'] == ['no-effects', 'consent', 'small-disk', 'stale-file', 'unknown', 'short-write', 'direct-msi-x86',
                               'gtk-x86', 'cut', 'corrupt', 'cancel-1223', 'cache', 'child-msi-x64', 'dll', 'save',
                               'locked', 'concurrent-game-save', 'restart-3010', 'kill-check', 'recover', 'retry']
            and last['checks'] == ['resume-uefi', 'gtk-1.1', 'damage-blocked', 'offline-reinstall', 'restart-in-place',
                                   'stale-approval', 'rollback', 'gtk-1.0', 'remove', 'preserve-files', 'x86-unaffected'],
            'Missing or reordered installation checks')
