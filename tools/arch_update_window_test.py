"""Drive the stock host and guest windows on a private Xvfb server, never the user's display."""
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import arch_managed_apps_test as qa
import arch_update_window as ui
import arch_update as update
from arch_vm import open_guarded_log

INPUTS = ('tools/arch_update_center.py', 'tools/arch_update_window.py', 'tools/arch_update_window_test.py')


def test_window(root, timeout, *, flatpak=False, cache=False):
    for tool in ('xvfb-run', 'Xvfb', 'xauth', 'xdotool'):
        if not shutil.which(tool):
            raise RuntimeError(f'Missing window test dependency: {tool}')
    env = {**os.environ, 'GDK_BACKEND': 'x11', 'NO_AT_BRIDGE': '1'}
    for variable in ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS'):
        env.pop(variable, None)
    subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 1366x850x24 -nolisten tcp',
                    sys.executable, '-B', str(root / 'tools/arch_update_window_test.py'), str(timeout),
                    'cache' if cache else 'flatpak' if flatpak else 'window'],
                   cwd=root, env=env, check=True)


def xdo(*args, search=False):
    result = subprocess.run(['xdotool', *args], text=True, capture_output=True, timeout=8)
    if search and result.returncode == 1 and not result.stderr:
        return ''
    result.check_returncode()
    return result.stdout.strip()


