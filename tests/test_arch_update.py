"""Managed updates must preserve the selected root and user data on failure."""
import copy
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import errno
from io import StringIO
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    'arch_update', Path(__file__).resolve().parents[1] / 'tools/arch_update.py')
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)
from arch_release_qa import signed_fixture


class ReleaseTests(unittest.TestCase):
    def test_release_rejects_commands_urls_and_invalid_dates(self):
        release = json.loads((update.ROOT / 'arch/releases/testing.json').read_text())
        self.assertEqual(update.release_record(release)['snapshot'], '2026/10/01')
        for changes in ({'snapshot': '2026/10/01; touch /tmp/unsafe'},
                        {'snapshot': '2026/02/30'}, {'channel': 'stable'},
                        {'databases': {'core': 'https://untrusted.invalid', 'extra': '0' * 64}},
                        {'architecture': 'other'}, {'server': 'https://untrusted.invalid'}):
            with self.subTest(changes=changes), self.assertRaises((RuntimeError, ValueError)):
                update.release_record({**release, **changes})

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('bash'), 'requires Bash')
    def test_first_boot_waits_for_thunar_window_after_its_process_has_started(self):
        with tempfile.TemporaryDirectory(prefix='neko-boot-window-') as name:
            count = Path(name) / 'calls'
            count.write_text('0\n')
            stubs = r'''
id() { echo 1000; }
cat() { echo systemd; }
uname() { echo QA; }
pacman() { echo /usr/lib/modules/QA/pkgbase; }
systemctl() { echo enabled; }
pgrep() { return 0; }
desktop_environment() { return 0; }
wmctrl() { test "$1" = -m && echo 'Name: Xfwm4'; }
mapped_shell_window() { return 0; }
sleep() { :; }
xdotool() {
    if test "$1" = getdisplaygeometry; then echo '1280 800'; return 0; fi
    test "$1" = search || return 1
    read -r attempts < "$calls_file"
    attempts=$((attempts + 1))
    printf '%s\n' "$attempts" > "$calls_file"
    test "$attempts" -ge 3
}
'''
            script = 'set -euo pipefail\ncalls_file=' + update.shlex.quote(str(count)) + '\n' + stubs + update.BOOT_CHECK
            result = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(count.read_text(), '3\n')

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('bash'), 'requires Bash')
    def test_autohide_requires_a_real_panel_strip_and_enabled_preference(self):
        helpers = r'''
id() { echo 1000; }
cat() { echo systemd; }
uname() { echo QA; }
pacman() { echo /usr/lib/modules/QA/pkgbase; }
systemctl() { echo enabled; }
pgrep() { return 0; }
desktop_environment() { return 0; }
wmctrl() { test "$1" = -m && echo 'Name: Xfwm4'; }
xfconf-query() { echo "/panels/panel-7/autohide-behavior    $preference"; }
xdotool() { echo '800 600'; }
mapped_shell_window() {
    test "$2" = DESKTOP || { test "$strip" = visible && test "$4" -le 3; }
}
sleep() { :; }
'''
        for preference, strip, success in ((0, 'visible', False), (2, 'missing', False),
                                            (1, 'visible', True), (2, 'visible', True)):
            with self.subTest(preference=preference, strip=strip):
                script = f'set -euo pipefail\npreference={preference}\nstrip={strip}\n' + helpers + update.BOOT_CHECK
                result = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, success, result.stderr)


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('qemu-img'),
                     'requires Linux and qemu-img')
