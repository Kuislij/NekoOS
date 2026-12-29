"""Guest intentions, host consent and the signed HTTPS fallback are independent."""
import hashlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_update_center as center
import arch_update_window as window

shared, update = center.shared, center.update
GEN = 'gen-' + '1' * 32
REL = json.loads((ROOT / 'arch/releases/testing.json').read_text())
SOURCE = {'snapshot': 'imported',
          'facts': {'PACKAGES': shared.INVENTORIES[shared.base.SNAPSHOT][('librewolf',)]}}
REQUEST = {'operation': 'update', 'id': shared.BROWSER}


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.plan = shared.transaction(SOURCE, REL, REQUEST)
        self.ticket = shared.ticket(GEN, self.plan)

    def transfer(self, payload, reason='guest-shutdown', code=0, guest=True):
        client = Mock()
        client.process.poll.return_value = code
        event = {'event': 'SHUTDOWN', 'data': {'guest': guest, 'reason': reason}}
        client.qmp.stream = io.BytesIO(json.dumps(event).encode() + b'\n')
        port = center.RequestPort()
        left, right = socket.socketpair()
        with left, right:
            port.channel = left
            right.sendall(payload)
            right.shutdown(socket.SHUT_WR)
            port.collect(client)
        return port

    def test_exactly_one_bound_frame_after_guest_shutdown(self):
        data = self.ticket.encode()
        self.assertEqual(len(data), 64)
        port = self.transfer(data)
        self.assertTrue(port.matches(GEN, self.plan))
        self.assertFalse(port.matches('gen-' + '2' * 32, self.plan))
        for key in ('version', 'extra_packages', 'download_bytes', 'before_sha256', 'after_sha256'):
            self.assertFalse(port.matches(GEN, {**self.plan, key: 'other'}))
        for payload in (b'', data[:-1], data + b'\n', data * 2, b'x' * 8192, b'activate --replace-previous'):
            port = self.transfer(payload)
            self.assertLessEqual(len(port.payload or b''), 65)
            self.assertFalse(port.matches(GEN, self.plan))
        for flags in ({'reason': 'guest-reset'}, {'reason': 'host-signal'}, {'code': 1}, {'guest': False}):
            self.assertFalse(self.transfer(data, **flags).matches(GEN, self.plan))

    def test_request_rechecks_the_plan_and_never_opens_a_regular_file_for_writing(self):
        with tempfile.TemporaryDirectory() as work, patch.object(shared, 'SENT', Path(work) / 'sent'), \
                patch.object(shared.apps, 'local_catalog'), patch.object(shared.apps, 'overview') as overview, \
                patch.object(shared, 'update_port') as port:
            port.return_value = Path(work) / 'ordinary'
            port.return_value.write_bytes(b'leave intact')
            for ticket in (None, '0' * 64, self.ticket):
                overview.return_value = {'updates': {'ticket': ticket}}
                with self.assertRaises(RuntimeError):
                    shared.send_request(self.ticket)
            self.assertEqual(port.return_value.read_bytes(), b'leave intact')
            self.assertFalse(shared.SENT.exists())
            port.return_value = Path('/dev/null')
            with patch.object(shared.os, 'write', return_value=64) as send:
                self.assertTrue(shared.send_request(self.ticket)['sent'])
                self.assertEqual(send.call_args.args[1], self.ticket.encode())
                with self.assertRaises(FileExistsError):
                    shared.send_request(self.ticket)
                send.assert_called_once()

    def test_old_window_cannot_replace_a_different_reserve(self):
        manager = Mock()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        manager.state_path = Path(directory.name) / 'state.json'
        state = {'previous': GEN}
        manager.state_path.write_text(json.dumps(state))
        manager.load.return_value = state
        view = center.Review(state=state, state_sha256=center.vm.sha256_file(manager.state_path),
                             actions={'activate'})
        for value in (None, True, 'gen-' + '0' * 32):
            with self.assertRaises(center.Changed):
                center.perform(manager, view, 'activate', retire=value)
        manager.activate.assert_not_called()
        center.perform(manager, view, 'activate', retire=GEN)
        manager.activate.assert_called_once_with(replace_previous=True)
        manager.load.return_value = {'previous': None}
        manager.state_path.write_text(json.dumps(manager.load.return_value))
        with self.assertRaises(center.Changed):
            center.perform(manager, view, 'activate', retire=GEN)
        manager.activate.assert_called_once()

    def test_legacy_trial_nonce_is_not_a_persisted_state_change(self):
        manager = Mock()
        with tempfile.TemporaryDirectory() as name:
            manager.state_path = Path(name) / 'state.json'
            manager.state_path.write_text(json.dumps({'format': 1, 'previous': GEN}))
            manager.status.return_value = {'previous': GEN, 'active': 'old', 'pending': None,
                                           'trial': {'nonce': 'a'}, 'disk_issues': [], 'run_allowed': True}
            manager.approved_release.side_effect = RuntimeError('Unavailable')
            manager.load.return_value = {'previous': GEN, 'active': 'old', 'pending': None,
                                         'trial': {'nonce': 'b'}}
            manager.guarded_boot.side_effect = update.BootCancelled('closed')
            view = center.inspect(manager)
            with self.assertRaises(update.BootCancelled):
                center.perform(manager, view, 'run')
            manager.guarded_boot.assert_called_once()

    def test_host_maps_only_known_failure_reasons(self):
        for code, status in (('pin', 'pin'), ('network', 'network'), ('http_unavailable', 'network'),
                             ('plan_failed', 'dependency'),
                             ('dependency', 'dependency'), ('signature_invalid', 'integrity'), ('space', 'space')):
            self.assertEqual(window.problem(update.PackageFailure(code, 'private response')), status)
            self.assertNotIn('private', window.WARNINGS[status])


class StorageTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.manager = Mock()
        self.manager.state_path = Path(work.name) / 'state.json'
        self.state = {'active': GEN, 'previous': None, 'trial': None, 'pending': None}
        self.manager.state_path.write_text(json.dumps(self.state))
        self.manager.load.return_value = self.state
        self.manager.status.side_effect = lambda **_: {
            **self.state, 'run_allowed': True, 'disk_issues': [],
            'allocated_bytes': {'active': 2**30, 'home': 4096}}
        self.manager.approved_release.side_effect = RuntimeError('No signed release')
        self.plan = dict(can_clean=True, file='downloads-' + 'a' * 32 + '.img', owner_uid=1000,
                         capacity_bytes=2**30, allocated_bytes=2**22, estimated_reclaim_bytes=2**22,
                         confirmation='a' * 64)
        self.manager.downloads.plan.return_value = self.plan

    def test_preview_independent_of_release_and_bound_to_one_reviewed_image(self):
        view = center.inspect(self.manager)
        self.assertIn('clean-cache', view.actions)
        self.assertNotIn('allocated_bytes', view.state)
        disks, cache = window.storage_rows(view)
        self.assertEqual(disks, [('Текущая система', '1.00 ГиБ'), ('Домашняя папка', '4.00 КиБ')])
        self.assertEqual(cache, [('Занято на диске', '4.00 МиБ'), ('Лимит', '1.00 ГиБ'), ('Владелец', 'UID 1000')])
        details = str((disks, cache, view.downloads['file'], window.storage_detail(view)))
        for value in ('4.00 МиБ', '1.00 ГиБ', '4.00 КиБ', 'UID 1000', self.plan['file'], 'WSL'):
            self.assertIn(value, details)
        self.assertNotIn(self.plan['confirmation'], details)
        with self.assertRaises(center.Changed):
            center.perform(self.manager, view, 'storage')
        self.manager.cache_operation.assert_not_called()
        self.manager.cache_operation.return_value = {'removed': None}
        with self.assertRaises(center.Changed):
            center.perform(self.manager, view, 'clean-cache')
        self.manager.cache_operation.assert_called_once_with(clean=True, reviewed=self.plan['confirmation'])
        self.manager.cache_operation.side_effect = update.cache.Changed('cache changed')
        with self.assertRaises(update.cache.Changed) as error:
            center.perform(self.manager, view, 'clean-cache')
        self.assertEqual('changed', window.problem(error.exception))
        self.assertIn('-1.00 МиБ', window.cleanup_notice({'linux_free_change_bytes': -2**20}))

    def test_no_cleanup_on_changed_state_trial_candidate_or_busy_cache(self):
        reviewed = center.inspect(self.manager)
        for key in ('trial', 'pending'):
            self.state[key] = {'phase': 'preparing'}
            view = center.inspect(self.manager)
            self.assertNotIn('clean-cache', view.actions)
            self.assertNotIn('Удалить', window.storage_detail(view))
            with self.assertRaises(center.Changed):
                center.perform(self.manager, reviewed, 'clean-cache')
            self.state[key] = None
        self.manager.state_path.write_text('{}')
        with self.assertRaises(center.Changed):
            center.perform(self.manager, reviewed, 'clean-cache')
        self.manager.downloads.plan.side_effect = RuntimeError('private path')
        view = center.inspect(self.manager)
        self.assertIn('run', view.actions)
        self.assertIn('storage', view.actions)
        self.assertNotIn('clean-cache', view.actions)
        self.assertNotIn('private path', window.storage_detail(view))
        self.manager.cache_operation.assert_not_called()