class Driver:
    def __init__(self, manager):
        self.manager = manager
        self.log = manager.logs / 'arch-update-window.log'

    def __enter__(self):
        with open_guarded_log(self.log) as log:
            self.child = subprocess.Popen(['bash', 'os', 'arch', 'update', 'center',
                                           '--timeout', str(self.manager.timeout)], cwd=self.manager.root,
                                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        return self

    def __exit__(self, kind, value, trace):
        if self.child.poll() is None:
            try:
                if kind is None:
                    self.press(ui.TITLE, 'ctrl+q')
                    self.child.wait(timeout=10)
            finally:
                if self.child.poll() is None:
                    # Only this disposable process group, with no user disks.
                    os.killpg(self.child.pid, signal.SIGTERM)
                    self.child.wait(timeout=15)
        if kind is None:
            qa.require(self.child.returncode == 0, 'Managed window exited with an error')

    def wait(self, title=ui.TITLE, timeout=180):
        end = time.monotonic() + timeout
        while self.child.poll() is None and time.monotonic() < end:
            ids = xdo('search', '--onlyvisible', '--name', '^' + re.escape(title) + '$', search=True)
            if ids:
                return ids.splitlines()[-1]
            time.sleep(.25)
        raise RuntimeError(f'No window {title!r}. Check {self.log.name}')

    def press(self, title, *keys):
        window = self.wait(title, 20)
        xdo('windowraise', window, 'windowfocus', '--sync', window, 'key', '--delay', '130', *keys)
        time.sleep(.35)

    def capture(self, tag, title=ui.TITLE):
        from gi.repository import Gdk
        window = self.wait(title)
        time.sleep(.35)
        geometry = xdo('getwindowgeometry', '--shell', window)
        values = dict(line.split('=') for line in geometry.splitlines() if '=' in line)
        x, y, width, height = (int(values[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT'))
        root = Gdk.get_default_root_window()
        # With no window manager Xvfb keeps the top-left corner fixed when
        # GTK reveals actions after a refresh. Move the window, never resize it.
        if (width <= root.get_width() and height <= root.get_height()
                and (x < 0 or y < 0 or x + width > root.get_width() or y + height > root.get_height())):
            xdo('windowmove', '--sync', window, '0', '0')
            time.sleep(.2)
            geometry = xdo('getwindowgeometry', '--shell', window)
            values = dict(line.split('=') for line in geometry.splitlines() if '=' in line)
            x, y = (int(values[k]) for k in ('X', 'Y'))
        qa.require(x >= 0 and y >= 0 and x + width <= root.get_width() and y + height <= root.get_height(),
                   f'Managed window exceeds the test screen: {x} {y} {width} {height}')
        pixels = Gdk.pixbuf_get_from_window(root, x, y, width, height)
        pixels.savev(str(self.manager.previews / ('app-window-' + tag + '.png')), 'png', [], [])

    def action(self, action):
        button, shortcut = ui.BUTTONS[action]
        self.press(ui.TITLE, 'ctrl+' + shortcut)
        self.press(button, 'Tab', 'Return')

    def refresh(self):
        self.press(ui.TITLE, 'F5')
        self.wait()

    def stage(self, operation):
        before = self.manager.load(check_disks=False)
        name, identity = ('install', qa.apps.SUPPORT) if operation == 'flatpak' else (operation, qa.apps.BROWSER)
        plan = qa.client(self.manager, name, identity)
        qa.require(plan['change'] and not plan['blockers'], 'Expected an available verified application plan')
        self.action(operation)
        if operation == 'update':
            self.capture('progress', ui.PHASES['source'] + ' — ' + ui.TITLE)
        self.wait(timeout=self.manager.timeout * 4 + 300)
        state = self.manager.load()
        pending = state['pending']
        qa.require(state['active'] == before['active'] and state['previous'] == before['previous'] and
                   pending and pending['phase'] == 'ready' and
                   pending['application'] == {'operation': name, 'id': plan['id']} and
                   pending['approval_sha256'] == plan['approval_sha256'] and
                   state['generations'][pending['id']]['facts']['PACKAGES'] == plan['after_sha256'],
                   'GUI staging differs from the signed CLI plan')
        if operation != 'remove':
            log = (self.manager.logs / 'arch-update-prepare-normal.log').read_text(errors='replace')
            qa.require(f"sha256={plan['sha256']} signature=ok" in log, 'No signed application package')
            if operation == 'flatpak':
                checked = re.findall(r'^NEKO_PACKAGE_VERIFIED package=([^ ]+) .* signature=ok$', log, re.M)
                expected = ['flatpak', *plan['extra_packages']]
                qa.require(sorted(checked) == sorted(expected), 'Missing evidence for a Flatpak dependency')
        self.capture(operation + '-ready')
        print('NEKO_WINDOW_STAGED', operation, flush=True)
        return self.activate(state)

    def activate(self, state):
        previous = state['previous']
        identifier = state['pending']['id']
        self.action('activate')
        if previous:
            title = 'Заменить старый резерв?'
            self.capture('replace', title)
            self.press(title, 'Return')
            qa.require(self.manager.load(check_disks=False) == state and self.manager.disk(previous).is_file(),
                       'Default action removed the reserve')
            self.action('activate')
            self.press(title, 'Tab', 'Return')
        self.wait()
        after = self.manager.load(check_disks=False)
        qa.require(after['active'] == identifier and after['previous'] == state['active'] and
                   after['trial']['phase'] == 'armed' and after['pending'] is None, 'Unexpected activation')
        return identifier

    def run_guest(self, phase='running'):
        self.press(ui.TITLE, 'ctrl+r')
        self.wait(ui.PHASES[phase] + ' — ' + ui.TITLE, timeout=2 * update.BOOT_TIMEOUT + 90)
        window = self.wait('QEMU')
        xdo('windowraise', window, 'windowfocus', '--sync', window, 'mousemove', '--window', window, '260', '180')
        time.sleep(1)

    def xfce(self, command):
        self.press('QEMU', 'alt+F2')
        time.sleep(1.5)
        self.press('QEMU', 'ctrl+a')
        xdo('type', '--delay', '85', '--', command)
        self.press('QEMU', 'Return')

    def shutdown(self):
        self.xfce('xfce4-session-logout --halt')
        self.wait(timeout=260)

    def transfer(self):
        self.run_guest()
        self.xfce('neko-apps')
        time.sleep(3)
        self.press('QEMU', 'ctrl+3')
        time.sleep(2)
        self.capture('guest', 'QEMU')
        self.press('QEMU', 'ctrl+u')
        self.press('QEMU', 'Tab', 'space')
        time.sleep(2)
        self.press('QEMU', 'alt+F4')
        self.shutdown()
        qa.require('NEKO_CENTER_REQUEST requested' in self.log.read_text().splitlines(),
                   'The verified guest request did not reach the host window')
        self.capture('review')
        original = self.manager.state_path.read_bytes()
        self.action('update')
        source = ui.PHASES['source'] + ' — ' + ui.TITLE
        self.wait(source)
        self.press(source, 'Escape')
        self.wait()
        qa.require(self.manager.state_path.read_bytes() == original and
                   'NEKO_CENTER_CANCELLED update' in self.log.read_text().splitlines(),
                   'Cancellation before copy creation did not preserve state')
        self.capture('cancelled')


def scenario(manager, verified):
    from arch_boot_test import stage_fixture
    manager.initialize(verified)
    initial = manager.load()
    _, _, family = qa.apps.match_inventory(initial['generations'][initial['active']])
    first, second = (qa.apps.WOLF[s][0] for s in (qa.apps.base.SNAPSHOT, qa.apps.TESTING))
    previews = {}
    with Driver(manager) as driver:
        driver.wait()
        with update.vm.exclusive_image(manager.home):
            driver.refresh()
            driver.capture('busy')
        approval = manager.root / update.catalog.APPROVAL
        # The trust failure is confined to the private copy of the metadata.
        signature = approval.read_bytes()
        try:
            approval.write_bytes(b'{}\n')
            driver.refresh()
            driver.capture('trust')
        finally:
            approval.write_bytes(signature)
        driver.refresh()
        old = driver.stage('install')
        installed = qa.boot(manager, old, 'install', first, center=previews)
        driver.refresh()
        driver.transfer()
        plan = qa.client(manager, 'update', qa.apps.BROWSER)
        qa.require(all(plan[k] == v for k, v in previews['install'].items()), 'Approved and displayed plans differ')
        new = driver.stage('update')
        updated = qa.boot(manager, new, 'update', second, uefi=True, center=previews)
        qa.require(updated['PACKAGES'] == plan['after_sha256'] and not previews['update']['change'],
                   'Updated inventory differs from the preview')
        driver.refresh()
        driver.action('rollback')
        driver.wait()
        restored = qa.boot(manager, old, 'rollback', first)
        qa.require(restored == installed, 'The previous OS and application were not restored')
        driver.refresh()
        driver.capture('rollback')
        driver.action('rollback')
        driver.wait()
        again = qa.boot(manager, new, 'return', second, uefi=True)
        qa.require(again == updated, 'The updated profile could not be opened again')
        driver.refresh()
        removed = driver.stage('remove')
        final = qa.boot(manager, removed, 'remove', None, uefi=True)
        qa.require(final['PACKAGES'] == family[qa.apps.TESTING][()], 'Incorrect inventory after removal')
        # This fixture deliberately disables LightDM only in a new throwaway generation.
        failed, working = stage_fixture(manager, fault='desktop', activate=False)
        driver.refresh()
        driver.activate(manager.load(check_disks=False))
        driver.run_guest(phase='recovered')
        driver.shutdown()
        status = manager.status()
        recovery = status['last_recovery']
        qa.require(status['active'] == working == removed and status['trial'] is None and
                   recovery and recovery['failed'] == failed and recovery['restored'] == working and
                   recovery['cause'] == 'desktop_not_ready', 'Unexpected first-boot recovery')
        driver.capture('recovered')
    with manager.guarded_boot(tag='final-home', offline=True) as guest:
        guest.check(qa.document(qa.DOCUMENT, qa.PAGE) + qa.document(qa.AFTER, 'NekoOS after update'),
                    'NEKO_WINDOW_DOCUMENTS_KEPT')
        guest.poweroff(timeout=150)
    return {'application': qa.apps.BROWSER, 'observed_plans': previews, 'installed': installed,
            'updated': updated, 'return': again, 'after_rollback': restored, 'after_removal': final,
            'automatic_recovery': recovery['cause'], 'guest_request_verified': True,
            'cancelled_before_copy': True, 'replacement_declined_first': True,
            'documents_reopened': True, 'default_browser_preserved': True,
            'scope': 'GTK on Xvfb, Xfce inside QEMU, isolated BIOS and UEFI checks'}


def cache_scenario(root):
    """Use only the disposable ENOSPC fixture and an empty sparse ext4 cache."""
    from arch_space_test import FILES, make_fixture
    vm = update.vm
    report = vm.safe_directory(root / 'build/logs', create=True) / 'arch-cache-window-summary.json'
    update.atomic_json(report, {'result': 'running'})
    inputs = {f: vm.sha256_file(root / f) for f in (*FILES, *qa.INPUTS, *INPUTS)}
    with tempfile.TemporaryDirectory(prefix='cache-ui-', dir=root / 'build') as temporary:
        work = Path(temporary)
        manager, state = make_fixture(work)
        for path in inputs.keys() - set(FILES):
            (work / path).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(root / path, work / path)
        protected = (manager.home, manager.state_path, manager.disk(state['active']), manager.disk(state['previous']))
        before = [vm.sha256_file(p) for p in protected]
        image, _ = manager.downloads.prepare()
        plan = manager.cache_operation()
        qa.require(plan['can_clean'] and 0 < plan['allocated_bytes'] < plan['capacity_bytes'],
                   'Expected a sparse cache with a cleanup plan')
        dialog, key = ui.BUTTONS['storage']
        with Driver(manager) as driver:
            driver.wait()
            driver.press(ui.TITLE, 'ctrl+' + key)
            driver.capture('storage', dialog)
            driver.press(dialog, 'Return')
            qa.require(manager.cache_operation() == plan, 'Default response did not preserve the cache')
            driver.press(ui.TITLE, 'ctrl+' + key)
            driver.press(dialog, 'Escape')
            qa.require(manager.cache_operation() == plan, 'Escape did not preserve the cache')
            driver.press(ui.TITLE, 'ctrl+' + key)
            driver.wait(dialog)
            # Same name, same filesystem, different reviewed contents/metadata.
            stamp = image.stat().st_mtime_ns - 1_000_000_000
            os.utime(image, ns=(stamp, stamp))
            driver.press(dialog, 'Tab', 'Return')
            driver.wait()
            current = manager.cache_operation()
            qa.require(current['confirmation'] != plan['confirmation'] and current['can_clean']
                       and 'Download cache changed' in driver.log.read_text(), 'Old consent did not expire')
            driver.press(ui.TITLE, 'ctrl+' + key)
            driver.wait(dialog)
            with vm.exclusive_image(image):
                driver.press(dialog, 'Tab', 'Return')
                driver.wait()
                qa.require(image.exists() and 'Image busy' in driver.log.read_text(), 'A live cache was not refused')
            driver.refresh()
            qa.require(manager.cache_operation() == current, 'Unexpected cache change')
            driver.action('storage')
            driver.wait()
            driver.capture('storage-done')
            qa.require(not image.exists() and manager.downloads.find() is None, 'Selected cache was not removed')
            driver.press(ui.TITLE, 'ctrl+' + key)
            driver.press(dialog, 'Return')
        removed = re.findall(r'^NEKO_CENTER_CACHE_REMOVED (\d+) (-?\d+)$', driver.log.read_text(), re.M)
        qa.require(len(removed) == 1 and int(removed[0][0]) == current['allocated_bytes'],
                   'Expected one cleanup receipt with the reviewed allocation')
        qa.require([vm.sha256_file(p) for p in protected] == before, 'Cleanup changed a protected file')
        qa.require(all(vm.sha256_file(root / path) == digest for path, digest in inputs.items()),
                   'Window test inputs changed')
        previews = vm.safe_directory(root / 'out/previews', create=True)
        for name in ('app-window-storage.png', 'app-window-storage-done.png'):
            with open_guarded_log(previews / name) as out:
                out.write((manager.previews / name).read_bytes())
    update.atomic_json(report, dict(result='passed', inputs_sha256=inputs, display='private Xvfb',
                                    fixture='two synthetic qcow2 images, document and sparse ext4',
                                    protected_sha256=before, default_cancel=True, escape_cancel=True,
                                    stale_refused=True, busy_refused=True, removed_count=len(removed),
                                    allocated_bytes=plan['allocated_bytes'], capacity_bytes=plan['capacity_bytes'],
                                    linux_free_change_bytes=int(removed[0][1])))
    print('NEKO_CACHE_WINDOW_PASSED')


if __name__ == '__main__':
    auth = Path(os.environ.get('XAUTHORITY', ''))
    if (not auth.parent.name.startswith('xvfb-run.') or auth.name != 'Xauthority' or not auth.is_file()
            or os.environ.get('GDK_BACKEND') != 'x11' or os.environ.get('WAYLAND_DISPLAY')
            or not re.fullmatch(r':[0-9]{2,}', os.environ.get('DISPLAY', ''))):
        sys.exit('Use bash os arch update test-window to create a private X server')
    import gi
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk
    Gdk.init([])
    if sys.argv[2:] == ['cache']:
        cache_scenario(update.ROOT)
    else:
        qa.test_managed_apps(update.ROOT, int(sys.argv[1]), center=True, window=True,
                             flatpak=sys.argv[2:] == ['flatpak'])
