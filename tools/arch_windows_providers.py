"""Exercise the reviewed open-source candidates in a disposable, offline NekoOS."""
import json
from pathlib import Path
import re
import subprocess
import tempfile

import arch_vm as vm
import arch_windows_components as components
import arch_windows_kit as kit
import arch_windows_runner as runner
import check_windows_components as audit
import check_windows_providers as review
from arch_windows_kit import require

PREFIX = 'arch-windows-providers'
ROOT = components.ROOT
SOURCES = ['tools/arch_windows_providers.py', 'tools/check_windows_providers.py', 'tools/arch_windows_test.py',
           'tools/arch_windows_runner.py', 'tools/arch_vm.py', *('tools/' + f for f in kit.KIT_TOOLS)]
PHASES = (('bios', ('baseline', 'enabled')), ('uefi', ('restart', 'removed')))
EXTRA = kit.PACKAGES | kit.MONO_PACKAGES
SETUP = r'''
test ! -e /usr/local/bin/neko-component-plan
test ! -e /usr/local/share/nekoos/windows-qa
sudo -n install -D -m 0755 /mnt/neko-component-plan /usr/local/bin/neko-component-plan
for f in components.json exercise.py; do
    sudo -n install -D -m 0644 "/mnt/$f" "/usr/local/share/nekoos/windows-qa/$f"
done
'''
INSTALL = r'''
export LC_ALL=C
printf 'neko\n' | sudo -S -p '' true
archive=wine-mono-11.3.0-1-x86_64.pkg.tar.zst
test ! -e "$HOME/wrong-signature"
mkdir -m 0700 "$HOME/wrong-signature"
cp "/mnt/mono/$archive" "$HOME/wrong-signature/$archive"
cp /mnt/ntsync-autoload-1-1-any.pkg.tar.zst.sig "$HOME/wrong-signature/$archive.sig"
if sudo -n pacman --config /run/neko-win-qa.conf -U --noconfirm -- "$HOME/wrong-signature/$archive" >"$HOME/refusal" 2>&1; then
    exit 1
fi
cat "$HOME/refusal"
grep -Eq 'invalid or corrupted package \(PGP signature\)|signature from .* is invalid' "$HOME/refusal"
pacman -Q | sort | cmp "$HOME/windows-after" -
sudo -n pacman --config /run/neko-win-qa.conf -U --noconfirm -- "/mnt/mono/$archive"
'''
PRESENT = r'''
export LC_ALL=C
test "$(ls -1 /sys/class/net)" = lo
pacman -Qk wine-mono
{ cat "$HOME/windows-after"; echo 'wine-mono 11.3.0-1'; } | sort | cmp <(pacman -Q | sort) -
'''
REMOVE = r'''
printf 'neko\n' | sudo -S -p '' pacman --noconfirm -R -- wine-mono
'''


def sources(root):
    return components.sources(root) | {path: vm.sha256_file(root / path) for path in SOURCES}


def medium(root, base, work, result):
    files, result['runner'], tool = components.build_files(root, base, work, review.CLIENTS, private=False)
    result['worker'] = vm.sha256_file(tool)
    # No URL, package choice or authorization is ever read from the plan.
    # This explicit QA command uses only the pinned Arch allowlist.
    result['preview'] = review.preview(tool, files / 'components', work, root)
    print('NEKO_PREVIEW_PASSED · Wine Mono 11.3.0-1 · 46305155 bytes · QA only', flush=True)
    (files / 'mono').mkdir()
    kit.packages(root, files)
    kit.packages(root, files / 'mono', mono=True)
    verified = {}
    for entry, (name, _, _) in EXTRA.items():
        key = entry.rsplit('-', 2)[0]
        path = (files / 'mono' if entry in kit.MONO_PACKAGES else files) / name
        verified[name] = review.verify_payload(tool, key, path, root)
    result['verified'] = verified
    return kit.pack(work, files, '176M')


def expected_events(hashes, stages):
    events = []
    classic = 'managed/Classic.exe'

    def action(case, lines, *, image=classic, runtime='wine-mono', code=0):
        status = dict(schema=1, kind='program' if code is not None else 'unavailable',
                      win32=code, shell=code & 255 if code is not None else 125)
        events.append(dict(kind='provider', case=case, runtime=runtime, exe=hashes[image], status=status, output=lines))

    plain = 'wine-11.18-1'
    x64 = ['OPENED', 'WORDS 4 COMPONENT 2 BITS 64']
    action('absent', [], code=None)
    action('x86', ['OPENED', 'WORDS 4 COMPONENT 1 BITS 32'], image='x86/Shared.exe', runtime=plain)
    action('x64', x64, image='x64/Shared.exe', runtime=plain)
    action('plain', [], runtime=plain, code=0xc0000135)
    events.append(stages[0])
    action('managed', ['3'])
    action('empty', ['0'])
    action('plain-again', [], runtime=plain, code=0xc0000135)
    events.append(stages[1])
    action('reopen', ['2'])
    events.append(stages[2])
    action('unavailable', [], code=None)
    action('after', x64, image='x64/Shared.exe', runtime=plain)
    events.append(stages[3])
    return events


