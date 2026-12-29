#!/usr/bin/env python3
"""Exercise the actual apps and update entry points against disposable generations."""
import hashlib
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time

import arch_managed_apps as apps
import arch_update as update
from arch_disk_test import INPUTS, command
from arch_vm import open_guarded_log, read_regular, sha256_file, verify_images

INPUTS = (*INPUTS, 'tools/arch_managed_apps.py', 'tools/arch_managed_apps_test.py',
          'tools/arch_stage_app.sh')
PAGE = '<!doctype html><meta charset="UTF-8"><title>NekoOS app check</title><h1>NekoOS</h1>'
DOCUMENT = '/home/neko/Documents/Проект #01?.html'
AFTER = '/home/neko/Documents/after-librewolf.txt'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def client(manager, action, *options, error=None):
    cmd = ['bash', 'os', 'arch', 'apps', '--managed', action, *options, '--json']
    if '--confirm' in options:
        cmd += ['--timeout', str(manager.timeout)]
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
    write = f'printf %s {shlex.quote(data)} > {shlex.quote(path)}\n' if create else ''
    return write + f'test -O {shlex.quote(path)}\nprintf "%s  %s\\n" {digest} {shlex.quote(path)} | sha256sum -c -\n'


def session_check(identifier, tag, version):
    # Require the Xfce autostart to publish the active root before invoking
    # reconciliation manually. The previous boot used this same HOME.
    script = f'generation={identifier}\n' + r'''
state="$HOME/.local/state/nekoos/apps"
current="$state/current.json"
launcher="$HOME/.local/share/applications/librewolf.desktop"
profiles="$HOME/.local/share/nekoos/profiles/io.gitlab.librewolf-community/arch"
test "$(cat /usr/share/nekoos/managed-generation)" = "$generation"
attempt=0
until test -s "$current" && grep -qF "$generation" "$current"; do
    attempt=$((attempt + 1)); test "$attempt" -lt 45; sleep 1
done
cmp "$state/generations/$generation.json" "$current"
neko-apps reconcile --json | python3 -c 'import json,sys; assert json.load(open(sys.argv[1])) == json.load(sys.stdin)' "$current"
'''
    if tag == 'install':
        script += 'gio mime text/html firefox.desktop\n'
    script += r'''
LC_ALL=C gio mime text/html > "$HOME/association.txt"
head -1 "$HOME/association.txt" | grep -F firefox.desktop
'''
    if version:
        script += f'profile="$profiles/{version}"\n' + r'''
test -O "$launcher"
desktop-file-validate "$launcher"
grep -Fx 'X-NekoOS-Owner=neko-apps-v1' "$launcher"
grep -F "$profile" "$current"
'''
        if tag in ('install', 'update'):
            script += 'test ! -e "$profile"\n'
        else:
            script += f'test "$(cat "$profile/neko-version")" = "{version}"\n'
    else:
        script += 'test ! -e "$launcher"\n'
        for value in (apps.WOLF[day][0] for day in (apps.base.SNAPSHOT, apps.TESTING)):
            script += f'test "$(cat "$profiles/{value}/neko-version")" = "{value}"\n'
    return script


def check_small_window(guest, manager):
    """Make sure keyboard success does not mask controls outside the screen."""
    from arch_center_test import UI
    bounds = r'''
check_bounds() {
    local X Y WIDTH HEIGHT name value
    while IFS='=' read -r name value; do
        case "$name" in
            X|Y|WIDTH|HEIGHT)
                [[ $value =~ ^-?[0-9]+$ ]] || return 1
                printf -v "$name" %s "$value" ;;
        esac
    done < <(xdotool getwindowgeometry --shell "$(xdotool getactivewindow)")
    printf 'NEKO_SMALL_WINDOW %d %d %d %d\n' "$X" "$Y" "$WIDTH" "$HEIGHT"
    (( X >= 0 && Y >= 0 && WIDTH > 0 && HEIGHT > 0 && X + WIDTH <= 640 && Y + HEIGHT <= 480 ))
}
'''
    guest.check(UI + bounds + r'''
xdotool getdisplaygeometry > "$XDG_RUNTIME_DIR/neko-screen"
xrandr -s 640x480
sleep 2
test "$(xdotool getdisplaygeometry)" = '640 480'
gtk-launch neko-apps </dev/null >/dev/null 2>&1
focus_class Neko-apps-gtk
sleep 1
check_bounds
''', 'NEKO_SMALL_CARD_READY')
    guest.qmp.screenshot(manager.previews / 'app-center-small-card.png')
    guest.check(UI + bounds + r'''
key ctrl+3
focus_title 'Обновления — Приложения NekoOS'
sleep 1
check_bounds
''', 'NEKO_SMALL_PREVIEW_READY')
    guest.qmp.screenshot(manager.previews / 'app-center-small-updates.png')
    guest.check(UI + bounds + r'''
key ctrl+u
focus_title 'Передача плана — Приложения NekoOS'
check_bounds
key Escape
focus_title 'Обновления — Приложения NekoOS'
key alt+F4
read -r width height < "$XDG_RUNTIME_DIR/neko-screen"
xrandr -s "$width"x"$height"
sleep 2
test "$(xdotool getdisplaygeometry)" = "$width $height"
''', 'NEKO_SMALL_RESTORED')


