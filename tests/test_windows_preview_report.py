"""Recheck the signed test catalog, Xfce screens and two independent game saves."""
import base64
import copy
import hashlib
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_preview_report as report
import arch_peak_report as peak

EVIDENCE = ROOT / 'docs/validation/preview-guest-2026-12-29.json'
CYCLE = EVIDENCE.with_name('space-test-windows-preview-games-2026-12-29-guest.json')
LOCAL = EVIDENCE.with_name('space-test-windows-preview-local-files2-2026-12-29-guest.json')


class PreviewReport(unittest.TestCase):
    def setUp(self):
        self.data = report.read(EVIDENCE)

    def test_published_run_and_captures(self):
        self.assertEqual(report.summary(self.data), dict(
            packages=8, installed=622843045, bytes=82868719, signed_catalog_checked=False,
            boots=['bios', 'uefi'], checked=18, plays=5))
        for shot in ('install', 'review', 'wizard', 'play-menu'):
            picture = EVIDENCE.with_name(f'preview-{shot}-2026-12-29.png')
            self.assertEqual(hashlib.sha256(picture.read_bytes()).hexdigest(), self.data['captures'][shot])

    def test_completed_second_cycle_matches_the_published_images_and_both_profiles(self):
        data = report.read(CYCLE)
        self.assertEqual(report.summary(data), dict(
            packages=8, installed=622843398, bytes=82868890, signed_catalog_checked=False,
            boots=['bios', 'uefi'], checked=26, plays=7))
        for shot in ('busy', 'play-again', 'reinstall'):
            picture = CYCLE.with_name(f'preview-{shot}-2026-12-29.png')
            self.assertEqual(hashlib.sha256(picture.read_bytes()).hexdigest(), data['captures'][shot])
        for defect in ('document', 'shortcut', 'saves', 'busy', 'previous', 'lock'):
            changed = copy.deepcopy(data)
            games = changed['games']
            if defect == 'busy':
                changed['captures']['busy'] = changed['captures']['reinstall']
            elif defect == 'previous':
                games['again']['events'][1]['before'] = '1.1'
            elif defect == 'lock':
                games['again']['events'][0]['active_lock'] = False
            else:
                games['final'][defect] = games['play']['saves']
            with self.subTest(defect=defect), self.assertRaises(RuntimeError):
                report.summary(changed)

    def test_published_editor_cycle_requires_the_independent_observers_and_actual_edits(self):
        data = report.read(LOCAL)
        expected = dict(edits=7, checks=26, refusals=7)
        self.assertEqual(report.summary(data)['local'], expected)
        for shot in ('review', 'x86', 'wizard', 'msi', 'resumed'):
            picture = LOCAL.with_name(f'preview-local-{shot}-2026-12-29.png')
            self.assertEqual(hashlib.sha256(picture.read_bytes()).hexdigest(), data['local']['captures'][shot])
        host = peak.validate(report.read(LOCAL.with_name(LOCAL.name.replace('-guest', ''))))
        host['checked_git'] = True
        with patch.object(peak, 'verify_blob') as verify:
            peak.attach_guest(host, LOCAL)
        for name, digest in data['local']['inputs'].items():
            verify.assert_any_call(host['commit'], name, digest)
        for defect in ('capture', 'edit', 'refusal', 'clipboard', 'installers', 'documents'):
            changed = copy.deepcopy(data)
            local = changed['local']
            if defect == 'capture':
                local['captures']['msi'] = local['captures']['review']
            elif defect == 'edit':
                local['events'][1]['edits'][2]['before'] = 'North'
            elif defect == 'refusal':
                local['events'][0]['refusals'].remove('manifest')
            elif defect == 'clipboard':
                local['events'][0]['checks']['private_clipboard'] = False
            elif defect == 'installers':
                local['build']['installers']['x64'] = local['build']['installers']['x86']
            else:
                changed['checks'].remove('documents')
            with self.subTest(defect=defect), self.assertRaises(RuntimeError):
                report.summary(changed)

    @unittest.skipUnless(shutil.which('gpgv'), 'gpgv needed to verify the archived release statement')
    def test_signed_statement_requires_the_right_issuer_and_signature(self):
        self.assertTrue(report.summary(self.data, verify_signature=True)['signed_catalog_checked'])
        altered = copy.deepcopy(self.data)
        altered['component']['signer'] = 'A' * 40
        with self.assertRaisesRegex(RuntimeError, 'signature'):
            report.summary(altered, verify_signature=True)
        changed = self.data['component']
        signature = 'release.tsv.sig'
        raw = bytearray(base64.b64decode(changed['public'][signature]))
        raw[-1] ^= 0x10
        changed['public'][signature] = base64.b64encode(raw).decode('ascii')
        changed['trust'][signature] = hashlib.sha256(raw).hexdigest()
        with self.assertRaisesRegex(RuntimeError, 'signature'):
            report.summary(self.data, verify_signature=True)

    def test_reject_incomplete_or_inconsistent_release_and_session(self):
        for path, replacement in (
            (('offline',), False),
            (('checks',), [s for s in self.data['checks'] if s != 'user-restored']),
            (('media', 'anchor'), self.data['media']['packages']),
            (('component', 'packages', 'wine', 'version'), '11.17-1'),
            (('component', 'packages', 'neko-windows', 'sha256'), '0' * 64),
            (('component', 'sources'), '0' * 64),
            (('component', 'trust', 'release.tsv'), '0' * 64),
            (('captures', 'menu'), self.data['captures']['install']),
            (('games', 'play', 'events', 0, 'active_lock'), False),
            (('games', 'resume', 'events', 1, 'private_session'), False),
            (('games', 'resume', 'events', 1, 'before'), '1.0'),
            (('games', 'resume', 'events', 2, 'profile'), self.data['games']['play']['events'][1]['profile']),
            (('games', 'after-removal', 'saves'), self.data['games']['play']['saves']),
            (('games', 'after-removal', 'document'), '0' * 64),
        ):
            with self.subTest(path=path):
                data = copy.deepcopy(self.data)
                target = data
                for field in path[:-1]:
                    target = target[field]
                target[path[-1]] = replacement
                with self.assertRaises(RuntimeError):
                    report.summary(data)


if __name__ == '__main__':
    unittest.main()
