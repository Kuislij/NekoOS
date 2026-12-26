"""Verify catalog signatures, authority changes, and durable host-side history."""
import copy
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_release as catalog
from arch_release_qa import signed_fixture
import arch_update as update


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('ssh-keygen'), 'Linux and OpenSSH required')
class CatalogTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='neko-catalog-')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.manager = update.Manager(self.root)
        self.history = self.manager.directory / catalog.CHECKPOINT
        self.release = catalog.read(update.ROOT / catalog.CATALOG)
        self.policy, self.approval = signed_fixture(self.release, 4)
        self.install()

    def install(self):
        for name, value in ((catalog.CATALOG, self.release), (catalog.APPROVAL, self.approval),
                            (catalog.POLICY, self.policy)):
            update.atomic_json(self.root / name, value)

    def test_source_signature_and_independent_openssh_payload(self):
        release, approval = catalog.verify(update.ROOT)
        cmd = [sys.executable, str(update.ROOT / 'tools/arch_release.py'), 'payload',
               '--sequence', str(approval['sequence']), '--key-id', approval['key_id'],
               '--expires-utc', approval['expires_utc']]
        raw = subprocess.check_output(cmd)
        self.assertEqual(update.hashlib.sha256(raw).hexdigest(), approval['sha256'])
        self.assertEqual(json.loads(raw)['release'], release)
        self.assertNotIn(b'\n', raw)
        self.assertNotIn(b'signature', raw)

    def test_tampering_with_every_signed_field_and_signature_rejected(self):
        for key, value in (('snapshot', '2026/10/02'), ('channel', 'stable'), ('architecture', 'i686'),
                           ('format', True), ('url', 'https://example.invalid')):
            with self.subTest(field=key), self.assertRaises(RuntimeError):
                update.atomic_json(self.root / catalog.CATALOG, {**self.release, key: value})
                self.manager.release()
        for repo in ('core', 'extra'):
            damaged = copy.deepcopy(self.release)
            damaged['databases'][repo] = '0' * 64
            update.atomic_json(self.root / catalog.CATALOG, damaged)
            with self.assertRaisesRegex(RuntimeError, 'signature verification'):
                self.manager.release()
        self.install()
        for key, value in (('sequence', 5), ('sequence', True), ('sequence', 0), ('sequence', 4.0),
                           ('expires_utc', '2099-01-01T00:00:00Z'), ('key_id', 'other'),
                           ('signature', 'broken'), ('format', 2)):
            update.atomic_json(self.root / catalog.APPROVAL, {**self.approval, key: value})
            with self.subTest(field=key, value=value), self.assertRaises(RuntimeError):
                self.manager.release()
        self.assertFalse(self.history.exists())

    def test_reject_ambiguous_documents_and_untrusted_inputs(self):
        for filename in (catalog.CATALOG, catalog.APPROVAL, catalog.POLICY):
            self.install()
            path = self.root / filename
            path.write_text('{"format":1,' + path.read_text()[1:])
            with self.assertRaisesRegex(RuntimeError, 'duplicate keys'):
                self.manager.release()
            path.write_bytes(b' ' * 32769)
            with self.assertRaisesRegex(RuntimeError, 'Oversized'):
                self.manager.release()
            path.unlink()
            path.symlink_to(update.ROOT / filename)
            with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
                self.manager.release()
            path.unlink()

    def test_expiry_boundary_and_namespace(self):
        last = catalog.expiry(self.approval['expires_utc'])
        self.assertEqual(catalog.verify(self.root, now=last - datetime.timedelta(seconds=1))[0], self.release)
        with self.assertRaisesRegex(RuntimeError, 'expired'):
            catalog.verify(self.root, now=last)
        self.policy, self.approval = signed_fixture(self.release, 4, namespace='unrelated.protocol')
        self.install()
        with self.assertRaisesRegex(RuntimeError, 'signature verification'):
            self.manager.release()

    def test_wrong_public_key_and_policy_errors(self):
        policy, _ = signed_fixture(self.release, 4)
        for damaged in (policy, {**self.policy, 'keys': {}}, {**self.policy, 'min_sequence': 5},
                        {**self.policy, 'channel': 'stable'}, {**self.policy, 'architecture': 'other'},
                        {**self.policy, 'keys': {'qa': self.policy['keys']['qa'], 'other': self.policy['keys']['qa']}},
                        {**self.policy, 'keys': {'qa': {'state': 'active', 'public_key': 'ssh-ed25519 invalid\n'}}}):
            update.atomic_json(self.root / catalog.POLICY, damaged)
            with self.assertRaises(RuntimeError):
                self.manager.release()

    def test_rotation_revocation_replay_and_identical_retry(self):
        _, initial = self.manager.approved_release()
        self.assertFalse(self.history.exists())
        self.manager.remember_release(initial)
        first = self.history.stat()
        with patch.object(update, 'atomic_json', side_effect=AssertionError('unexpected rewrite')):
            self.manager.remember_release(self.manager.approved_release()[1])
        self.assertTrue(os.path.samestat(first, self.history.stat()))
        original = self.approval
        rotated, self.approval = signed_fixture(self.release, 5, 'next')
        self.install()
        with self.assertRaisesRegex(RuntimeError, 'Unknown release key'):
            self.manager.release()
        self.policy['keys'].update(rotated['keys'])
        self.install()
        self.manager.remember_release(self.manager.approved_release()[1])
        self.approval = original
        self.install()
        # A local VM rollback is independent of this file.
        with self.assertRaisesRegex(RuntimeError, 'older testing catalog'):
            self.manager.release()
        self.policy['keys']['qa']['state'] = 'revoked'
        self.install()
        with self.assertRaisesRegex(RuntimeError, 'Revoked'):
            self.manager.release()
        self.assertEqual(catalog.read(self.history)['sequence'], 5)

    def test_different_valid_catalog_at_same_sequence_is_never_an_idempotent_retry(self):
        self.manager.remember_release(self.manager.approved_release()[1])
        saved = self.history.read_bytes()
        self.release['snapshot'] = '2026/10/02'
        self.policy, self.approval = signed_fixture(self.release, 4)
        self.install()
        with self.assertRaisesRegex(RuntimeError, 'Different catalog'):
            self.manager.release()
        self.assertEqual(self.history.read_bytes(), saved)

    def test_power_loss_before_replace_preserves_history_and_allows_retry(self):
        self.manager.remember_release(self.manager.approved_release()[1])
        previous = self.history.read_bytes()
        self.policy, self.approval = signed_fixture(self.release, 5)
        self.install()
        _, metadata = self.manager.approved_release()
        with patch.object(os, 'replace', side_effect=OSError('injected')):
            with self.assertRaisesRegex(OSError, 'injected'):
                self.manager.remember_release(metadata)
        self.assertEqual(previous, self.history.read_bytes())
        self.assertFalse(list(self.history.parent.glob('.state-*')))
        self.manager.remember_release(self.manager.approved_release()[1])
        self.assertEqual(catalog.read(self.history), catalog.checkpoint(metadata))

    def test_invalid_history_does_not_reset_floor(self):
        _, approved = self.manager.approved_release()
        checkpoint = catalog.checkpoint(approved)
        for field, value in (('sha256', 'bad'), ('channel', 'stable'), ('architecture', 'arm'),
                             ('sequence', False), ('sequence', -1), ('format', 2)):
            update.atomic_json(self.history, {**checkpoint, field: value})
            with self.assertRaises(RuntimeError):
                self.manager.remember_release(approved)
            self.assertEqual(catalog.read(self.history)[field], value)
        self.history.unlink()
        self.history.symlink_to(self.root / 'missing')
        with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
            self.manager.approved_release()
