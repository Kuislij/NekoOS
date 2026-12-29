"""Exercise the optional provider on disposable managed roots with a shared test HOME."""
from contextlib import contextmanager
import shlex

import arch_managed_apps_test as qa
import arch_update as update
from arch_center_test import UI
from arch_update_window_test import Driver
from flatpak_store import BUILDS, LANGUAGES, MOUSEPAD, PREVIOUS_RU, RUNTIME, RUSSIAN, VIEWER
from neko_flatpak import RESTRICT

# A real earlier, signed Mousepad release, confined to this fixture. There
# is no downgrade path and no test-only option in the production interface.
NEW, OLD = (next(digest for digest, v in BUILDS[MOUSEPAD].items() if v == version)
            for version in ('0.7.1', '0.7.0'))
VIEWER_NEW, VIEWER_BEFORE = tuple(BUILDS[VIEWER])[:2]
LOCALE_BEFORE = PREVIOUS_RU[LANGUAGES[VIEWER]]
LOCALE_NEW = RUSSIAN[LANGUAGES[VIEWER]][0]

COMMON = r'''
editor=org.xfce.mousepad
viewer=org.xfce.ristretto
file="$HOME/Source Test.txt"
photo="$HOME/Sample Image.png"
entries="$HOME/.local/share/applications"
log="$XDG_RUNTIME_DIR/source-log"
sources() {
    local app=$1
    focus_class Neko-apps-gtk
    key ctrl+f
    xdotool type --delay 70 "$app"
    focus_title "$app — Приложения NekoOS"
    key ctrl+s
    focus_title "$app — Источники NekoOS"
    sleep .5
}
begin() {
    neko-apps </dev/null > "$log" 2>&1 &
    sources "$1"
}
finish() {
    key Escape
    focus_title "$1 — Приложения NekoOS"
    key alt+F4
    if grep -F 'Traceback (' "$log"; then cat "$log"; return 1; fi
}
review() {
    key "$1"
    focus_title "$2 — $3"
    sleep .4
}
await_sources() {
    # The boot already has a deadline (--timeout). A large runtime transfer
    # can exceed ten minutes. Keep checking the actual window while it runs.
    local expected="$1 — Источники NekoOS" id desktop host title found
    local absent=0 started=$SECONDS reported=-1
    while true; do
        found=0
        while read -r id desktop host title; do
            if [[ "$title" == "$expected" ]]; then
                focus_title "$expected"
                printf 'NEKO_SOURCE_READY %s %d\n' "$1" "$((SECONDS - started))"
                return 0
            fi
            if [[ "$title" == *" — $expected" ]]; then found=1; fi
        done < <(wmctrl -l)
        if ((found)); then
            absent=0
        else
            absent=$((absent + 1))
            if ((absent >= 8)); then wmctrl -lx; return 1; fi
        fi
        if (( (SECONDS - started) / 60 > reported )); then
            reported=$(((SECONDS - started) / 60))
            printf 'NEKO_SOURCE_WAIT %s %d\n' "$1" "$((SECONDS - started))"
            # A user watching a long transfer in the disposable Xfce guest.
            # Keep the display active without changing DPMS or the lock policy.
            if ((found && reported > 0)); then
                xdotool mousemove 350 "$((350 + reported % 2))"
            fi
        fi
        sleep 2
    done
}
accept() {
    key Tab space
    sleep 1
    await_sources "$1"
}
selected() {
    neko-apps plan "$editor" --json | python3 -c 'import json,sys
r=json.load(sys.stdin)
assert r["can_open"] and r["selected"]["provider"]==sys.argv[1], r' "$1"
}
choose_file() {
    key ctrl+l
    focus_title 'Выберите документ'
    key ctrl+l
    xdotool type --delay 65 "$file"
    key Return
    focus_class Mousepad
    sleep 1
}
write_line() {
    local attempt=0
    LC_ALL=C xset q | grep -E 'Monitor is|DPMS is|DPMS Extension' || true
    xdotool getactivewindow getwindowname | grep -F 'Source Test.txt'
    if test "$1" == flatpak; then
        wmctrl -lx | grep -E '/run/user/1000/doc/.+/Source Test.txt'
    else
        wmctrl -lx | grep -F '~/Source Test.txt - Mousepad'
    fi
    key ctrl+End
    xdotool type --delay 50 "$2"
    key Return
    key ctrl+s
    until grep -Fxq "$2" "$file"; do
        attempt=$((attempt + 1))
        if ((attempt >= 40)); then
            wmctrl -lx
            cat "$file"
            return 1
        fi
        sleep .25
    done
    grep -Fx "$2" "$file"
}
profiles() {
    grep -Fx 'Arch profile' "$HOME/.config/Mousepad/neko-profile"
    grep -Fx 'Flatpak profile' "$HOME/.var/app/$editor/config/neko-profile"
}
saved() {
    profiles
    printf '%s\n' 'NekoOS' 'First line saved in Arch.' 'Second line saved in Flatpak 0.7.0.' \
        'Third line saved after the update.' 'Fourth line saved back in Arch.' | cmp - "$file"
}
'''