def check_center(guest, manager, source, tag):
    """Compare the guest calculation against the independently approved host plan."""
    from arch_center_test import UI
    release, _ = manager.approved_release()
    plan = apps.transaction(source, release, {'operation': 'update', 'id': apps.BROWSER})
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()

    def observe(status, keys):
        test = f'''
import hashlib, json, sys
data = json.load(sys.stdin)
u = data["updates"]
assert data["mode"] == "managed" and u["status"] == "{status}" and u["online_check"] is False
assert hashlib.sha256(json.dumps(u["transaction"], sort_keys=True).encode()).hexdigest() == "{digest}"
assert u["blocked_by"] == {['Firefox'] if status == 'blocked' else []!r}
assert bool(u.get('ticket')) == {status == 'preview'}
'''
        guest.check(UI + keys + """
focus_title 'Обновления — Приложения NekoOS'
sleep 1
neko-apps overview --json | python3 -IB -c """ + shlex.quote(test),
                    'NEKO_UPDATE_CENTER_' + status.upper())
        guest.qmp.screenshot(manager.previews / ('app-center-' + status + '.png'))
        print('NEKO_UPDATE_CENTER', status, digest, flush=True)

    if tag == 'install':
        check_small_window(guest, manager)
    observe('preview' if tag == 'install' else 'unchanged', r'''
gtk-launch neko-apps </dev/null >/dev/null 2>&1
focus_class Neko-apps-gtk
sleep 1
key ctrl+3
''')
    if tag == 'install':
        guest.check(UI + r'''
key ctrl+u
focus_title 'Передача плана — Приложения NekoOS'
key Return
focus_title 'Обновления — Приложения NekoOS'
test ! -e "$XDG_RUNTIME_DIR/nekoos-update-sent"
''', 'NEKO_UPDATE_CENTER_CANCELLED')
        observe('blocked', r'''
neko-apps pin org.mozilla.firefox --source arch --json
key F5
''')
        guest.check(UI + r'''
key ctrl+u
if wmctrl -l | grep -F 'Передача плана'; then exit 1; fi
neko-apps unpin org.mozilla.firefox --json
key F5
sleep 1
neko-apps overview --json | python3 -IB -c 'import json,sys; assert json.load(sys.stdin)["updates"]["status"] == "preview"'
key ctrl+u
focus_title 'Передача плана — Приложения NekoOS'
''', 'NEKO_UPDATE_CENTER_UNPINNED')
        guest.qmp.screenshot(manager.previews / 'app-center-confirm.png')
        guest.check(UI + r'''
accept_plan
focus_title 'Обновления — Приложения NekoOS'
attempt=0
until test -s "$XDG_RUNTIME_DIR/nekoos-update-sent"; do
    attempt=$((attempt+1)); test "$attempt" -le 40; sleep .25
done
sleep 1
neko-apps overview --json | python3 -IB -c 'import json,sys; assert "ticket" not in json.load(sys.stdin)["updates"]'
''', 'NEKO_UPDATE_CENTER_SENT')
        guest.qmp.screenshot(manager.previews / 'app-center-sent.png')
    guest.check(UI + """
focus_title 'Обновления — Приложения NekoOS'
key alt+F4
if wmctrl -lx | grep -i neko-apps-gtk; then exit 1; fi
""", 'NEKO_UPDATE_CENTER_CLOSED')
    return plan