def verify(result, root=vm.ROOT, *, current=False):
    catalog = review.catalog(root)
    hashes = json.loads((root / audit.CATALOG).read_bytes())['fixture']['outputs']
    require(type(result['schema']) is int and result['schema'] == 1 and result['suite'] == 'neko-providers-1'
            and result['result'] == ('running' if current else 'passed') and 'failure' not in result
            and result['network'] == 'none' and result['boots'] == ['bios', 'uefi']
            and result['media'] == [True, False] and all(type(value) is bool for value in result['media'])
            and result['decisions'] == [
                'wrong-signature-refused', 'signed-mono-added', 'mono-files-present-on-reboot', 'original-packages-restored']
            and result['verified'] == {n: sha for n, _, sha in EXTRA.values()}
            and result['inputs'][str(review.RUNTIMES)] == vm.sha256_file(root / review.RUNTIMES)
            and result['catalog'] == vm.sha256_file(root / audit.CATALOG)
            and set(result['inputs']) == set(components.SOURCES + components.PLANNER + SOURCES)
            and set(result['runner']['sources']) == set(runner.SOURCES)
            and set(result['runner']['outputs']) == set(runner.OUTPUTS)
            and result['samples'] == {f: hashes[f] for f in review.CLIENTS}, 'Inconsistent inputs or package history')
    require(all(re.fullmatch('[a-f0-9]{64}', value) for value in [
        *result['inputs'].values(), *result['runner']['sources'].values(), result['worker'], result['system_sha256'],
        result['packages_sha256'], *(result['runner']['outputs'][name]['sha256'] for name in runner.OUTPUTS)]),
        'Missing evidence digest')
    if current:
        require(sources(root) == result['inputs'] and all(
            vm.sha256_file(root / 'compat/windows/runner' / name) == digest
            for name, digest in result['runner']['sources'].items()), 'Sources changed')
    observed = result['events']
    stages = [row for row in observed if row['kind'] == 'phase']
    require([e['name'] for e in stages] == [phase for _, pair in PHASES for phase in pair]
            and all(set(e) == {'kind', 'name', 'boot', 'uid', 'runtime'}
                    and type(e['uid']) is int and e['uid'] == 1000 and e['runtime'] == 'wine 11.18-1'
                    and re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', e['boot']) for e in stages)
            and stages[0]['boot'] == stages[1]['boot'] != stages[2]['boot'] == stages[3]['boot'],
            'Wrong user or missing offline reboot')
    observed_pair = [result['preview'], observed]
    expected = [dict(cases=review.expected(catalog), controls=review.CONTROLS), expected_events(hashes, stages)]
    require(json.dumps(observed_pair, sort_keys=True) == json.dumps(expected, sort_keys=True),
            'Missing provider decision, success or control')


def run(base, timeout):
    import arch_windows_test as qa
    root = vm.ROOT
    logs = vm.safe_directory(root / 'build/logs', create=True)
    images, hashes, boot = vm.verify_images(root)
    require(boot == 'grub', 'Runtime tests require the GRUB template')
    record = audit.approved(root, base)
    result = dict(schema=1, suite='neko-providers-1', result='running', network='none',
                  system_sha256=hashes['system-template.img'], packages_sha256=hashes['packages.lock'],
                  inputs=sources(root), catalog=vm.sha256_file(root / audit.CATALOG), events=[], boots=[], media=[],
                  samples={f: record['fixture']['outputs'][f] for f in review.CLIENTS}, decisions=[])

    def save():
        with vm.open_guarded_log(logs / f'{PREFIX}-summary.json') as out:
            out.write((json.dumps(result, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='win-providers-', dir=root / 'build') as name:
        work = Path(name)
        try:
            media, checksum = medium(root, base, work, result)
            disk = work / 'system.qcow2'
            vm.create_qcow(disk, images / 'system-template.img')
            samples = ''.join(f'sudo -n install -D -m 0644 /mnt/components/{path} {ROOT}/samples/{path}\n'
                              for path in review.CLIENTS)
            integrity = components.check_inputs(result) + ''.join(
                f"echo '{sha}  {ROOT}/samples/{path}' | sha256sum -c -\n" for path, sha in result['samples'].items())
            for label, phases in PHASES:
                firmware = vm.uefi_firmware(work) if label == 'uefi' else None
                cmd = vm.qemu_command(disk, boot, headless=True, offline=True, no_reboot=True, firmware=firmware)
                if label == 'bios':
                    cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
                with vm.Guest(cmd, logs / f'{PREFIX}-{label}.log', timeout=timeout) as guest:
                    guest.wait_for_shell()
                    guest.check(vm.DESKTOP_CHECK, 'NEKO_PROVIDERS_XFCE')
                    if label == 'bios':
                        guest.check(qa.MOUNT.replace('@SHA@', checksum), 'NEKO_PROVIDERS_MEDIA')
                        guest.check(qa.INSTALL + qa.RUNNER_INSTALL + qa.RUNNER_CHECK + SETUP, 'NEKO_PROVIDERS_TOOLS')
                        guest.check(samples + qa.CHECK, 'NEKO_PROVIDERS_SAMPLES')
                    else:
                        guest.check(PRESENT, 'NEKO_PROVIDERS_AGAIN')
                        result['decisions'].append('mono-files-present-on-reboot')
                    guest.check(integrity, 'NEKO_PROVIDERS_INTEGRITY')
                    for phase in phases:
                        print('NEKO_PROVIDERS_START', phase, flush=True)
                        if phase == 'enabled':
                            guest.check(INSTALL + PRESENT, 'NEKO_PROVIDERS_SIGNATURES')
                            result['decisions'].extend(['wrong-signature-refused', 'signed-mono-added'])
                        elif phase == 'removed':
                            guest.check(REMOVE + qa.CHECK, 'NEKO_PROVIDERS_RESTORED')
                            result['decisions'].append('original-packages-restored')
                        guest.check(f'python3 -IBu {ROOT}/exercise.py {phase}', 'NEKO_PROVIDER_' + phase.upper())
                    guest.check(integrity + (PRESENT if label == 'bios' else qa.CHECK), 'NEKO_PROVIDERS_END')
                    result['events'].extend(vm.parse_json(line.removeprefix('NEKO_COMPONENT_EVENT '), 'Provider event')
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
    print('NEKO_WINDOWS_PROVIDERS_PASSED')
    return 0
