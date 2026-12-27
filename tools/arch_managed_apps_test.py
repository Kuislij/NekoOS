#!/usr/bin/env python3
"""Exercise the actual apps and update entry points against disposable generations."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import arch_managed_apps as apps
import arch_update as update
from arch_disk_test import INPUTS, command
from arch_vm import open_guarded_log, read_regular, sha256_file, verify_images

INPUTS = (*INPUTS, *update.APP_INPUTS, 'tools/arch_managed_apps.py', 'tools/arch_managed_apps_test.py',
          'tools/arch_stage_app.sh')
PAGE = '<!doctype html><meta charset="UTF-8"><title>NekoOS app check</title><h1>NekoOS</h1>'
DOCUMENT = '/home/neko/Documents/neko-app-check.html'
AFTER = '/home/neko/Documents/after-librewolf.txt'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def client(manager, action, *options, error=None):
    cmd = ['bash', 'os', 'arch', 'apps', '--managed', action, *options, '--json']
    result = subprocess.run(cmd, cwd=manager.root, text=True, capture_output=True, timeout=manager.timeout * 4 + 300)
    if error is not None:
        require(result.returncode == 1 and error in result.stderr, f'{cmd} did not refuse: {result.stderr}')
        return
    require(result.returncode == 0, f'{cmd}: {result.stderr}')
    return json.loads(result.stdout)


def listed(manager, version):
    rows = client(manager, 'list')['installed']
    actual = [r['version'] for r in rows if r['id'] == apps.BROWSER and r['package'] == 'librewolf']
    require(actual == ([version] if version else []), 'Wrong managed application inventory')


def stage(manager, operation, version):
    print('NEKO_MANAGED_APPS_STAGE', operation, version, flush=True)
    state = manager.load()
    plan = client(manager, operation, apps.BROWSER)
    require(not plan['prepared'] and plan['change'] and plan['version'] == version
            and not plan['blockers'] and state == manager.load(), 'Unexpected managed preview')
    require(plan['full_upgrade'] == (operation == 'update'), 'Unexpected OS update scope')
    result = client(manager, operation, apps.BROWSER, '--confirm')
    staged = manager.load()
    require(result['prepared'] and result['after_sha256'] == plan['after_sha256'] and
            staged['active'] == state['active'] and staged['pending']['phase'] == 'ready' and
            result['candidate'] == staged['pending']['id'], 'Staging changed the active system')
    if operation != 'remove':
        log = (manager.logs / 'arch-update-prepare-normal.log').read_text(errors='replace')
        require('NEKO_PACKAGE_VERIFIED package=librewolf ' in log and
                f"sha256={plan['sha256']} signature=ok" in log, 'Missing package signature evidence')
    if operation == 'install':
        client(manager, 'install', apps.BROWSER, '--confirm', error='existing_candidate')
        command(manager, 'prepare', error='candidate already exists')
        listed(manager, None)
    if state['previous']:
        command(manager, 'activate', error='recovery generation is retained')
        command(manager, 'activate', '--replace-previous')
    else:
        command(manager, 'activate')
    require(manager.load()['trial'] is not None, 'Selected application root skipped the boot guard')
    return result['candidate']


def document(path, data, create=False):
    digest = hashlib.sha256(data.encode()).hexdigest()
    write = f"printf %s '{data}' > {path}\n" if create else ''
    return write + f'test -O {path}\necho "{digest}  {path}" | sha256sum -c -\n'


def boot(manager, identifier, tag, version, uefi=False, recovery=None):
    print('NEKO_MANAGED_APPS_BOOT', tag, flush=True)
    with manager.guarded_boot(tag='app-' + tag, uefi=uefi, timeout=manager.timeout, offline=True) as guest:
        if recovery is not None:
            recovery['to_desktop_ms'] = round((time.monotonic() - recovery['start']) * 1000)
        state = manager.load(check_disks=False)
        require(state['active'] == identifier and not state['trial'] and not state['last_recovery'],
                f'Unexpected recovery in {tag}')
        checks = 'desktop_environment\ntest "$(ls /sys/class/net)" = lo\nmkdir -p "$HOME/Documents"\n'
        checks += document(DOCUMENT, PAGE, tag == 'install')
        if tag != 'install':
            checks += document(AFTER, 'NekoOS after update', tag == 'update')
        checks += 'neko-apps list --json\n'
        if version:
            checks += f'test "$(pacman -Q librewolf)" = "librewolf {version}"\n'
            checks += f'neko-apps plan {apps.BROWSER} --json | python3 -c \'import json,sys; assert json.load(sys.stdin)["can_open"]\'\n'
            # Avoid downgrading an actual browser profile when the old binary is restored.
            checks += r'''
librewolf --version
scratch=$(mktemp -d)
HOME="$scratch" XDG_CACHE_HOME="$scratch/cache" XDG_CONFIG_HOME="$scratch/config" XDG_DATA_HOME="$scratch/data" \
    gio launch /usr/share/applications/librewolf.desktop /home/neko/Documents/neko-app-check.html
attempt=0
until wmctrl -lx | grep -i librewolf | grep -F 'NekoOS app check'; do
    attempt=$((attempt + 1)); test "$attempt" -lt 90; sleep 1
done
wmctrl -a 'NekoOS app check'
'''
        else:
            checks += f'if neko-apps open {apps.BROWSER}; then false; fi\n'
            checks += 'test ! -e /usr/bin/librewolf\ntest ! -e /usr/share/applications/librewolf.desktop\n'
        guest.check(checks, 'NEKO_MANAGED_APPS_OK')
        if recovery is not None:
            recovery['to_document_ms'] = round((time.monotonic() - recovery.pop('start')) * 1000)
        guest.qmp.screenshot(manager.previews / ('app-' + tag + '.png'))
        facts = manager.facts(guest)
        require(state['generations'][identifier]['facts'] == facts, 'Version set changed at boot')
        guest.poweroff()
    listed(manager, version)
    return facts


def scenario(manager, verified):
    manager.initialize(verified)
    first, second = (apps.WOLF[day][0] for day in (apps.base.SNAPSHOT, apps.TESTING))
    listed(manager, None)
    require(client(manager, 'search', 'librewolf')['results'][0]['id'] == apps.BROWSER, 'Search failed')
    require(client(manager, 'show', apps.BROWSER)['id'] == apps.BROWSER, 'Card failed')
    require(client(manager, 'plan', apps.BROWSER)['selected']['package_version'] == first, 'Plan failed')
    source = manager.load()
    original = source['generations'][source['active']]['facts']
    old = stage(manager, 'install', first)
    installed = boot(manager, old, 'install', first)
    new = stage(manager, 'update', second)
    updated = boot(manager, new, 'update', second, uefi=True)
    require(not client(manager, 'update', apps.BROWSER, '--confirm')['change'], 'Unexpected repeat update')
    recovery = {'start': time.monotonic(), 'scope': 'manual rollback, BIOS, offline'}
    command(manager, 'rollback')
    restored = boot(manager, old, 'rollback', first, recovery=recovery)
    require(restored == installed, 'Rollback did not restore the browser and OS')
    removed = stage(manager, 'remove', first)
    final = boot(manager, removed, 'remove', None, uefi=True)
    require(final == original, 'Removal did not restore the original package inventory')
    return {'application': apps.BROWSER, 'installed_version': first, 'updated_version': second,
            'rolled_back_version': first, 'before': original, 'installed': installed,
            'updated': updated, 'after_rollback': restored, 'after_removal': final, 'recovery': recovery,
            'offline_window_verified': ['install', 'update', 'rollback'],
            'kept_documents_across_rollback_and_removal': True, 'profiles': 'separate temporary homes',
            'bios_uefi_staging': True, 'busy_candidate_refused': True, 'explicit_packages_preserved': True}


def test_managed_apps(root, timeout):
    report = root / 'build/logs/arch-managed-apps-summary.json'
    update.atomic_json(report, {'result': 'running'})
    inputs = {path: sha256_file(root / path) for path in INPUTS}
    verified = verify_images(root)
    with tempfile.TemporaryDirectory(prefix='ma-', dir=root / 'build') as name:
        work = Path(name)
        for path in INPUTS:
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, work / path)
        manager = update.Manager(work, timeout=timeout)
        try:
            result = scenario(manager, verified)
        finally:
            for path in manager.logs.glob('arch-update-*.log'):
                with open_guarded_log(report.parent / ('apps-' + path.name)) as output:
                    output.write(read_regular(path))
            for path in manager.previews.glob('app-*.png'):
                with open_guarded_log(root / 'out/previews' / ('managed-' + path.name)) as output:
                    output.write(read_regular(path))
    require(inputs == {path: sha256_file(root / path) for path in INPUTS}, 'Application test inputs changed')
    update.atomic_json(report, {'result': 'passed', 'inputs_sha256': inputs,
                               'base_sha256': verified[1]['system-template.img'], **result})
    print('NEKO_MANAGED_APPS_PASSED', flush=True)