def boot(manager, identifier, tag, version, uefi=False, recovery=None, center=None):
    print('NEKO_MANAGED_APPS_BOOT', tag, flush=True)
    channel = None
    if center is not None:
        from arch_update_center import RequestPort
        channel = RequestPort()
    with manager.guarded_boot(tag='app-' + tag, uefi=uefi, timeout=manager.timeout, offline=True,
                              channel=channel) as guest:
        if recovery is not None:
            recovery['to_desktop_ms'] = round((time.monotonic() - recovery['start']) * 1000)
        state = manager.load(check_disks=False)
        require(state['active'] == identifier and not state['trial'] and not state['last_recovery'],
                f'Unexpected recovery in {tag}')
        checks = 'desktop_environment\ntest "$(ls /sys/class/net)" = lo\nmkdir -p "$HOME/Documents"\n'
        checks += document(DOCUMENT, PAGE, tag == 'install')
        if tag != 'install':
            checks += document(AFTER, 'NekoOS after update', tag == 'update')
        checks += 'neko-apps list --json\n' + session_check(identifier, tag, version)
        if version:
            checks += f'test "$(pacman -Q librewolf)" = "librewolf {version}"\n'
            checks += f'neko-apps plan {apps.BROWSER} --json | python3 -c \'import json,sys; assert json.load(sys.stdin)["can_open"]\'\n'
            checks += f'librewolf --version\ngtk-launch librewolf {shlex.quote(Path(DOCUMENT).as_uri())}\n'
            checks += r'''
attempt=0
until wmctrl -lx | grep -i librewolf | grep -F 'NekoOS app check'; do
    attempt=$((attempt + 1)); test "$attempt" -lt 90; sleep 1
done
wmctrl -a 'NekoOS app check'
test -O "$profile/places.sqlite"
'''
            if tag in ('install', 'update'):
                checks += f'printf %s {version} > "$profile/neko-version"\n'
        else:
            checks += f'if neko-apps open {apps.BROWSER}; then false; fi\n'
            checks += 'test ! -e /usr/bin/librewolf\ntest ! -e /usr/share/applications/librewolf.desktop\n'
        guest.check(checks, 'NEKO_MANAGED_APPS_OK')
        if recovery is not None:
            recovery['to_document_ms'] = round((time.monotonic() - recovery.pop('start')) * 1000)
        guest.qmp.screenshot(manager.previews / ('app-' + tag + '.png'))
        if version:
            # Each check starts a separate serial shell, including the close
            # after the screenshot. Resolve the real Xfce display again.
            guest.check(r'''
desktop_environment
wmctrl -c 'NekoOS app check'
attempt=0
while pgrep -u 1000 -x librewolf >/dev/null; do
    attempt=$((attempt + 1)); test "$attempt" -lt 45; sleep 1
done
''', 'NEKO_MANAGED_BROWSER_CLOSED')
        if center is not None:
            center[tag] = check_center(guest, manager, state['generations'][identifier], tag)
        facts = manager.facts(guest)
        require(state['generations'][identifier]['facts'] == facts, 'Version set changed at boot')
        guest.poweroff(timeout=150)
    if channel:
        require(channel.clean, 'The VM did not send a guest shutdown event')
        if tag == 'install':
            require(channel.matches(identifier, center[tag]), 'Guest request differs from the verified transaction')
        else:
            require(channel.payload is None, 'An unchanged generation sent a request')
    listed(manager, version)
    return facts