class Desktop:
    def __init__(self, guest, manager):
        self.guest, self.manager = guest, manager

    def step(self, marker, script, screenshot=None):
        print('NEKO_FLATPAK_START', marker, flush=True)
        try:
            self.guest.check(UI + COMMON + '\n' + script, 'NEKO_FLATPAK_' + marker)
        except RuntimeError:
            self.guest.qmp.screenshot(self.manager.previews / 'app-flatpak-failure.png')
            raise
        if screenshot:
            self.guest.qmp.screenshot(self.manager.previews / ('app-flatpak-' + screenshot + '.png'))
        print('NEKO_FLATPAK_PASSED_STEP', marker, flush=True)


@contextmanager
def boot(manager, generation, label, *, online=False, uefi=False):
    with manager.guarded_boot(tag='flatpak-' + label, uefi=uefi, timeout=manager.timeout,
                              offline=not online) as guest:
        status = manager.load(check_disks=False)
        qa.require(status['active'] == generation and not status['trial'], 'Unexpected boot selection')
        guest.check(update.HOME_CHECK + update.BOOT_CHECK, 'NEKO_FLATPAK_DESKTOP_' + label.upper())
        yield Desktop(guest, manager)
        guest.poweroff(timeout=150)


def offline_first(ui):
    ui.step('NO_NETWORK', r'''
test ! -e "$HOME/.local/share/nekoos/flatpak/repo/config"
neko-apps search флатпак --json | python3 -c 'import json,sys
assert {r["id"] for r in json.load(sys.stdin)["results"]} == {"org.xfce.ristretto","org.xfce.mousepad"}'
begin Mousepad
key ctrl+i
sleep 1
focus_title 'Mousepad — Источники NekoOS'
test ! -e "$HOME/.local/share/nekoos/flatpak/repo/config"
test ! -e "$entries/org.nekoos.Flatpak.Mousepad.desktop"
selected arch
''', 'offline')
    ui.step('OFFLINE_CLOSED', 'finish Mousepad')


def install_editor(ui):
    ui.step('FIRST_PLAN', r'''
neko-apps flatpak install "$editor" --json > "$XDG_RUNTIME_DIR/first.json"
python3 - "$XDG_RUNTIME_DIR/first.json" <<'PY'
import json,sys
p=json.load(open(sys.argv[1]))
assert not p['applied'] and not p['before'] and p['download_bytes']>0
assert {s['ref'] for s in p['operations']}=={
 'app/org.xfce.mousepad/x86_64/stable', 'runtime/org.freedesktop.Platform/x86_64/26.08',
 'runtime/org.xfce.mousepad.Locale/x86_64/stable','runtime/org.freedesktop.Platform.Locale/x86_64/26.08'}
assert all(s['subpaths']==['/ru'] for s in p['operations'] if '.Locale/' in s['ref'])
print('NEKO_EDITOR_PLAN',p['ticket'],p['download_bytes'],p['installed_bytes'])
PY
begin Mousepad
review ctrl+i Установка Mousepad
''', 'install-review')
    ui.step('CANCELLED', r'''
key Escape
focus_title 'Mousepad — Источники NekoOS'
test ! -e "$entries/org.nekoos.Flatpak.Mousepad.desktop"
neko-apps flatpak status "$editor" --json | python3 -c 'import sys,json;assert not json.load(sys.stdin)["installed"]'
review ctrl+i Установка Mousepad
key Tab space
sleep 3
''', 'progress')
    ui.step('EDITOR_INSTALLED', r'''
await_sources Mousepad
neko-apps flatpak status "$editor" --json > "$XDG_RUNTIME_DIR/after.json"
python3 - "$XDG_RUNTIME_DIR/first.json" "$XDG_RUNTIME_DIR/after.json" <<'PY'
import json,sys
plan,status=[json.load(open(name)) for name in sys.argv[1:]]
assert status['selected']=='arch' and status['installed']=={r['ref']:r['commit'] for r in plan['operations']}
PY
selected arch
test -f "$entries/org.nekoos.Flatpak.Mousepad.desktop"
finish Mousepad
export FLATPAK_USER_DIR="$HOME/.local/share/nekoos/flatpak"
flatpak update --user --app --noninteractive --assumeyes --no-related --commit=@OLD@ "$editor"
test "$(flatpak info --user --show-commit "$editor")" = @OLD@
'''.replace('@OLD@', OLD))