class ReleaseNetworkTests(unittest.TestCase):
    def probe(self, first, second, *, contents='core'):
        digest = hashlib.sha256(b'core').hexdigest()
        release = {**REL, 'databases': {**REL['databases'], 'core': digest}}
        fixture = r'''
set -euo pipefail
curl() {
    printf '%s\n' "$*" >&2
    printf '%s' '@CONTENTS@' > "$file"
    code=@FIRST@
    if [[ "$host" == umea.* ]]; then code=@SECOND@; fi
    if [[ "$code" == 0 ]]; then echo 200; else echo 000; fi
    return "$code"
}
'''.replace('@CONTENTS@', contents).replace('@FIRST@', str(first)).replace('@SECOND@', str(second))
        result = subprocess.run(['bash', '-c', fixture + update.archive_probe(release, 'TEST')],
                                check=True, text=True, capture_output=True, timeout=5)
        self.assertIn("--proto =https", result.stderr)
        self.assertNotIn('--insecure', result.stderr)
        self.assertNotIn('--location', result.stderr)
        self.assertIn('/repos/2026/10/01/core/os/x86_64/core.db', result.stderr)
        return result.stdout.strip(), len(result.stderr.splitlines())

    def test_bounded_signed_release_probe_stops_on_tls_or_checksum_failure(self):
        self.assertEqual(self.probe(0, 0), ('TEST archive.archlinux.org', 1))
        self.assertEqual(self.probe(28, 0), ('TEST umea.archive.pkgbuild.com', 2))
        self.assertEqual(self.probe(28, 7), ('TEST unavailable', 2))
        self.assertEqual(self.probe(60, 0), ('TEST invalid', 1))
        self.assertEqual(self.probe(0, 0, contents='wrong'), ('TEST invalid', 1))

    def test_no_retry_for_certificate_failure_offline_guest_or_inactive_manager(self):
        for outcome in ('active present unavailable 000 60', 'active missing skipped 000 0',
                        'inactive present unavailable 000 28', 'active present unavailable 403 22'):
            guest = Mock()
            failure = center.vm.NetworkUnavailable(center.vm.network_result('X ' + outcome, 'X'), 'down')
            with patch.object(center.vm, 'check_network', side_effect=failure), \
                    self.assertRaises(update.PackageFailure):
                update.release_network(guest, REL)
            guest.check.assert_not_called()

    def test_timeout_accepts_only_fresh_unique_evidence_for_a_pinned_archive(self):
        for status in ('archive.archlinux.org', 'unavailable', 'invalid', 'other', 'stale', 'duplicate'):
            guest = Mock()
            def check(script, marker):
                start = marker.replace('PROBED', 'PROBE')
                confirmation = start + ' archive.archlinux.org\n'
                data = {'stale': 'OLD archive.archlinux.org', 'duplicate': confirmation * 2}
                guest.content.return_value = data.get(status, start + ' ' + status)
            guest.check.side_effect = check
            result = center.vm.network_result('X active present unavailable 000 28', 'X')
            with patch.object(center.vm, 'check_network', side_effect=center.vm.NetworkUnavailable(result, 'down')):
                if status == 'archive.archlinux.org':
                    update.release_network(guest, REL)
                else:
                    with self.assertRaises(update.PackageFailure):
                        update.release_network(guest, REL)
            guest.check.assert_called_once()
