"""Two-boot local component exercise for the pinned, project-owned test library."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_runner as runner
import check_windows_components as audit
from arch_windows_kit import require

ROOT = '/usr/local/share/nekoos/windows-qa'
PREFIX = 'arch-windows-components'
SELECTED = ('x86/Start.exe', 'x86/Editor.exe', 'x64/Editor.exe')
COMPONENTS = tuple(f'{a}/v{v}/NoteMath.dll' for a in ('x86', 'x64') for v in (1, 2))
SOURCES = ['tools/arch_windows_components.py', 'tools/arch_components_guest.py', 'tools/check_windows_components.py',
           'compat/windows/runner/store.rs', 'tools/Build-ComponentSamples.ps1'] + [
           str(audit.SRC / name) for name in ('Cargo.toml', 'Cargo.lock', 'src/main.rs', 'src/provider.rs',
                                             'src/image.rs', 'src/declarations.rs', 'fixtures/approved.json')]
PLANNER = [str(audit.SRC / name) for name in ('src/catalog.rs', 'src/explain.rs', 'runtime-sources.json')]
FIRST_INPUTS = 'd16356d06cd4ef3415523b9275e6797add7ab24128a77516db9a379a2ca8bdc5'


def sources(root):
    return {path: vm.sha256_file(root / path) for path in (*SOURCES, *PLANNER)}


def build_files(root, base, work, samples, *, private):
    approved = audit.approved(root, base)
    target = vm.safe_directory(root / 'build/arch/components-target', create=True)
    env = dict(os.environ, NEKO_COMPONENTS_KIT=str(base), CARGO_NET_OFFLINE='true')
    options = ['--release', '--frozen', '-j1', '--target-dir', target]
    if private:
        options += ['--features', 'qa-provider']
    for command in [['cargo', 'test', *options, '--', '--include-ignored'], ['cargo', 'build', *options]]:
        subprocess.run(command, cwd=root / audit.SRC, env=env, check=True, timeout=600)
    files = work / 'files'
    area = files / 'components'
    area.mkdir(parents=True)
    runner_info = runner.build(root, files / 'runner', work)
    tool = target / 'release/neko-component-plan'
    shutil.copyfile(tool, files / tool.name)
    require(vm.sha256_file(files / tool.name) == vm.sha256_file(tool), 'Different component worker')
    shutil.copyfile(root / audit.CATALOG, files / 'components.json')
    shutil.copyfile(root / 'tools/arch_components_guest.py', files / 'exercise.py')
    for item in samples:
        path = area / item
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(base / item, path)
        require(vm.sha256_file(path) == approved['fixture']['outputs'][item], 'Different application or component')
    return files, runner_info, tool


def build(root, base, work):
    files, runner_info, tool = build_files(root, base, work, SELECTED + COMPONENTS, private=True)
    kit.packages(root, files)
    image, checksum = kit.pack(work, files)
    return image, checksum, runner_info, vm.sha256_file(tool)


def setup(hashes):
    script = r'''
test ! -e "$HOME/.component-qa"
test ! -e "$HOME/component-clients"
target=/usr/local/share/nekoos/windows-qa
test ! -e "$target"
sudo -n install -D -m 0755 /mnt/neko-component-plan /usr/local/bin/neko-component-plan
sudo -n install -D -m 0644 /mnt/components.json "$target/components.json"
sudo -n install -D -m 0644 /mnt/exercise.py "$target/exercise.py"
mkdir -m 0700 "$HOME/.component-qa" "$HOME/component-clients"
for a in x86 x64; do
    mkdir -m 0700 "$HOME/component-clients/$a"
    cp "/mnt/components/$a/Editor.exe" "$HOME/component-clients/$a/"
done
cp /mnt/components/x86/Start.exe "$HOME/component-clients/x86/"
sudo -n mount -t tmpfs -o size=256k,nosuid,nodev,noexec,uid=1000,mode=0700 tmpfs "$HOME/.component-qa"
mkdir -m 0700 "$HOME/.component-qa/profiles" "$HOME/.component-qa/cache"
'''
    bad = hashes['x86/v1/NoteMath.dll']
    bad_media = f'''
sudo -n umount "$HOME/.component-qa"
mkdir -m 0700 "$HOME/.component-qa/profiles" "$HOME/.component-qa/cache"
sudo -n install -m 0644 /mnt/components/x64/v1/NoteMath.dll {ROOT}/{bad}.component
'''
    install, drop = '', ''
    for key in COMPONENTS:
        name = f'{ROOT}/{hashes[key]}.component'
        install += f'sudo -n install -m 0644 /mnt/components/{key} {name}\n'
        drop += f'sudo -n unlink {name}\n'
    return script, bad_media, install, drop


def check_inputs(result):
    originals = {f'{ROOT}/components.json': result['catalog'],
                 f'{ROOT}/exercise.py': result['inputs']['tools/arch_components_guest.py'],
                 '/usr/local/bin/neko-component-plan': result['worker'],
                 '/usr/local/bin/neko': result['runner']['outputs']['neko']['sha256'],
                 '/usr/local/lib/nekoos/windows/neko-win32.exe': result['runner']['outputs']['neko-win32.exe']['sha256']}
    return ''.join(f"echo '{sha}  {name}' | sha256sum -c -\n" for name, sha in originals.items())


def expected(catalog):
    hashes = catalog['fixture']['outputs']
    results = [dict(kind='denied', reason=s) for s in ('space', 'terms', 'action', 'source', 'interrupted')]

    def change(slot, action, source, ver):
        transfer = catalog['bytes'][arch] if source == 'offline-qa-media' else 0
        results.append(dict(kind='change', arch=arch, slot=slot, action=action, source=source,
                            version=ver, transfer=transfer))

    def test(case, profile, ver, *, cross=False):
        if case == 'ready':
            lines = ['READY']
        elif case == 'missing':
            lines = ['OPENED', 'MISSING']
        else:
            lines = ['OPENED', f'WORDS 4 COMPONENT {ver[1:]} BITS {32 if arch == "x86" else 64}']
        if cross:
            lines.insert(0, 'START 32')
        results.append(dict(kind='run', arch=arch, case=case, exe=hashes[f'{arch}/Editor.exe'],
                            dll=hashes[f'{arch}/{ver}/NoteMath.dll'] if ver else None,
                            launcher=hashes['x86/Start.exe'] if cross else None, profile=arch + '-' + profile,
                            win32=126 if case == 'missing' else 0, lines=lines))

    for arch in ('x86', 'x64'):
        test('ready', 'clean', None)
        test('missing', 'clean', None)
        test('manual1', 'manual', 'v1')
        change('a', 'v1', 'offline-qa-media', 'v1')
        test('initial', 'a', 'v1')
        test('manual2', 'manual', 'v2')
        change('a', 'v2', 'offline-qa-media', 'v2')
        test('update', 'a', 'v2')
        change('b', 'v2', 'cache', 'v2')
        change('a', 'rollback', 'cache', 'v1')
        test('rollback', 'a', 'v1')
        test('independent', 'b', 'v2')
        if arch == 'x64':
            test('cross', 'a', 'v1', cross=True)
        change('a', 'remove', 'none', None)
    for arch in ('x86', 'x64'):
        test('reopen', 'b', 'v2')
        change('c', 'v1', 'cache', 'v1')
        test('from-cache', 'c', 'v1')
        results.append(dict(kind='denied', reason='cache-' + arch))
        test('after-damage', 'b', 'v2')
    return results


def verify(result, root=vm.ROOT, *, current=False):
    catalog = json.loads((root / audit.CATALOG).read_bytes())
    # The first published NoteMath experiment predates the built-in
    # third-party catalogue. Only its original input set can omit the planner.
    historical = (not current and set(result['inputs']) == set(SOURCES)
                  and hashlib.sha256(json.dumps(result['inputs'], sort_keys=True).encode()).hexdigest() == FIRST_INPUTS)
    require(result['schema'] == 1 and result['suite'] == catalog['fixture']['suite']
            and result['result'] == ('running' if current else 'passed') and 'failure' not in result
            and result['catalog'] == vm.sha256_file(root / audit.CATALOG) and result['network'] == 'none'
            and result['boots'] == ['bios', 'uefi'] and result['media'] == [True, False]
            and result['qa_packages'] == {n: sha for n, _, sha in kit.PACKAGES.values()}
            and (historical or set(result['inputs']) == set(SOURCES + PLANNER)), 'Mixed test setup')
    require(all(re.fullmatch('[a-f0-9]{64}', sha) for sha in (
        *result['inputs'].values(), result['system_sha256'], result['packages_sha256'], result['worker'],
        result['runner']['outputs']['neko']['sha256'], result['runner']['outputs']['neko-win32.exe']['sha256'])),
        'Missing input hashes')
    if current:
        require(sources(root) == result['inputs'], 'Component sources changed during test')
    stages = [e for e in result['events'] if e['kind'] == 'phase']
    require([e['name'] for e in stages] == ['space', 'bad-media', 'install', 'reopen']
            and all(e['uid'] == 1000 and e['runtime'] == 'wine 11.18-1' and
                    re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', e['boot']) for e in stages)
            and len({s['boot'] for s in stages[:3]}) == 1 and stages[2]['boot'] != stages[3]['boot'],
            'Missing offline reboot or unexpected privileges')
    wanted = expected(catalog)
    last = next(i for i, row in enumerate(wanted) if row.get('case') == 'reopen')
    ordered = [wanted[0], stages[0], *wanted[1:4], stages[1], *wanted[4:last], stages[2], *wanted[last:], stages[3]]
    require(json.dumps(result['events'], sort_keys=True) == json.dumps(ordered, sort_keys=True),
            'Missing component observation, decision, clean control or rollback')


def run(base, timeout):
    import arch_windows_test as qa
    root = vm.ROOT
    logs = vm.safe_directory(root / 'build/logs', create=True)
    images, hashes, boot = vm.verify_images(root)
    require(boot == 'grub', 'Component tests require the GRUB template')
    record = audit.approved(root, base)
    init, bad, correct, drop = setup(record['fixture']['outputs'])
    result = dict(schema=1, suite=record['fixture']['suite'], result='running', network='none',
                  system_sha256=hashes['system-template.img'], packages_sha256=hashes['packages.lock'],
                  inputs=sources(root), catalog=vm.sha256_file(root / audit.CATALOG),
                  qa_packages={n: sha for n, _, sha in kit.PACKAGES.values()}, events=[], boots=[], media=[])

    def save():
        with vm.open_guarded_log(logs / f'{PREFIX}-summary.json') as out:
            out.write((json.dumps(result, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='win-components-', dir=root / 'build') as name:
        work = Path(name)
        try:
            media, checksum, result['runner'], result['worker'] = build(root, base, work)
            disk = work / 'system.qcow2'
            vm.create_qcow(disk, images / 'system-template.img')
            for label in ('bios', 'uefi'):
                firmware = vm.uefi_firmware(work) if label == 'uefi' else None
                cmd = vm.qemu_command(disk, boot, headless=True, offline=True, no_reboot=True, firmware=firmware)
                if label == 'bios':
                    cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
                with vm.Guest(cmd, logs / f'{PREFIX}-{label}.log', timeout=timeout) as guest:
                    guest.wait_for_shell()
                    guest.check(vm.DESKTOP_CHECK, 'NEKO_COMPONENT_DESKTOP')
                    if label == 'bios':
                        guest.check(qa.MOUNT.replace('@SHA@', checksum), 'NEKO_COMPONENT_MEDIA')
                        guest.check(qa.INSTALL + qa.RUNNER_INSTALL + qa.RUNNER_CHECK + init, 'NEKO_COMPONENT_TOOLS')
                    guest.check(qa.CHECK + check_inputs(result), 'NEKO_COMPONENT_OFFLINE')
                    phases = ('space', 'bad-media', 'install') if label == 'bios' else ('reopen',)
                    for phase in phases:
                        print('NEKO_COMPONENT_START', phase, flush=True)
                        prepare = {'bad-media': bad, 'install': correct}.get(phase, '')
                        guest.check(prepare + f'python3 -IBu {ROOT}/exercise.py {phase}',
                                    'NEKO_COMPONENT_DONE_' + phase.upper().replace('-', '_'))
                    if label == 'bios':
                        guest.check("printf 'neko\\n' | sudo -S -p '' true\n" + drop, 'NEKO_COMPONENT_NO_PAYLOADS')
                    guest.check(qa.CHECK + check_inputs(result), 'NEKO_COMPONENT_END')
                    result['events'].extend(vm.parse_json(line[len('NEKO_COMPONENT_EVENT '):], 'Component event')
                                            for line in guest.content().splitlines() if line.startswith('NEKO_COMPONENT_EVENT '))
                    guest.poweroff()
                result['boots'].append(label)
                result['media'].append(label == 'bios')
                save()
            require(vm.sha256_file(images / 'system-template.img') == result['system_sha256'], 'Template changed')
            verify(result, current=True)
            result['result'] = 'passed'
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
            result.update(result='failed', failure=str(error)[:350])
            raise
        finally:
            save()
    print('NEKO_WINDOWS_COMPONENTS_PASSED')
    return 0