def editor_update(ui):
    ui.step('ARCH', r'''
selected arch
mkdir -p "$HOME/.var/app/$editor/config" "$HOME/.config/Mousepad"
printf 'Flatpak profile\n' > "$HOME/.var/app/$editor/config/neko-profile"
printf 'Arch profile\n' > "$HOME/.config/Mousepad/neko-profile"
printf 'NekoOS\n' > "$file"
neko-apps open "$editor" -- "$file"
focus_class Mousepad
write_line arch 'First line saved in Arch.'
''', 'arch')
    ui.step('CHANGE_PROVIDER', r'''
key ctrl+q
sleep 1
begin Mousepad
review ctrl+s 'Переход на Flatpak' Mousepad
''', 'choose')
    ui.step('FLATPAK', r'''
accept Mousepad
selected flatpak
choose_file
write_line flatpak 'Second line saved in Flatpak 0.7.0.'
''', 'editor')
    ui.step('UPDATE_PLAN', r'''
key ctrl+q
sleep 2
test -z "$(flatpak document-list | tail -n +2)"
focus_title 'Mousepad — Источники NekoOS'
neko-apps flatpak update "$editor" --json | python3 -c 'import json,sys;p=json.load(sys.stdin)
assert p["operations"] and p["before"]["app/org.xfce.mousepad/x86_64/stable"]=="@OLD@"
assert any(r["commit"]=="@NEW@" for r in p["operations"]),p'
review ctrl+u Обновление Mousepad
'''.replace('@OLD@', OLD).replace('@NEW@', NEW), 'update-plan')
    ui.step('UPDATED', r'''
accept Mousepad
neko-apps flatpak status "$editor" --json | python3 -c 'import json,sys;p=json.load(sys.stdin)
assert p["flatpak"]=="0.7.1" and p["selected"]=="flatpak",p'
profiles
''', 'updated')
    ui.step('EDITOR_DONE', 'finish Mousepad')


def reopen_editor(ui):
    ui.step('RELOGIN', r'''
selected flatpak
test -f "$entries/org.nekoos.Flatpak.Mousepad.desktop"
gtk-launch org.nekoos.Flatpak.Mousepad 'file:///home/neko/Source%20Test.txt'
focus_class org.xfce.mousepad
write_line flatpak 'Third line saved after the update.'
''', 'menu')
    ui.step('REVERT', r'''
key ctrl+q
sleep 2
test -z "$(flatpak document-list | tail -n +2)"
begin Mousepad
review ctrl+s 'Переход на Arch' Mousepad
''', 'revert')
    ui.step('ORIGINAL', r'''
accept Mousepad
selected arch
choose_file
write_line arch 'Fourth line saved back in Arch.'
saved
''', 'document')
    ui.step('SAVED', r'''
key ctrl+q
sleep .8
focus_title 'Mousepad — Источники NekoOS'
finish Mousepad
saved
''')


def verify_portal(ui):
    ui.step('PORTAL', r'''
export FLATPAK_USER_DIR="$HOME/.local/share/nekoos/flatpak"
opts=(--user @FLAGS@)
printf 'private\n' > "$HOME/Соседний.txt"
target=$(flatpak document-export --unique --transient --allow-read --allow-write \
          --forbid-grant-permission --forbid-delete --app="$editor" -- "$file")
flatpak run "${opts[@]}" --command=cat "$editor" "$target" | cmp - "$file"
if flatpak run "${opts[@]}" --command=cat "$editor" "$HOME/Соседний.txt"; then exit 1; fi
flatpak run "${opts[@]}" --command=cat "$editor" /proc/net/dev > "$XDG_RUNTIME_DIR/links"
test "$(grep -c : "$XDG_RUNTIME_DIR/links")" = 1
grep 'lo:' "$XDG_RUNTIME_DIR/links"
flatpak document-unexport --doc-id -- "$(basename "$(dirname "$target")")"
if flatpak run "${opts[@]}" --command=cat "$editor" "$target"; then exit 1; fi
test -z "$(flatpak document-list | tail -n +2)"
saved
'''.replace('@FLAGS@', shlex.join(RESTRICT)))


