"""Verify the offline graphics catalogue invariants without a network or root."""
import base64
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_graphics_audit as audit


class GraphicsAudit(unittest.TestCase):
    def test_exact_pins_and_driver(self):
        value = json.loads((audit.OUT / 'catalog.json').read_text())
        self.assertEqual(value['module']['kernel'], audit.KERNEL)
        self.assertEqual(value['module']['driver'], audit.VERSION)
        self.assertEqual(set(value['base']), set(audit.BASE))
        self.assertEqual(set(value['packages']), audit.EXPECTED)
        pins = (audit.ROOT / 'arch/sources.sh').read_text().splitlines()
        for repo, sha in value['repositories'].items():
            self.assertIn(f'ARCH_{repo.upper()}_SHA256={sha}', pins)
        self.assertIn('ARCH_REPOSITORY_SNAPSHOT=' + value['snapshot'], pins)
        for name, pack in value['packages'].items():
            self.assertRegex(pack['signer'], r'^[A-F0-9]{40}$')
            self.assertRegex(pack['signature_sha256'], r'^[a-f0-9]{64}$')
            self.assertRegex(pack['sha256'], r'^[a-f0-9]{64}$')
            self.assertGreater(pack['installed'], 0)
            if name in ('nvidia-open', 'nvidia-utils'):
                self.assertEqual(pack['version'].split('-')[0], audit.VERSION)
            if name.startswith('vulkan-'):
                self.assertEqual(value['base']['mesa'], pack['version'])

    def test_match_generation_and_oem(self):
        ids = (audit.OUT / 'nvidia.ids').read_bytes()
        self.assertEqual(audit.digest(ids), json.loads((audit.OUT / 'catalog.json').read_text())['ids_sha256'])
        rows = ids.decode().splitlines()
        self.assertEqual([row[:4] for row in rows], sorted(set(row[:4] for row in rows)))
        for row in rows:
            self.assertRegex(row, r'^[a-f0-9]{4} [A-Z]{2} (470|580|615) (\*|[0-9a-f]{8}(,[0-9a-f]{8})*)$')
        for row in ('0fd2 GK 470 *', '1b80 GP 580 *', '1f02 TU 615 *', '25a2 GA 615 *',
                    '2684 AD 615 *', '2b85 GB 615 *', '1eb8 TU 615 10de12a2'):
            self.assertIn(row, rows)

    def test_incomplete_or_uncertain_trust_blocks_publication(self):
        signer = 'D' * 40
        status = (f'[GNUPG:] GOODSIG x name\n[GNUPG:] VALIDSIG {signer} date 1 0 4 0 22 10 00 {signer}\n'
                  '[GNUPG:] TRUST_FULLY 0 pgp\n')
        self.assertEqual(audit.trusted_signer(status), signer)
        for bad in [status * 2, status.replace('GOODSIG', 'BADSIG'), status.replace('FULLY', 'MARGINAL'),
                    status.replace('VALIDSIG', 'NEWSIG'), status + '[GNUPG:] EXPKEYSIG x\n',
                    status + '[GNUPG:] REVKEYSIG x\n', status + '[GNUPG:] FAILURE verify 1\n', '']:
            with self.assertRaises(RuntimeError):
                audit.trusted_signer(bad)

    def test_exact_dependency_set_and_metadata(self):
        sig = base64.b64encode(b'a' * 119).decode()
        entries = [f'{n}|10|1.0|core|{"a" * 64}|{n}-1.0-x86_64.pkg.tar.zst|{sig}'
                   for n in sorted(audit.EXPECTED)]
        self.assertEqual(set(audit.package_index('\n'.join(entries))), audit.EXPECTED)
        for broken in [entries[:-1], [*entries, entries[0]], [entries[0].replace('core', 'other'), *entries[1:]],
                       [entries[0].replace(sig, ''), *entries[1:]], [entries[0].replace('|10|', '|0|'), *entries[1:]]]:
            with self.assertRaises(RuntimeError):
                audit.package_index('\n'.join(broken))


if __name__ == '__main__':
    unittest.main()