def scenario(manager, verified, center=False):
    manager.initialize(verified)
    first, second = (apps.WOLF[day][0] for day in (apps.base.SNAPSHOT, apps.TESTING))
    listed(manager, None)
    require(client(manager, 'search', 'librewolf')['results'][0]['id'] == apps.BROWSER, 'Search failed')
    require(client(manager, 'show', apps.BROWSER)['id'] == apps.BROWSER, 'Card failed')
    require(client(manager, 'plan', apps.BROWSER)['selected']['package_version'] == first, 'Plan failed')
    source = manager.load()
    original = source['generations'][source['active']]['facts']
    old = stage(manager, 'install', first)
    previews = {} if center else None
    installed = boot(manager, old, 'install', first, center=previews)
    if center:
        host = client(manager, 'update', apps.BROWSER)
        require(all(host[k] == v for k, v in previews['install'].items()), 'Host CLI and desktop plans differ')
    new = stage(manager, 'update', second)
    updated = boot(manager, new, 'update', second, uefi=True, center=previews)
    require(not client(manager, 'update', apps.BROWSER, '--confirm')['change'], 'Unexpected repeat update')
    if center:
        require(previews['install']['after_sha256'] == updated['PACKAGES'] and not previews['update']['change'],
                'Preview did not match the resulting inventory')
        return {'application': apps.BROWSER, 'installed': installed, 'updated': updated,
                'observed_plans': previews, 'offline_desktop': ['bios', 'uefi'],
                'firefox_pin_blocked': True, 'host_cli_matched': True,
                'document_reopened': True, 'default_browser_preserved': True,
                'guest_request_verified': True, 'cancelled_request': True,
                'scope': 'GTK confirmation and host comparison, staging and activation via host CLI'}
    recovery = {'start': time.monotonic(), 'scope': 'manual rollback, BIOS, offline'}
    command(manager, 'rollback')
    restored = boot(manager, old, 'rollback', first, recovery=recovery)
    require(restored == installed, 'Rollback did not restore the browser and OS')
    command(manager, 'rollback')
    again = boot(manager, new, 'return', second, uefi=True)
    require(again == updated, 'Return did not restore the updated browser and OS')
    removed = stage(manager, 'remove', second)
    final = boot(manager, removed, 'remove', None, uefi=True)
    family = apps.match_inventory(source['generations'][source['active']])[2]
    require(final['PACKAGES'] == family[apps.TESTING][()], 'Unexpected testing inventory after removal')
    return {'application': apps.BROWSER, 'installed_version': first, 'updated_version': second,
            'rolled_back_version': first, 'before': original, 'installed': installed,
            'updated': updated, 'after_rollback': restored, 'after_removal': final, 'recovery': recovery,
            'offline_window_verified': ['install', 'update', 'rollback', 'return'],
            'kept_documents_across_rollback_and_removal': True, 'menu_document': Path(DOCUMENT).name,
            'profiles': 'separate browser versions in shared HOME',
            'after_return': again, 'generations': ['A', 'B', 'A', 'B'], 'menu_launch_verified': True,
            'profile_sentinels_after_removal': True, 'default_browser_preserved': True,
            'bios_uefi_staging': True, 'busy_candidate_refused': True, 'explicit_packages_preserved': True}


def test_managed_apps(root, timeout, center=False, window=False, flatpak=False):
    name = 'flatpak' if flatpak else 'window' if window else 'center' if center else 'apps'
    report = root / f'build/logs/arch-managed-{name}-summary.json'
    update.atomic_json(report, {'result': 'running'})
    sources = (*INPUTS, 'tools/arch_center_test.py', 'tools/arch_apps_test.py',
               'tools/arch_update_center.py') if center else INPUTS
    if window:
        import arch_update_window_test as graphical
        sources = tuple(dict.fromkeys((*sources, *graphical.INPUTS)))
    if flatpak:
        import arch_flatpak_test as provider
        sources = (*sources, 'tools/arch_flatpak_test.py')
    inputs = {path: sha256_file(root / path) for path in sources}
    verified = verify_images(root)
    with tempfile.TemporaryDirectory(prefix='ma-', dir=root / 'build') as temporary:
        work = Path(temporary)
        for path in sources:
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, work / path)
        manager = update.Manager(work, timeout=timeout)
        try:
            if flatpak:
                result = provider.scenario(manager, verified)
            elif window:
                result = graphical.scenario(manager, verified)
            else:
                result = scenario(manager, verified, center=center)
        finally:
            for path in manager.logs.glob('arch-update-*.log'):
                with open_guarded_log(report.parent / (name + '-' + path.name)) as output:
                    output.write(read_regular(path))
            for path in manager.previews.glob('app-*.png'):
                with open_guarded_log(root / 'out/previews' / ('managed-' + path.name)) as output:
                    output.write(read_regular(path))
    require(inputs == {path: sha256_file(root / path) for path in sources}, 'Application test inputs changed')
    update.atomic_json(report, {'result': 'passed', 'inputs_sha256': inputs,
                               'base_sha256': verified[1]['system-template.img'], **result})
    print(f'NEKO_MANAGED_{name.upper()}_PASSED', flush=True)