class ManagedUpdateTests(unittest.TestCase):
    def setUp(self):
        windows = patch.object(update.storage, 'windows_volume', return_value=None)
        self.windows = windows.start()
        self.addCleanup(windows.stop)
        # /tmp may be a small tmpfs or CI workspace. Capacity cases are deterministic.
        usage = patch.object(shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(
            128 * 1024**3, 32 * 1024**3, 96 * 1024**3))
        usage.start()
        self.addCleanup(usage.stop)
        self.workspace = tempfile.TemporaryDirectory(prefix='neko-update-guards-')
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.manager = update.Manager(self.root)
        self.old = 'gen-' + '1' * 32
        self.new = 'gen-' + '2' * 32
        self.make_disk(self.old)
        self.manager.home.write_bytes(b'current user files')
        self.release = json.loads((update.ROOT / 'arch/releases/testing.json').read_text())
        self.sign_release(1)
        self.facts = {'KERNEL': '7.2.7-arch1-1', 'PACKAGES': 'a' * 64}
        self.state = {'format': 1, 'active': self.old, 'previous': None, 'pending': None,
                      'generations': {self.old: {'snapshot': 'imported', 'seal': None,
                                                  'facts': self.facts}}}
        self.manager.save(self.state)
        self.initial = self.manager.state_path.read_bytes()

    def sign_release(self, sequence):
        catalog = update.catalog
        policy, approval = signed_fixture(self.release, sequence)
        for path, obj in ((catalog.CATALOG, self.release), (catalog.APPROVAL, approval), (catalog.POLICY, policy)):
            update.atomic_json(self.root / path, obj)
        self.approval_sha256 = self.manager.approved_release()[1]['sha256']

    def make_disk(self, identifier):
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2',
                        str(self.manager.disk(identifier)), '64M'], check=True)

    def test_public_prepare_rejects_bad_catalogs_before_creating_images(self):
        from arch_disk_test import INPUTS, command
        catalog = update.catalog
        for path in INPUTS:
            if path in (catalog.CATALOG, catalog.APPROVAL, catalog.POLICY):
                continue
            destination = self.root / path
            destination.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(update.ROOT / path, destination)
        history = self.manager.directory / catalog.CHECKPOINT
        self.assertEqual(json.loads(command(self.manager, 'check-release'))['release'], self.release)
        self.assertFalse(history.exists())
        policy = catalog.read(self.root / catalog.POLICY)
        approval = catalog.read(self.root / catalog.APPROVAL)
        expired = signed_fixture(self.release, 2, expires='2001-01-01T00:00:00Z')
        before = {path: update.vm.sha256_file(path) for path in self.manager.directory.iterdir()}
        for record, trust, proof, reason in (
                ({**self.release, 'channel': 'other'}, policy, approval, 'channel or architecture'),
                ({**self.release, 'snapshot': '2026/10/02'}, policy, approval, 'signature verification'),
                (self.release, policy, {**approval, 'key_id': 'other'}, 'Unknown release key'),
                (self.release, *expired, 'release expired')):
            with self.subTest(reason=reason):
                for path, obj in ((catalog.CATALOG, record), (catalog.POLICY, trust), (catalog.APPROVAL, proof)):
                    update.atomic_json(self.root / path, obj)
                command(self.manager, 'prepare', error=reason)
                self.assertEqual(before, {path: update.vm.sha256_file(path) for path in self.manager.directory.iterdir()})
                self.assertFalse(self.manager.plan()['can_prepare'])

    def test_compact_cli_is_one_shot_and_only_affects_the_new_root(self):
        source = self.manager.disk(self.old)
        before = (update.vm.sha256_file(source), update.vm.sha256_file(self.manager.home))

        def capture(*args):
            output = StringIO()
            with redirect_stdout(output):
                update.main(list(args))
            return output.getvalue()

        with patch.object(update, 'ROOT', self.root), patch.object(update, 'Manager', return_value=self.manager):
            plain = json.loads(capture('plan', '--no-cache'))
            compact = json.loads(capture('plan', '--no-cache', '--compact'))
            self.assertEqual(compact, {**plain, 'requested_system_copy': 'zstd'})
            self.assertEqual(plain, json.loads(capture('plan', '--no-cache')))
            self.assertIn('prepare --compact --no-cache', capture('plan', '--compact', '--no-cache', '--summary'))
            self.assertNotIn('--compact', capture('plan', '--summary'))
            self.assertEqual(self.manager.state_path.read_bytes(), self.initial)
            for action in ('init', 'run', 'activate', 'discard', 'status', 'rollback', 'verify', 'clean-cache'):
                with self.subTest(action=action), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
                    capture(action, '--compact')
                self.assertEqual(exc.exception.code, 2)
            self.windows.return_value = {'volume': 'F:', 'free_bytes': 1}
            with patch.object(update, 'clone') as copying, self.assertRaisesRegex(RuntimeError, 'Windows F:'):
                capture('prepare', '--compact')
            copying.assert_not_called()
            self.windows.return_value = None
            with patch.object(self.manager, 'stage_guest', return_value=self.facts), \
                 patch.object(update, 'clone', wraps=update.clone) as copying:
                capture('prepare', '--compact', '--no-cache')
            state = self.manager.load()
            target = self.manager.disk(state['pending']['id'])
            self.assertEqual(state['pending']['phase'], 'ready')
            self.assertEqual(copying.call_count, 2)
            self.assertEqual(copying.call_args_list[0].args, (source, target))
            self.assertEqual(copying.call_args_list[0].kwargs, {'compact': True})
            self.assertEqual(copying.call_args_list[1].args[0], self.manager.home)
            self.assertFalse(copying.call_args_list[1].kwargs)
            self.assertEqual(update.standalone(target)['format-specific']['data']['compression-type'], 'zstd')
            self.manager.discard()
            with patch.object(update, 'clone', side_effect=OSError('injected')) as copying, \
                 self.assertRaisesRegex(OSError, 'injected'):
                capture('prepare', '--no-cache')
            self.assertEqual(copying.call_args.kwargs, {'compact': False})
            self.assertEqual(self.manager.load()['pending']['phase'], 'failed')
            self.manager.discard()
            self.assertEqual(before, (update.vm.sha256_file(source), update.vm.sha256_file(self.manager.home)))

    def test_checkpoint_error_aborts_before_clone_and_retries_exact_release(self):
        history = self.manager.directory / update.catalog.CHECKPOINT
        with patch.object(update, 'clone') as clone, patch.object(os, 'replace', side_effect=OSError('injected')):
            with self.assertRaisesRegex(OSError, 'injected'):
                self.manager.prepare()
            clone.assert_not_called()
        self.assertFalse(history.exists())
        with patch.object(self.manager, 'save', side_effect=OSError('stopped after checkpoint')):
            with self.assertRaisesRegex(OSError, 'after checkpoint'):
                self.manager.prepare()
        self.assertEqual(self.manager.state_path.read_bytes(), self.initial)
        proof = history.stat()
        with patch.object(update, 'clone', side_effect=OSError('QA after retry')):
            with self.assertRaisesRegex(OSError, 'after retry'):
                self.manager.prepare()
        self.assertTrue(os.path.samestat(proof, history.stat()))
        self.assertEqual(self.manager.load()['pending']['phase'], 'failed')
        self.manager.discard()
        self.assertTrue(history.exists())

    def test_legacy_or_replaced_approval_cannot_activate_a_staged_image(self):
        self.ready()
        for digest in (None, '0' * 64):
            if digest is None:
                self.state['pending'].pop('approval_sha256')
            else:
                self.state['pending']['approval_sha256'] = digest
            self.manager.save(self.state)
            self.assertFalse(self.manager.plan()['can_activate'])
            with self.assertRaisesRegex(RuntimeError, 'approval.*discard and prepare'):
                self.manager.activate()
            self.assertEqual(self.manager.load()['active'], self.old)
        self.manager.discard()

    def test_revocation_between_prepare_and_activate_allows_offline_start_and_discard(self):
        self.ready()
        policy = self.root / update.catalog.POLICY
        revoked = update.catalog.read(policy)
        revoked['keys']['qa']['state'] = 'revoked'
        update.atomic_json(policy, revoked)
        with self.assertRaisesRegex(RuntimeError, 'Revoked'):
            self.manager.activate()
        policy.unlink()
        self.assertEqual(self.manager.boot_selection()['active'], self.old)
        self.manager.discard()
        self.assertTrue(self.manager.status()['run_allowed'])

    @contextmanager
    def writer(self, path, fmt='qcow2'):
        """A real QEMU image lock, without KVM, firmware boot or networking."""
        socket = self.root / 'qmp.sock'
        command = ['qemu-system-x86_64', '-S', '-accel', 'tcg', '-nodefaults',
                   '-display', 'none', '-monitor', 'none', '-serial', 'none',
                   '-qmp', f'unix:{socket},server=on,wait=off',
                   '-drive', f'file={path},format={fmt},if=virtio']
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE) as process:
            monitor = None
            try:
                deadline = time.monotonic() + 10
                while not socket.exists():
                    if process.poll() is not None:
                        self.fail(process.stderr.read().decode())
                    if time.monotonic() >= deadline:
                        self.fail('QEMU did not create its monitor')
                    time.sleep(.02)
                monitor = update.vm.QMP(socket)
                monitor.execute('query-status')
                probe = subprocess.run(['qemu-io', '-f', fmt, '-c', 'length', str(path)],
                                       capture_output=True)
                self.assertNotEqual(probe.returncode, 0)
                self.assertIn(b'lock', probe.stderr.lower())
                yield process
            finally:
                try:
                    if monitor is not None:
                        monitor.execute('quit')
                        process.wait(timeout=10)
                finally:
                    if monitor is not None:
                        monitor.close()
                    if process.poll() is None:
                        process.kill()
                        process.wait()

    def ready(self):
        self.make_disk(self.new)
        self.state['generations'][self.new] = {
            'snapshot': self.release['snapshot'],
            'seal': update.vm.sha256_file(self.manager.disk(self.new)),
            'facts': {**self.facts, 'PACKAGES': 'b' * 64}}
        self.state['pending'] = {'id': self.new, 'phase': 'ready', 'release': self.release,
                                 'approval_sha256': self.approval_sha256,
                                 'source': {'id': self.old, 'sha256': update.vm.sha256_file(
                                     self.manager.disk(self.old))}}
        self.manager.save(self.state)

    def app_candidate(self):
        import arch_managed_apps as apps
        self.facts['PACKAGES'] = apps.base.BASE
        self.ready()
        target = self.state['generations'][self.new]
        target['snapshot'] = 'imported'
        target['facts']['PACKAGES'] = apps.INVENTORIES[apps.base.SNAPSHOT][('librewolf',)]
        self.state['pending']['application'] = {'id': apps.BROWSER, 'operation': 'install'}
        self.manager.save(self.state)

    def test_cache_review_preserves_downloads_through_activation_and_first_boot(self):
        import arch_update_center as center
        image, _ = self.manager.downloads.prepare()
        token = self.manager.cache_operation()['confirmation']
        self.app_candidate()
        with center.locked(self.manager):
            for stage in ('candidate', 'trial'):
                plan = self.manager.cache_operation()
                self.assertTrue(plan['blocked_by_' + stage])
                self.assertFalse(plan['can_clean'])
                self.assertIsNone(plan['confirmation'])
                view = center.inspect(self.manager)
                self.assertEqual(view.downloads, plan)
                self.assertIn('storage', view.actions)
                self.assertNotIn('clean-cache', view.actions)
                with self.assertRaisesRegex(RuntimeError, 'Preserving downloads'):
                    self.manager.cache_operation(clean=True, reviewed=token)
                self.assertTrue(image.is_file())
                if stage == 'candidate':
                    self.manager.activate()
            self.manager.rollback()
            self.assertTrue(self.manager.cache_operation()['blocked_by_trial'])
            self.manager.finish_boot(self.old, self.manager.begin_boot(self.manager.load()))
            self.assertTrue(self.manager.cache_operation()['can_clean'])
            self.assertIn('clean-cache', center.inspect(self.manager).actions)

    def test_graphical_and_console_plan_and_stale_release(self):
        import arch_update_center as center
        self.facts['PACKAGES'] = center.apps.INVENTORIES[center.apps.base.SNAPSHOT][('librewolf',)]
        self.manager.save(self.state)
        with center.locked(self.manager):
            view = center.inspect(self.manager)
            self.assertEqual(view.applications['update'], center.apps.execute(
                self.manager, 'update', center.apps.BROWSER))
            self.assertEqual(view.plan, self.manager.plan())
            self.assertEqual(view.actions, {'run', 'update', 'remove', 'storage'})
            self.assertEqual(set(view.allocated_bytes), {'active', 'home'})
            self.assertIsNone(view.downloads['file'])
            self.sign_release(2)
            with self.assertRaisesRegex(RuntimeError, 'Release changed'):
                center.perform(self.manager, view, 'update')
        self.assertEqual(self.manager.load()['active'], self.old)
        self.assertIsNone(self.manager.load()['pending'])

    def test_graphical_cancel_keeps_source_home_and_failed_copy_separate(self):
        import arch_update_center as center
        self.facts['PACKAGES'] = center.apps.base.BASE
        self.manager.save(self.state)
        before = update.vm.sha256_file(self.manager.disk(self.old))
        with center.locked(self.manager):
            view = center.inspect(self.manager)
            self.assertEqual(view.actions, {'run', 'system', 'install', 'storage'})
            with self.assertRaises(update.PrepareCancelled):
                center.perform(self.manager, view, 'install', progress=lambda step: step == 'copy')
            self.assertIsNone(self.manager.load()['pending'])
            with self.assertRaises(update.PrepareCancelled):
                center.perform(self.manager, view, 'install', progress=lambda step: step == 'startup')
            failed = center.inspect(self.manager)
            self.assertEqual(failed.state['pending']['phase'], 'failed')
            self.assertEqual(failed.actions, {'discard', 'storage'})
            with self.assertRaises(center.Changed):
                center.perform(self.manager, failed, 'activate')
            center.perform(self.manager, failed, 'discard')
            self.assertEqual(center.inspect(self.manager).actions, view.actions)
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')
        self.assertEqual(before, update.vm.sha256_file(self.manager.disk(self.old)))

    def test_graphical_trust_failure_never_enables_activation_and_does_not_remove_reserve(self):
        import arch_update_center as center
        self.app_candidate()
        with center.locked(self.manager):
            review = center.inspect(self.manager)
            self.assertEqual(review.actions, {'discard', 'activate', 'storage'})
            (self.root / update.catalog.APPROVAL).unlink()
            without_trust = center.inspect(self.manager)
            self.assertEqual(without_trust.warning, 'trust')
            self.assertEqual(without_trust.actions, {'discard', 'storage'})
            with self.assertRaises((RuntimeError, OSError)):
                center.perform(self.manager, review, 'activate')
            self.assertEqual(self.manager.load()['active'], self.old)
            center.perform(self.manager, without_trust, 'discard')
            self.assertEqual(center.inspect(self.manager).actions, {'run', 'storage'})

    def test_graphical_disk_busy_and_space_failures_prevent_preparation(self):
        import arch_update_center as center
        self.facts['PACKAGES'] = center.apps.base.BASE
        self.manager.save(self.state)
        with center.locked(self.manager):
            with update.vm.exclusive_image(self.manager.home):
                review = center.inspect(self.manager)
                self.assertEqual(review.warning, 'busy')
                self.assertEqual(review.actions, set())
            with patch.object(update.storage, 'windows_volume', return_value={'volume': 'F:', 'free_bytes': 1}):
                review = center.inspect(self.manager)
                self.assertEqual(review.actions, {'run', 'storage'})
                self.assertIn('insufficient_space', review.applications['install']['blockers'])

    def test_same_snapshot_application_keeps_approval_and_needs_an_explicit_activation(self):
        import arch_managed_apps as apps
        self.app_candidate()
        plan = self.manager.plan()
        self.assertEqual(plan['target_snapshot'], 'imported')
        self.assertEqual(plan['application']['id'], apps.BROWSER)
        self.assertTrue(plan['can_activate'])
        self.assertEqual(plan['storage']['download_cache_capacity_bytes'], 0)
        with self.assertRaisesRegex(RuntimeError, 'existing_candidate'):
            apps.execute(self.manager, 'install', apps.VIEWER, True)
        self.assertEqual(self.manager.load()['active'], self.old)
        self.manager.activate()
        state = self.manager.load()
        self.assertEqual((state['active'], state['previous']), (self.new, self.old))
        self.assertEqual(state['trial']['phase'], 'armed')
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')
        with self.assertRaisesRegex(RuntimeError, 'unconfirmed_boot'):
            apps.execute(self.manager, 'update', apps.BROWSER, True)

    def test_application_candidate_refuses_unrelated_target_and_invalid_approval(self):
        self.app_candidate()
        self.state['pending']['application']['id'] = 'org.xfce.ristretto'
        self.manager.save(self.state)
        with self.assertRaisesRegex(RuntimeError, 'Application candidate'):
            self.manager.activate()
        self.state['pending']['application']['id'] = 'io.gitlab.librewolf-community'
        self.state['pending']['approval_sha256'] = 'c' * 64
        self.manager.save(self.state)
        with self.assertRaisesRegex(RuntimeError, 'release approval'):
            self.manager.activate()
        self.manager.discard()
        self.assertEqual(self.manager.load()['active'], self.old)

    def test_activation_refuses_stale_source_without_touching_either_generation(self):
        self.ready()
        subprocess.run(['qemu-io', '-f', 'qcow2', '-c', 'write -P 0xab 0 512',
                        str(self.manager.disk(self.old))], check=True, stdout=subprocess.DEVNULL)
        paths = (self.manager.state_path, self.manager.disk(self.old),
                 self.manager.disk(self.new), self.manager.home)
        before = [update.vm.sha256_file(p) for p in paths]
        with self.assertRaisesRegex(RuntimeError, 'discard.*prepare'):
            self.manager.activate()
        self.assertEqual(self.manager.status()['disk_issues'][0]['role'], 'pending')
        self.assertEqual(before, [update.vm.sha256_file(p) for p in paths])
        self.manager.discard()
        self.assertEqual(self.manager.load()['active'], self.old)

    def test_home_changes_alone_do_not_invalidate_candidate_and_activation_holds_all_locks(self):
        self.ready()
        self.manager.home.write_bytes(b'last file')
        save = self.manager.save

        def verify_locks(state):
            for path in (self.manager.disk(self.old), self.manager.disk(self.new), self.manager.home):
                with self.assertRaises(update.vm.ImageBusy):
                    with update.vm.exclusive_image(path):
                        self.fail('image lock was lost before the selection was durable')
            save(state)

        with patch.object(self.manager, 'save', verify_locks):
            self.manager.activate()
        self.assertEqual(self.manager.load()['active'], self.new)
        self.assertEqual(self.manager.home.read_bytes(), b'last file')

    def test_legacy_ready_transaction_needs_a_fresh_prepare(self):
        self.ready()
        del self.state['pending']['source']
        for version in (1, 2):
            self.manager.save(self.state if version == 1 else self.manager.load())
            before = self.manager.state_path.read_bytes()
            with self.assertRaisesRegex(RuntimeError, 'discard.*prepare'):
                self.manager.activate()
            self.assertEqual(self.manager.state_path.read_bytes(), before)
            self.assertEqual(self.manager.load()['active'], self.old)
        self.manager.discard()
        self.assertIsNone(self.manager.load()['pending'])

    def test_invalid_source_proof_is_rejected(self):
        self.ready()
        for proof in (None, {}, {'id': self.new, 'sha256': 'a' * 64},
                      {'id': self.old, 'sha256': 'short'}):
            self.state['pending']['source'] = proof
            self.manager.save(self.state)
            with self.assertRaisesRegex(RuntimeError, 'source'):
                self.manager.activate()

    def test_activation_and_rollback_keep_home_and_both_complete_roots(self):
        self.ready()
        root_hash = update.vm.sha256_file(self.manager.disk(self.old))
        self.manager.activate()
        self.assertEqual(self.manager.load()['active'], self.new)
        self.manager.home.write_bytes(b'a file created after updating')
        home_hash = update.vm.sha256_file(self.manager.home)
        self.manager.rollback()
        restored = self.manager.load()
        self.assertEqual((restored['active'], restored['previous']), (self.old, self.new))
        self.assertEqual(update.vm.sha256_file(self.manager.home), home_hash)
        self.assertEqual(update.vm.sha256_file(self.manager.disk(self.old)), root_hash)
        self.manager.rollback()
        self.assertEqual(self.manager.load()['active'], self.new)

    def test_failed_atomic_activation_keeps_previous_selection(self):
        self.ready()
        before = self.manager.state_path.read_bytes()
        with patch.object(update.os, 'replace', side_effect=OSError('simulated power loss')):
            with self.assertRaises(OSError):
                self.manager.activate()
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertEqual(self.manager.load()['active'], self.old)
        self.assertTrue(self.manager.disk(self.new).exists())
        self.assertEqual(list(self.manager.directory.glob('.state-*')), [])

    def test_modified_candidate_is_refused_before_activation(self):
        self.ready()
        before = self.manager.state_path.read_bytes()
        with self.manager.disk(self.new).open('ab') as stream:
            stream.write(b'modified after verification')
        with self.assertRaisesRegex(RuntimeError, 'checksum failed'):
            self.manager.activate()
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    def test_ready_candidate_requires_seal_and_package_facts(self):
        self.ready()
        for field, value in (('seal', None), ('facts', {})):
            with self.subTest(field=field):
                bad = copy.deepcopy(self.state)
                bad['generations'][self.new][field] = value
                self.manager.save(bad)
                before = self.manager.state_path.read_bytes()
                with self.assertRaisesRegex(RuntimeError, 'lacks its verification'):
                    self.manager.activate()
                self.assertEqual(self.manager.state_path.read_bytes(), before)

    def test_failure_to_reserve_space_never_publishes_a_candidate(self):
        state = self.manager.state_path.read_bytes()
        denied = OSError(errno.ENOSPC, 'full')
        with patch.object(update.os, 'posix_fallocate', side_effect=denied), \
                patch.object(update, 'clone') as copying:
            with self.assertRaises(OSError) as exc:
                self.manager.prepare(use_cache=False)
            self.assertEqual(exc.exception.errno, errno.ENOSPC)
            copying.assert_not_called()
        self.assertEqual(self.manager.state_path.read_bytes(), state)
        self.assertIsNone(self.manager.load()['pending'])
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    def test_reserve_is_released_before_writing_failure_without_native_fallocate(self):
        start = self.manager.home.read_bytes()
        reserve = tempfile.TemporaryFile(dir=self.manager.directory)
        save = self.manager.save
        seen = []

        def watch(state):
            phase = state['pending']['phase']
            seen.append((phase, reserve.closed))
            if phase == 'preparing':
                self.assertGreaterEqual(os.fstat(reserve.fileno()).st_size, 256 * 1024)
            save(state)

        with reserve, patch.object(update.os, 'posix_fallocate', side_effect=OSError(errno.EOPNOTSUPP, 'fs')), \
                patch.object(update.tempfile, 'TemporaryFile', return_value=reserve), \
                patch.object(self.manager, 'save', side_effect=watch), \
                patch.object(update, 'clone', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaises(OSError) as exc:
                self.manager.prepare(use_cache=False)
            self.assertEqual(exc.exception.errno, errno.ENOSPC)
        self.assertEqual(seen, [('preparing', False), ('failed', True)])
        self.manager.discard()
        self.assertEqual(self.manager.home.read_bytes(), start)

    def test_copy_failure_and_missing_pending_disk_are_discardable(self):
        root_hash = update.vm.sha256_file(self.manager.disk(self.old))
        with patch.object(self.manager, 'require_space'), patch.object(update, 'clone',
                side_effect=OSError('simulated ENOSPC during copy')):
            with self.assertRaises(OSError):
                self.manager.prepare()
        pending = self.manager.load()['pending']
        self.assertEqual(pending['phase'], 'failed')
        self.assertFalse(self.manager.disk(pending['id']).exists())
        with self.assertRaisesRegex(RuntimeError, 'completely tested'):
            self.manager.activate()
        self.manager.discard()
        self.assertIsNone(self.manager.load()['pending'])
        self.assertEqual(update.vm.sha256_file(self.manager.disk(self.old)), root_hash)
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    @unittest.skipUnless(shutil.which('qemu-system-x86_64'), 'requires QEMU system emulator')
    def test_interrupted_candidate_with_live_qemu_survives_discard(self):
        originals = (self.manager.disk(self.old), self.manager.home)
        hashes = [update.vm.sha256_file(p) for p in originals]
        for phase in ('preparing', 'failed'):
            with self.subTest(phase=phase):
                self.ready()
                self.state['pending']['phase'] = phase
                self.manager.save(self.state)
                before = self.manager.state_path.read_bytes()
                path = self.manager.disk(self.new)
                with self.writer(path) as process:
                    with self.assertRaisesRegex(RuntimeError, 'busy'):
                        self.manager.discard()
                    self.assertIsNone(process.poll())
                    self.assertTrue(path.exists())
                    self.assertEqual(self.manager.state_path.read_bytes(), before)
                self.manager.discard()
                self.assertFalse(path.exists())
                self.assertIsNone(self.manager.load()['pending'])
                self.assertEqual([update.vm.sha256_file(p) for p in originals], hashes)

    def test_guard_lasts_through_unlink_and_allows_incomplete_copy(self):
        self.ready()
        self.state['pending']['phase'] = 'preparing'
        self.manager.save(self.state)
        path = self.manager.disk(self.new)
        unlink = Path.unlink
        probes = []

        def guarded_unlink(target, *args, **kwargs):
            if target == path:
                probe = subprocess.run(['qemu-io', '-f', 'qcow2', '-c', 'write 0 512',
                                        str(target)], capture_output=True)
                self.assertNotEqual(probe.returncode, 0)
                self.assertIn(b'lock', probe.stderr.lower())
                probes.append(True)
            return unlink(target, *args, **kwargs)

        with patch.object(Path, 'unlink', guarded_unlink):
            self.manager.discard()
        self.assertEqual(probes, [True])
        self.manager.save(self.state)
        path.write_bytes(b'partial')
        self.manager.discard()
        self.assertFalse(path.exists())

    def test_discard_never_unlinks_a_file_that_appears_after_missing_probe(self):
        self.ready()
        self.state['pending']['phase'] = 'failed'
        self.manager.save(self.state)
        path = self.manager.disk(self.new)
        path.unlink()
        save = self.manager.save

        def concurrent_creation(state):
            save(state)
            path.write_bytes(b'unrelated')

        with patch.object(self.manager, 'save', concurrent_creation):
            self.manager.discard()
        self.assertEqual(path.read_bytes(), b'unrelated')

    def test_low_space_is_refused_before_transaction_or_disk_creation(self):
        usage = shutil._ntuple_diskusage(100, 99, 1)
        with patch.object(update.shutil, 'disk_usage', return_value=usage):
            with self.assertRaisesRegex(RuntimeError, '24 GiB'):
                self.manager.prepare()
        self.assertEqual(self.manager.state_path.read_bytes(), self.initial)
        self.assertEqual(len(list(self.manager.directory.glob('gen-*.qcow2'))), 1)

    def test_candidate_and_home_symlinks_or_hardlinks_are_refused(self):
        self.ready()
        outside = self.root / 'outside.qcow2'
        self.manager.disk(self.new).rename(outside)
        self.manager.disk(self.new).symlink_to(outside)
        before = outside.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
            self.manager.activate()
        self.assertEqual(outside.read_bytes(), before)
        self.manager.disk(self.new).unlink()
        outside.rename(self.manager.disk(self.new))
        os.link(self.manager.home, self.root / 'shared-home')
        with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
            self.manager.rollback()
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    def test_external_backing_disk_is_refused(self):
        self.ready()
        self.manager.disk(self.new).unlink()
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2',
                        '-b', str(self.manager.disk(self.old)), str(self.manager.disk(self.new))], check=True)
        before = self.manager.state_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'external backing'):
            self.manager.activate()
        self.assertEqual(self.manager.state_path.read_bytes(), before)

    def test_unsafe_duplicate_and_missing_generation_references_are_refused(self):
        for changes in ({'active': '../external'}, {'active': self.new},
                        {'previous': self.old}, {'active': ['unsafe']}):
            with self.subTest(changes=changes):
                self.manager.save({**self.state, **changes})
                with self.assertRaises(RuntimeError):
                    self.manager.load()
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    def test_same_release_preserves_previous_and_needs_no_cleanup(self):
        self.ready()
        self.manager.activate()
        boot = self.manager.load()
        nonce = self.manager.begin_boot(boot)
        self.manager.finish_boot(self.new, nonce)
        before = self.manager.state_path.read_bytes()
        self.assertIn('already_active', self.manager.plan()['prepare_blockers'])
        with self.assertRaisesRegex(RuntimeError, 'already active'):
            self.manager.prepare()
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.manager.forget_previous()
        self.assertFalse(self.manager.disk(self.old).exists())
        self.assertTrue(self.manager.disk(self.new).exists())
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    def test_modified_previous_generation_blocks_rollback(self):
        self.ready()
        self.manager.activate()
        before = self.manager.state_path.read_bytes()
        with self.manager.disk(self.old).open('ab') as stream:
            stream.write(b'corruption')
        with self.assertRaisesRegex(RuntimeError, 'checksum failed'):
            self.manager.rollback()
        self.assertEqual(self.manager.state_path.read_bytes(), before)

    def test_confirmed_root_can_run_and_remove_missing_truncated_or_modified_secondary(self):
        for role in ('pending', 'previous'):
            for fault in ('missing', 'truncated', 'changed'):
                with self.subTest(role=role, fault=fault):
                    self.ready()
                    if role == 'previous':
                        self.manager.activate()
                        self.manager.finish_boot(self.new, self.manager.begin_boot(self.manager.load()))
                    state = self.manager.load()
                    active = self.manager.disk(state['active'])
                    target = self.manager.disk(self.new if role == 'pending' else self.old)
                    if fault == 'missing':
                        target.unlink()
                    elif fault == 'truncated':
                        target.write_bytes(b'bad')
                    else:
                        with target.open('ab') as stream:
                            stream.write(b'changed')
                    before = self.manager.state_path.read_bytes()
                    status = self.manager.status()
                    issue, = status['disk_issues']
                    self.assertEqual((issue['role'], issue['id']), (role, target.stem))
                    self.assertIn('discard' if role == 'pending' else 'forget-previous', issue['actions'])
                    self.assertTrue(status['run_allowed'])
                    with self.assertRaises(RuntimeError):
                        (self.manager.activate if role == 'pending' else self.manager.rollback)()
                    with patch.object(update.vm, 'run_vm') as run:
                        self.manager.run(headless=True)
                        self.assertIn(f'file={active},format=qcow2,if=virtio', run.call_args.args[0])
                    self.assertEqual(self.manager.state_path.read_bytes(), before)
                    (self.manager.discard if role == 'pending' else self.manager.forget_previous)()
                    self.assertFalse(target.exists())
                    self.assertEqual(self.manager.load()['active'], active.stem)
                    self.assertTrue(active.exists())
                    if role == 'previous':
                        # Recreate the initial fixture for the next independent failure.
                        active.unlink()
                        self.make_disk(self.old)
                        self.manager.save(self.state)

    def test_no_degraded_boot_or_deletion_with_damaged_active_or_unconfirmed_recovery(self):
        self.ready()
        for role in ('active', 'previous'):
            if role == 'previous':
                self.manager.activate()
            path = self.manager.disk(self.old)
            saved = path.read_bytes()
            path.write_bytes(b'truncated')
            before = self.manager.state_path.read_bytes()
            status = self.manager.status()
            self.assertFalse(status['run_allowed'])
            self.assertEqual(status['disk_issues'][0]['role'], role)
            with patch.object(update.vm, 'run_vm') as run:
                for action in (self.manager.run, self.manager.verify, self.manager.discard,
                               self.manager.forget_previous, self.manager.rollback):
                    with self.assertRaises(RuntimeError):
                        action()
                run.assert_not_called()
            self.assertEqual(self.manager.state_path.read_bytes(), before)
            path.write_bytes(saved)

    @unittest.skipUnless(shutil.which('qemu-system-x86_64'), 'requires QEMU system emulator')
    def test_busy_secondary_or_home_cannot_be_treated_as_damage(self):
        self.ready()
        before = self.manager.state_path.read_bytes()
        for path, fmt in ((self.manager.disk(self.new), 'qcow2'), (self.manager.home, 'raw')):
            with self.writer(path, fmt):
                self.assertFalse(self.manager.status()['run_allowed'])
                for action in (self.manager.activate, self.manager.discard, self.manager.run):
                    with self.assertRaises(update.vm.ImageBusy):
                        action()
                self.assertEqual(self.manager.state_path.read_bytes(), before)

    def test_ambiguous_metadata_is_not_a_repairable_disk_problem(self):
        self.ready()
        for before in (self.manager.state_path.read_bytes().replace(b'"format": 1', b'"format": true'),
                       self.manager.state_path.read_bytes().replace(b'"active":', b'"active": "x", "active":'),
                       self.manager.state_path.read_bytes().replace(b'"phase":', b'"phase": "x", "phase":')):
            self.manager.state_path.write_bytes(before)
            for action in (self.manager.status, self.manager.discard, self.manager.run):
                with self.assertRaises(RuntimeError):
                    action()
            self.assertEqual(self.manager.state_path.read_bytes(), before)

    def test_missing_previous_seal_cannot_bypass_rollback_verification(self):
        self.ready()
        self.manager.activate()
        state = self.manager.load()
        state['generations'][self.old]['seal'] = None
        self.manager.save(state)
        before = self.manager.state_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'missing its verification seal'):
            self.manager.rollback()
        self.assertEqual(self.manager.state_path.read_bytes(), before)

    def test_host_lock_refuses_parallel_update(self):
        lock = self.manager.directory / '.managed.lock'
        with update.vm.file_lock(lock):
            with self.assertRaisesRegex(RuntimeError, 'Another build or VM'):
                with update.vm.file_lock(lock):
                    self.fail('a second updater obtained the lock')
        self.assertEqual(self.manager.state_path.read_bytes(), self.initial)

    def test_progress_alone_does_not_acknowledge_completion_of_the_guest_shell(self):
        guest = Mock()
        observed = []

        def send(script):
            output = subprocess.run(['bash', '-c', script], text=True, capture_output=True, check=True)
            guest.content.return_value = output.stdout

        def wait(marker):
            lines = guest.content().splitlines()
            self.assertTrue(marker.startswith('NEKO_UPDATE_SHELL_'))
            if 'ARCH_GUEST_FAILED' in lines:
                raise RuntimeError('guest failed after progress')
            self.assertIn(marker, lines)
            observed.append(lines)

        guest.send.side_effect = send
        guest.wait.side_effect = wait
        self.manager.run_transaction(guest, ['bash', '-c', 'echo NEKO_UPDATE_PREPARED; echo HELPER_EXIT'])
        self.assertLess(observed[0].index('HELPER_EXIT'), len(observed[0]) - 1)
        with self.assertRaisesRegex(RuntimeError, 'failed after progress'):
            self.manager.run_transaction(guest, ['bash', '-c', 'echo NEKO_UPDATE_PREPARED; exit 1'])
        with self.assertRaisesRegex(RuntimeError, 'without confirming'):
            self.manager.run_transaction(guest, ['true'])

    def test_activation_arms_first_boot_and_old_metadata_migrates_without_disk_writes(self):
        self.ready()
        old_hash = update.vm.sha256_file(self.manager.disk(self.old))
        self.manager.activate()
        state = self.manager.load()
        self.assertEqual(state['format'], 2)
        self.assertEqual(state['trial']['phase'], 'armed')
        self.assertEqual((state['trial']['id'], state['trial']['previous']), (self.new, self.old))
        legacy = {key: value for key, value in state.items() if key not in ('trial', 'last_recovery')}
        legacy['format'] = 1
        self.manager.save(legacy)
        before = self.manager.state_path.read_bytes()
        self.assertEqual(self.manager.load()['trial']['phase'], 'armed')
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertEqual(update.vm.sha256_file(self.manager.disk(self.old)), old_hash)

    def test_stale_confirmation_cannot_acknowledge_another_boot(self):
        self.ready(); self.manager.activate()
        state = self.manager.load()
        previous_nonce = state['trial']['nonce']
        nonce = self.manager.begin_boot(state)
        self.assertNotEqual(nonce, previous_nonce)
        before = self.manager.state_path.read_bytes()
        for identifier, wrong_nonce in ((self.new, previous_nonce), (self.old, nonce)):
            with self.assertRaisesRegex(RuntimeError, 'Stale or mismatched'):
                self.manager.finish_boot(identifier, wrong_nonce)
            self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.manager.finish_boot(self.new, nonce)
        self.assertIsNone(self.manager.load()['trial'])

    def test_unconfirmed_boot_blocks_deleting_the_only_fallback(self):
        self.ready(); self.manager.activate()
        before = self.manager.state_path.read_bytes()
        for operation in (self.manager.prepare, self.manager.forget_previous):
            with self.assertRaisesRegex(RuntimeError, 'not confirmed'):
                operation()
            self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertTrue(self.manager.disk(self.old).exists())

    def test_interrupted_boot_recovers_once_without_reverting_home(self):
        self.ready(); self.manager.activate()
        self.manager.begin_boot(self.manager.load())
        self.manager.home.write_bytes(b'new files during the unconfirmed boot')
        home_hash = update.vm.sha256_file(self.manager.home)
        state = self.manager.recover_boot('interrupted_boot')
        self.assertEqual((state['active'], state['previous']), (self.old, self.new))
        self.assertIsNone(state['trial'])
        self.assertEqual(state['last_recovery']['cause'], 'interrupted_boot')
        self.assertEqual(update.vm.sha256_file(self.manager.home), home_hash)
        before = self.manager.state_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'No interrupted'):
            self.manager.recover_boot('interrupted_boot')
        self.assertEqual(self.manager.state_path.read_bytes(), before)

    def confirmed_update(self):
        self.ready()
        self.manager.activate()
        self.manager.finish_boot(self.new, self.manager.begin_boot(self.manager.load()))
        return self.manager.load()

    def next_release(self):
        self.release = {**self.release, 'snapshot': '2026/10/02'}
        self.sign_release(2)

    def three_roots(self):
        state = self.confirmed_update()
        self.next_release()
        third = 'gen-' + '3' * 32
        self.make_disk(third)
        state['generations'][third] = {'snapshot': self.release['snapshot'], 'facts': self.facts,
                                       'seal': update.vm.sha256_file(self.manager.disk(third))}
        state['pending'] = {'id': third, 'phase': 'ready', 'release': self.release,
                            'approval_sha256': self.approval_sha256,
                            'source': {'id': self.new, 'sha256': update.vm.sha256_file(self.manager.disk(self.new))}}
        self.manager.save(state)
        return third

    def test_plan_reports_both_filesystems_missing_release_and_retained_generation(self):
        self.confirmed_update()
        self.next_release()
        before = self.manager.state_path.read_bytes()
        self.windows.return_value = {'volume': 'F:', 'free_bytes': 123}
        plan = self.manager.plan()
        self.assertFalse(plan['can_prepare'])
        self.assertEqual(plan['storage']['insufficient_space'], ['Windows F:'])
        self.assertEqual(plan['storage']['temporary_capacity_bytes'], 64 * 1024**2 + self.manager.home.stat().st_size)
        self.assertGreater(plan['previous_allocated_bytes'], 0)
        with self.assertRaisesRegex(RuntimeError, 'Windows F:'):
            self.manager.prepare()
        self.windows.return_value = {'volume': 'F:', 'free_bytes': 128 * 1024**3}
        self.assertTrue(self.manager.plan()['can_prepare'])
        (self.root / 'arch/releases/testing.json').unlink()
        self.assertIn('release_unavailable', self.manager.plan()['prepare_blockers'])
        with self.assertRaisesRegex(RuntimeError, 'Missing file'):
            self.manager.prepare()
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertTrue(self.manager.disk(self.old).exists())

    def test_previous_survives_failed_prepare_and_discard(self):
        self.confirmed_update()
        self.next_release()
        paths = (self.manager.disk(self.old), self.manager.disk(self.new), self.manager.home)
        before = [update.vm.sha256_file(path) for path in paths]
        with patch.object(update, 'clone', side_effect=OSError('out of space')):
            with self.assertRaises(OSError):
                self.manager.prepare()
        state = self.manager.load()
        self.assertEqual(state['previous'], self.old)
        self.assertEqual(len(state['generations']), 3)
        with self.assertRaisesRegex(RuntimeError, 'Keep the fallback'):
            self.manager.forget_previous()
        with self.assertRaisesRegex(RuntimeError, 'already exists'):
            self.manager.prepare()
        self.manager.discard()
        self.assertEqual(before, [update.vm.sha256_file(path) for path in paths])
        self.assertEqual(self.manager.load()['previous'], self.old)

    def test_explicit_replacement_after_commit_leaves_exactly_two_roots(self):
        third = self.three_roots()
        before = self.manager.state_path.read_bytes()
        self.assertEqual(self.manager.plan()['activation'], 'activate --replace-previous')
        with self.assertRaisesRegex(RuntimeError, '--replace-previous'):
            self.manager.activate()
        with patch.object(self.manager, 'save', side_effect=OSError('injected')):
            with self.assertRaises(OSError):
                self.manager.activate(replace_previous=True)
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertTrue(self.manager.disk(self.old).exists())
        self.manager.activate(replace_previous=True)
        state = self.manager.load()
        self.assertEqual((state['active'], state['previous']), (third, self.new))
        self.assertEqual(state['trial']['id'], third)
        self.assertFalse(self.manager.disk(self.old).exists())
        self.assertEqual(len(list(self.manager.directory.glob('gen-*.qcow2'))), 2)

    def test_stale_second_candidate_still_keeps_the_oldest_generation(self):
        self.three_roots()
        with self.manager.disk(self.new).open('ab') as stream:
            stream.write(b'edit after staging')
        self.assertFalse(self.manager.plan()['can_activate'])
        with self.assertRaisesRegex(RuntimeError, 'discard and prepare'):
            self.manager.activate(replace_previous=True)
        self.assertEqual(self.manager.load()['previous'], self.old)
        self.assertTrue(self.manager.disk(self.old).exists())

    def test_interrupted_cleanup_never_accumulates_more_automatic_copies(self):
        third = self.three_roots()
        with patch.object(self.manager, 'unlink_image', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(RuntimeError, 'Selection committed'):
                self.manager.activate(replace_previous=True)
        state = self.manager.load()
        self.assertEqual(state['active'], third)
        self.assertEqual(state['previous'], self.new)
        self.manager.finish_boot(third, self.manager.begin_boot(state))
        self.assertEqual(self.manager.plan()['untracked_images'], [self.manager.disk(self.old).name])
        self.release = {**self.release, 'snapshot': '2026/10/03'}
        self.sign_release(3)
        with self.assertRaisesRegex(RuntimeError, 'untracked images'):
            self.manager.prepare()
        self.assertTrue(self.manager.disk(self.old).exists())

    def test_discard_holds_both_the_candidate_and_recorded_private_home(self):
        self.ready()
        self.state['pending'].update(phase='preparing', private_home=True)
        self.manager.save(self.state)
        scratch = self.manager.private_home(self.new)
        scratch.write_bytes(b'partial home')
        before = self.manager.state_path.read_bytes()
        with update.vm.exclusive_image(scratch):
            with self.assertRaises(update.vm.ImageBusy):
                self.manager.discard()
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertTrue(self.manager.disk(self.new).exists())
        self.manager.discard()
        self.assertFalse(scratch.exists())
        self.assertFalse(self.manager.disk(self.new).exists())
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    def test_rollback_qa_rejects_wrong_selection_before_starting_any_guest(self):
        before = self.confirmed_update()
        with patch.object(self.manager, 'rollback'), patch.object(self.manager, 'boot') as boot:
            with self.assertRaisesRegex(RuntimeError, 'Wrong rollback selection'):
                update.check_rollback(self.manager, before, 'true')
            boot.assert_not_called()

    def test_rollback_qa_rejects_an_automatic_fallback_even_if_desktop_works(self):
        before = self.confirmed_update()

        @contextmanager
        def faulty_boot(disk, *args, **kwargs):
            if disk == self.manager.disk(self.old):
                raise update.BootFailure('regressed on the old system')
            yield Mock()

        with patch.object(self.manager, 'boot', faulty_boot):
            with self.assertRaisesRegex(RuntimeError, 'unexpected automatic recovery'):
                update.check_rollback(self.manager, before, 'true')
        self.assertEqual(self.manager.load()['active'], self.new)

    def test_rollback_qa_checks_both_boots_and_detects_a_second_boot_package_change(self):
        before = self.confirmed_update()
        boots = []

        @contextmanager
        def boot(disk, home, tag, uefi, offline, **kwargs):
            guest = Mock()
            boots.append((disk, home, uefi, offline, guest))
            yield guest

        with patch.object(self.manager, 'boot', boot), patch.object(
                self.manager, 'facts', side_effect=[self.facts, {**self.facts, 'PACKAGES': 'c' * 64}]):
            with self.assertRaisesRegex(RuntimeError, 'package versions'):
                update.check_rollback(self.manager, before, 'test -O both_files')
        self.assertEqual([(disk, home, firmware, offline) for disk, home, firmware, offline, _ in boots],
                         [(self.manager.disk(self.old), self.manager.home, flag, True) for flag in (True, False)])
        for *_, guest in boots:
            guest.check.assert_any_call(update.HOME_CHECK + 'test -O both_files', 'NEKO_ROLLBACK_FILES_READY')
        self.assertIsNone(self.manager.load()['trial'])

    def test_failed_atomic_recovery_does_not_select_a_half_written_state(self):
        self.ready(); self.manager.activate()
        self.manager.begin_boot(self.manager.load())
        before = self.manager.state_path.read_bytes()
        with patch.object(update.os, 'replace', side_effect=OSError('simulated write failure')):
            with self.assertRaises(OSError):
                self.manager.recover_boot('desktop_not_ready')
        self.assertEqual(self.manager.state_path.read_bytes(), before)
        self.assertEqual(self.manager.load()['active'], self.new)

    def test_changed_fallback_blocks_automatic_recovery(self):
        self.ready(); self.manager.activate()
        self.manager.begin_boot(self.manager.load())
        before = self.manager.state_path.read_bytes()
        with self.manager.disk(self.old).open('ab') as stream:
            stream.write(b'changed fallback')
        with self.assertRaisesRegex(RuntimeError, 'checksum failed'):
            self.manager.recover_boot('interrupted_boot')
        self.assertEqual(self.manager.state_path.read_bytes(), before)

    def test_invalid_trial_references_are_refused(self):
        self.ready(); self.manager.activate()
        original = self.manager.load()
        for changes in ({'id': self.old}, {'previous': self.new}, {'phase': 'confirmed'},
                        {'nonce': 'invalid'}):
            state = copy.deepcopy(original)
            state['trial'].update(changes)
            self.manager.save(state)
            with self.assertRaisesRegex(RuntimeError, 'first-boot recovery state'):
                self.manager.load()

    def test_graphics_metadata_rejects_bad_digests_and_unsafe_criteria(self):
        self.ready()
        good = dict(guard='a'*64, profile='c'*64, initrd='d'*64, require='nvidia')
        self.assertEqual(update.graphics_check({}), '')
        script = update.graphics_check(dict(graphics=good))
        self.assertIn('desktop nvidia', script)
        self.assertIn('d'*64 + '  /boot/initramfs-linux.img', script)
        self.assertLess(script.index('sha256sum'), script.index('/usr/bin/python3'))
        for change in (None, {}, dict(good, require=''), dict(good, require='frames\nexit 0'),
                       dict(good, initrd=True), dict(good, profile='bad'), dict(good, guard='0'*65),
                       dict(good, kernel='extra')):
            with self.subTest(value=change):
                state = copy.deepcopy(self.state)
                state['generations'][self.new]['graphics'] = change
                self.manager.save(state)
                with self.assertRaisesRegex(RuntimeError, 'graphics readiness'):
                    self.manager.activate()
                with self.assertRaisesRegex(RuntimeError, 'graphics readiness'):
                    update.graphics_check(dict(graphics=change))

    def test_graphics_loss_reverts_once_after_a_healthy_desktop_and_rechecks_fallback(self):
        self.ready()
        for key, requirement in ((self.new, 'nvidia'), (self.old, 'frames')):
            self.state['generations'][key]['graphics'] = dict(
                guard='a'*64, profile='c'*64, initrd='d'*64, require=requirement)
        self.manager.save(self.state)
        self.manager.activate()
        new, restored = Mock(), Mock()
        new.check.side_effect = [None, RuntimeError('software')]
        new.process.poll.return_value = None
        new.qmp = None
        new.content.return_value = ''
        launched = []

        @contextmanager
        def boot(disk, home, *args, **kwargs):
            self.assertEqual(home, self.manager.home)
            launched.append(disk)
            yield new if len(launched) == 1 else restored

        with patch.object(self.manager, 'boot', boot):
            with self.manager.guarded_boot() as guest:
                self.assertIs(guest, restored)
        self.assertEqual(launched, [self.manager.disk(self.new), self.manager.disk(self.old)])
        self.assertIn('xfce4-panel', new.check.call_args_list[0].args[0])
        self.assertIn('desktop nvidia', new.check.call_args_list[1].args[0])
        self.assertIn('desktop frames', restored.check.call_args.args[0])
        state = self.manager.load()
        self.assertEqual((state['active'], state['previous']), (self.old, self.new))
        self.assertEqual(state['last_recovery']['cause'], 'graphics_not_ready')
        self.assertIsNone(state['trial'])
        self.assertEqual(self.manager.home.read_bytes(), b'current user files')

    def test_staging_or_activation_cannot_drop_the_confirmed_driver_requirement(self):
        requirement = dict(guard='a'*64, profile='c'*64, initrd='d'*64, require='nvidia')
        self.state['generations'][self.old]['graphics'] = requirement
        self.manager.save(self.state)
        with patch.object(self.manager, 'stage_guest', return_value=self.facts):
            with self.assertRaisesRegex(RuntimeError, 'required graphics'):
                self.manager.prepare(use_cache=False)
        self.assertEqual(self.manager.load()['pending']['phase'], 'failed')
        self.manager.discard()
        self.ready()
        for replacement in ({}, dict(graphics=dict(requirement, require='frames'))):
            self.state['generations'][self.new].update(replacement)
            self.manager.save(self.state)
            with self.assertRaisesRegex(RuntimeError, 'required graphics'):
                self.manager.activate()
            self.assertEqual(self.manager.load()['active'], self.old)

    def test_graphics_pass_is_required_before_confirming_a_trial(self):
        self.ready()
        self.state['generations'][self.new]['graphics'] = dict(
            guard='a'*64, profile='c'*64, initrd='d'*64, require='frames')
        self.manager.save(self.state)
        self.manager.activate()
        guest = Mock()
        phases = []
        guest.check.side_effect = lambda *args: phases.append(self.manager.load(check_disks=False)['trial']['phase'])

        @contextmanager
        def boot(*args, **kwargs):
            yield guest

        with patch.object(self.manager, 'boot', boot):
            with self.manager.guarded_boot():
                self.assertIsNone(self.manager.load(check_disks=False)['trial'])
        self.assertEqual(phases, ['booting', 'booting'])
        self.assertIn('NEKO_GRAPHICS_CONFIRMED_', guest.check.call_args.args[1])
        self.assertIsNone(self.manager.load()['last_recovery'])

    def test_guard_limit_is_bounded_and_can_be_set_for_slow_hosts(self):
        self.ready()
        self.manager.activate()
        with patch.object(self.manager, 'boot', side_effect=OSError('no display')) as launch:
            with self.assertRaises(OSError):
                self.manager.run(headless=True)
            self.assertEqual(launch.call_args.kwargs['timeout'], 360)
            with self.assertRaises(OSError):
                self.manager.verify(uefi=True, timeout=480)
            self.assertEqual(launch.call_args.kwargs['timeout'], 480)
            self.assertTrue(launch.call_args.args[3])
        self.assertEqual(self.manager.load()['trial']['phase'], 'armed')

    def test_host_start_failure_keeps_selected_system_retryable(self):
        self.ready(); self.manager.activate()
        with patch.object(self.manager, 'boot', side_effect=OSError('display not available')):
            with self.assertRaises(OSError):
                with self.manager.guarded_boot():
                    self.fail('guest should not start')
        state = self.manager.load()
        self.assertEqual(state['active'], self.new)
        self.assertEqual(state['trial']['phase'], 'armed')
        self.assertIsNone(state['last_recovery'])

    def test_closing_first_boot_does_not_immediately_reopen_another_os(self):
        self.ready(); self.manager.activate()
        with patch.object(self.manager, 'boot', side_effect=update.BootCancelled('closed')):
            with self.assertRaises(update.BootCancelled):
                with self.manager.guarded_boot():
                    self.fail('guest should not start')
        self.assertEqual(self.manager.load()['trial']['phase'], 'armed')
        self.assertEqual(self.manager.load()['active'], self.new)

    def test_failure_after_confirmation_does_not_trigger_automatic_rollback(self):
        self.ready(); self.manager.activate()
        @contextmanager
        def running_guest(*args, **kwargs):
            yield Mock()
        with patch.object(self.manager, 'boot', running_guest):
            with self.assertRaisesRegex(RuntimeError, 'unrelated action'):
                with self.manager.guarded_boot():
                    raise RuntimeError('unrelated action failed after boot')
        state = self.manager.load()
        self.assertEqual(state['active'], self.new)
        self.assertIsNone(state['trial'])
        self.assertIsNone(state['last_recovery'])

    def test_unhealthy_fallback_stops_after_one_recovery_attempt(self):
        self.ready(); self.manager.activate()
        @contextmanager
        def failed_guests(*args, **kwargs):
            if args[0] == self.manager.disk(self.new):
                raise update.BootFailure('no desktop')
            guest = Mock()
            guest.check.side_effect = RuntimeError('fallback is unhealthy too')
            yield guest
        with patch.object(self.manager, 'boot', failed_guests):
            with self.assertRaisesRegex(RuntimeError, 'unhealthy too'):
                with self.manager.guarded_boot():
                    self.fail('neither guest is ready')
        state = self.manager.load()
        self.assertEqual(state['active'], self.old)
        self.assertIsNone(state['trial'])
        self.assertEqual(state['last_recovery']['cause'], 'desktop_not_ready')


if __name__ == '__main__':
    unittest.main()