def viewer_shared(ui):
    ui.step('VIEWER_PLAN', r'''
neko-apps flatpak install "$viewer" --json | python3 -c 'import json,sys;p=json.load(sys.stdin)
assert p["download_bytes"] > 0 and {o["ref"] for o in p["operations"]} == {
 "app/org.xfce.ristretto/x86_64/stable", "runtime/org.xfce.ristretto.Locale/x86_64/stable"},p
assert p["runtime"] in p["before"] and not p["applied"]'
begin Ristretto
review ctrl+i Установка Ristretto
''', 'viewer-plan')
    ui.step('SHARED', r'''
accept Ristretto
neko-apps flatpak status "$viewer" --json | python3 -c 'import json,sys;p=json.load(sys.stdin)
assert p["selected"]=="flatpak" and p["flatpak"]=="0.14.1" and len(p["installed"])==6 and not p["cleanup"],p'
finish Ristretto
''')
    # Simulate the home directory of a user who reviewed the preceding
    # build. Both releases use the very same upstream version number.
    ui.step('SAME_VERSION_PLAN', r'''
export FLATPAK_USER_DIR="$HOME/.local/share/nekoos/flatpak"
flatpak update --user --app --noninteractive --assumeyes --no-related --commit=@PREV@ "$viewer"
flatpak update --user --runtime --subpath=/ru --noninteractive --assumeyes --no-related --commit=@LANG@ "$viewer.Locale"
neko-apps flatpak update "$viewer" --json | python3 -c 'import json,sys
p=json.load(sys.stdin)
app="app/org.xfce.ristretto/x86_64/stable"
lang="runtime/org.xfce.ristretto.Locale/x86_64/stable"
assert p["before"][app]=="@PREV@" and p["before"][lang]=="@LANG@" and not p["applied"]
assert {o["ref"]:o["commit"] for o in p["operations"]}=={app:"@NEW@",lang:"@NEXT@"},p
assert all(o["action"]=="update" and o.get("subpaths",[])==(["/ru"] if o["ref"]==lang else []) for o in p["operations"])'
begin Ristretto
review ctrl+u Обновление Ristretto
'''.replace('@PREV@', VIEWER_BEFORE).replace('@LANG@', LOCALE_BEFORE)
   .replace('@NEW@', VIEWER_NEW).replace('@NEXT@', LOCALE_NEW), 'same-version')
    ui.step('SAME_VERSION_UPDATE', r'''
accept Ristretto
grep -F 'neko-flatpak ' "$log" || true
neko-apps flatpak status "$viewer" --json | python3 -c 'import json,sys;p=json.load(sys.stdin)
assert p["selected"]=="flatpak" and p["flatpak"]=="0.14.1" and len(p["installed"])==6,p
assert p["installed"]["app/org.xfce.ristretto/x86_64/stable"]=="@NEW@",p["installed"]
assert p["installed"]["runtime/org.xfce.ristretto.Locale/x86_64/stable"]=="@NEXT@",p["installed"]'
finish Ristretto
'''.replace('@NEW@', VIEWER_NEW).replace('@NEXT@', LOCALE_NEW))
    ui.step('REMOVE_EDITOR', r'''
cp /usr/share/icons/hicolor/64x64/apps/org.xfce.mousepad.png "$photo"
mkdir -p "$HOME/.var/app/$viewer/config"
printf 'Viewer profile\n' > "$HOME/.var/app/$viewer/config/neko-profile"
begin Mousepad
review ctrl+d Удаление Mousepad
''', 'remove-editor')
    ui.step('STILL_USED', r'''
accept Mousepad
neko-apps flatpak status "$editor" --json | python3 -c 'import sys,json;p=json.load(sys.stdin)
assert not p["flatpak"] and p["arch"] and not p["cleanup"] and len(p["installed"])==4,p'
if neko-apps flatpak cleanup "$editor" --json; then exit 1; fi
saved
test ! -e "$entries/org.nekoos.Flatpak.Mousepad.desktop"
test -f "$entries/org.nekoos.Flatpak.Ristretto.desktop"
finish Mousepad
''')


