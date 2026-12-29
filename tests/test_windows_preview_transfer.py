"""Check the transfer observer against both releases' verified launch records."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_preview_transfer as testbed

BASE = ROOT / 'docs/validation/space-test-windows-preview-upgrade-pair4-2026-12-29-guest.json'
# Observed folder hashes from the packaged planner on the two original profiles.
SAVE_TREES = {'x86': 'b0c8a9e3381437ab55cd296e0685ce76da6f06dde6b449864d0e77a090e99ed4',
              'x64': '28b98b5a810fd7e813a9e2cb3eb1ce8fcbe013865330ffc7e18450d7b717d669'}


def example():
    # Build synthetic transfer data to test failure detection without a VM.
    proof = testbed.report.read(BASE)
    after = deepcopy(proof['records']['candidate']['observations']['resume'])
    before = deepcopy(after['before'])
    rows = {}
    for arch, profile in before['profiles'].items():
        old = profile['profile']
        new = 'b' * 64 if arch == 'x86' else old
        size = len(('Lantern 1.0\n' + testbed.preview.game.SEASONS[arch] + '\n1 2\n').encode())
        rows[arch] = dict(old=old, new=new, save=SAVE_TREES[arch], binary=profile['binary'], plan='2' * 64,
                          tree='3' * 64, bytes=size, replay='blocked',
                          action='portable-save' if arch == 'x86' else 'installed-record')
        for side in ('before', 'after'):
            after[side]['profiles'][arch]['profile'] = new
        for event in after['games']['events']:
            if event['arch'] == arch:
                event['profile'] = new
    return dict(reference=proof['reference'], games=proof['records']['baseline']['games'], resumed=after,
                transfer=dict(original=before, profiles=rows, checks=testbed.CONTROLS.copy()))


class Transfer(unittest.TestCase):
    def test_recorded_transfer_and_retained_source(self):
        data = testbed.report.read(BASE.with_name('preview-transfer-2026-12-29.json'))
        self.assertEqual(testbed.verify(data), dict(boots=3, launches=5, profiles=2, controls=11,
                                                   checks=15, signatures_checked=False))
        for name in ('play-portable', 'play-menu'):
            image = BASE.with_name(f'preview-transfer-{name}-2026-12-29.png')
            self.assertEqual(data['captures'][name], testbed.vm.sha256_file(image))
        for key in ('retained', 'before', 'after', 'new'):
            bad = deepcopy(data)
            bad['disks'][key] = bad['disks']['copied']
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                testbed.verify(bad)
        bad = deepcopy(data)
        bad['captures']['play-menu'] = bad['captures']['play-portable']
        with self.assertRaises(RuntimeError):
            testbed.verify(bad)

    def test_accounted_change_only(self):
        data = example()
        testbed.verified_profiles(data)
        for path, replacement in [
            (('transfer', 'checks'), testbed.CONTROLS[:-1]),
            (('transfer', 'profiles', 'x86', 'new'), data['transfer']['profiles']['x86']['old']),
            (('transfer', 'profiles', 'x64', 'new'), 'a' * 64),
            (('transfer', 'profiles', 'x64', 'replay'), 'accepted'),
            (('transfer', 'profiles', 'x86', 'save'), '0' * 64),
            (('transfer', 'profiles', 'x64', 'save'), testbed.preview.save_digest('x64', '1.2')),
            (('transfer', 'original', 'profiles', 'x86', 'save'), SAVE_TREES['x86']),
            (('transfer', 'profiles', 'x64', 'bytes'), 0),
            (('resumed', 'before', 'profiles', 'x86', 'denied'), []),
            (('resumed', 'after', 'handlers'), '1' * 64),
            (('resumed', 'games', 'events', 1, 'profile'), '1' * 64),
            (('resumed', 'games', 'events', 2, 'before'), '1.0'),
        ]:
            changed = deepcopy(data)
            item = changed
            for field in path[:-1]:
                item = item[field]
            item[path[-1]] = replacement
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                testbed.verified_profiles(changed)

    def test_shell_sequences_and_tools(self):
        for command in [testbed.HELPER, testbed.DUPLICATE, testbed.TRANSFER,
                        testbed.PREPARED, testbed.VOLUME]:
            subprocess.run(['bash', '-n'], input=testbed.vm.GUEST_HELPERS + command,
                           check=True, text=True, timeout=15)
        self.assertIn('compat/windows/transfer/transfer.rs', testbed.sources())
        self.assertIn('tools/arch_preview_transfer_guest.py', testbed.sources())


if __name__ == '__main__':
    unittest.main()