def viewer_cleanup(ui):
    ui.step('VIEWER', r'''
saved
test -f "$entries/org.nekoos.Flatpak.Ristretto.desktop"
gtk-launch org.nekoos.Flatpak.Ristretto 'file:///home/neko/Sample%20Image.png'
focus_class Ristretto
sleep 3
test "$(wmctrl -lx | grep -c 'org.xfce.ristretto.Ristretto')" = 1
wmctrl -lx | grep -F 'Sample Image.png - Просмотр изображений'
''', 'viewer')
    ui.step('REMOVE_VIEWER', r'''
key alt+F4
sleep 3
test -z "$(flatpak document-list | tail -n +2)"
begin Ristretto
review ctrl+d Удаление Ristretto
''', 'remove-viewer')
    ui.step('UNUSED', r'''
accept Ristretto
neko-apps flatpak cleanup "$viewer" --json | python3 -c 'import sys,json;p=json.load(sys.stdin)
assert len(p["before"])==2 and set(p["before"])=={a["ref"] for a in p["operations"]} and not p["applied"],p'
review ctrl+k 'Очистка общей платформы' Ristretto
''', 'cleanup')
    ui.step('CLEANED', r'''
accept Ristretto
neko-apps flatpak status "$viewer" --json | python3 -c 'import json,sys
assert not json.load(sys.stdin)["installed"]'
grep -Fx 'Viewer profile' "$HOME/.var/app/$viewer/config/neko-profile"
test ! -e "$entries/org.nekoos.Flatpak.Ristretto.desktop"
finish Ristretto
cmp /usr/share/icons/hicolor/64x64/apps/org.xfce.mousepad.png "$photo"
saved
''')


def scenario(manager, verified):
    manager.initialize(verified)
    with Driver(manager) as driver:
        driver.wait()
        driver.action('system')
        driver.wait(timeout=manager.timeout * 4 + 300)
        state = manager.load()
        pending = state['pending']
        qa.require(pending and pending['phase'] == 'ready' and not pending.get('application'),
                   'Expected a separate signed testing generation')
        system = driver.activate(state)
        with boot(manager, system, 'system', uefi=True) as ui:
            ui.step('UNSUPPORTED', 'test ! -x /usr/bin/flatpak\nselected arch')
        driver.refresh()
        plan = qa.client(manager, 'install', qa.apps.SUPPORT)
        supported = driver.stage('flatpak')
        with boot(manager, supported, 'first') as ui:
            offline_first(ui)
        with boot(manager, supported, 'install', online=True) as ui:
            install_editor(ui)
            editor_update(ui)
        with boot(manager, supported, 'reopen', uefi=True) as ui:
            reopen_editor(ui)
            verify_portal(ui)
        with boot(manager, supported, 'shared', online=True) as ui:
            viewer_shared(ui)
        driver.refresh()
        driver.action('rollback')
        driver.wait()
        with boot(manager, system, 'prior') as ui:
            ui.step('OLD_ROOT', r'''
test ! -x /usr/bin/flatpak
selected arch
saved
test -d "$HOME/.local/share/nekoos/flatpak/repo"
if gtk-launch org.nekoos.Flatpak.Ristretto; then exit 1; fi
''')
        driver.refresh()
        driver.action('rollback')
        driver.wait()
        with boot(manager, supported, 'cleanup', uefi=True) as ui:
            viewer_cleanup(ui)
        driver.refresh()
        driver.capture('provider-retained')
    return {'support': {'id': plan['id'], 'version': plan['version'],
                        'verified_packages': 1 + len(plan['extra_packages']),
                        'approval_sha256': plan['approval_sha256'], 'inventory_sha256': plan['after_sha256']},
            'editor': {'id': MOUSEPAD, 'before': OLD, 'after': NEW,
                       'writes': ['arch', 'flatpak-0.7.0', 'flatpak-0.7.1', 'arch'],
                       'portal': {'file': 'read-write', 'neighbour': 'denied', 'revoked': 'denied',
                                  'network_interfaces': ['lo']}},
            'viewer': {'id': VIEWER, 'version': '0.14.1', 'menu_after_rollback_and_return': True,
                       'before': VIEWER_BEFORE, 'after': VIEWER_NEW,
                       'russian_before': LOCALE_BEFORE, 'russian_after': LOCALE_NEW},
            'platform': {'ref': RUNTIME, 'language': '/ru', 'retained_while_used': True, 'cleanup': True},
            'offline_first_attempt': True, 'cancelled_before_install': True,
            'profiles_preserved': True, 'files_preserved': True}
