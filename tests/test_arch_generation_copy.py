from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure_generation_copy as copy


class Copies(unittest.TestCase):
    def test_recorded_alternating_copies(self):
        data = json.loads((copy.ROOT / 'docs/validation/generation-copy-2026-12-29.json').read_bytes())
        medians = copy.verify(data)
        self.assertEqual(medians['plain']['allocated_bytes'], 3308654592)
        self.assertEqual(medians['zstd']['allocated_bytes'], 1223876608)
        self.assertEqual(medians['zstd']['copy_ms'] - medians['plain']['copy_ms'], 25124)
        self.assertEqual(data['windows_delta']['vhdx_allocated_bytes'], 0)
        with patch.object(copy, 'verify_blob', side_effect=ValueError('bad input')) as check:
            with self.assertRaisesRegex(ValueError, 'bad input'):
                copy.verify(data, check_sources=True)
            check.assert_called_once_with(data['commit'], copy.FILES[0], data['sources'][copy.FILES[0]])
        data['schema'] = True
        with self.assertRaises(RuntimeError):
            copy.verify(data)

    @unittest.skipUnless(shutil.which('qemu-img'), 'qemu-img required')
    def test_compressed_copy_exposes_identical_bytes_and_has_no_parent(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            raw = folder / 'raw'
            raw.write_bytes((b'x' * 65536 + b'\0' * 65536) * 32)
            source, compact, plain = [folder / f'{label}.qcow2' for label in ('source', 'compact', 'plain')]
            copy.update.clone(raw, source, 'raw')
            copy.update.clone(source, plain)
            copy.verify_disk(source, plain)
            copy.update.clone(source, compact, compact=True)
            data = copy.verify_disk(source, compact)
            self.assertEqual(data['format-specific']['data']['compression-type'], 'zstd')
            self.assertEqual(data['virtual-size'], raw.stat().st_size)
            self.assertFalse(data.get('backing-filename'))
            self.assertEqual(copy.update.copy_evidence(plain, False)['compressed_logical_bytes'], 0)
            self.assertEqual(copy.update.copy_evidence(compact, True)['compressed_logical_bytes'], 32 * 65536)
            with self.assertRaisesRegex(RuntimeError, 'format'):
                copy.update.copy_evidence(plain, True)
            with self.assertRaisesRegex(RuntimeError, 'format'):
                copy.update.copy_evidence(compact, False)
            self.assertLess(copy.disk_stats(compact)[0], copy.disk_stats(plain)[0])
            self.assertEqual(compact.stat().st_mode & 0o777, 0o600)
            latest = copy.vm.sha256_file(compact)
            with self.assertRaises(RuntimeError):
                copy.update.clone(source, compact, compact=True)
            self.assertEqual(copy.vm.sha256_file(compact), latest)
            with raw.open('r+b') as out:
                out.write(b'different')
            with self.assertRaises(subprocess.CalledProcessError):
                copy.verify_disk(raw, compact, 'raw')

    def test_reject_incomplete_or_mislabelled_trials(self):
        sha = '1' * 64
        data = dict(schema=1, suite='generation-copies-1', commit='a' * 40, source_dirty=False, result='passed',
                    network='none', before=sha, after=sha, seed=sha, seed_after=sha, template=sha, virtual_bytes=4096,
                    sources=dict.fromkeys(copy.FILES, sha), trials=[])
        for index, (mode, compact) in enumerate(copy.ORDER):
            data['trials'].append(dict(boot=mode, compact=compact, method='zstd' if compact else 'plain',
                                       verified=True, shutdown_clean=True, writable=True, virtual_bytes=4096,
                                       serial_sha256=f'{index:064x}', **dict.fromkeys(copy.METRICS, 512)))
        self.assertEqual(copy.verify(data)['zstd']['allocated_bytes'], 512)
        for key in ('after', 'seed_after', 'template'):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                copy.verify(dict(data, **{key: '2' * 64}))
        for key, bad in [('method', 'zstd'), ('compact', 0), ('boot', 'uefi'), ('allocated_bytes', True),
                         ('copy_ms', -1), ('verified', False), ('shutdown_clean', False),
                         ('serial_sha256', data['trials'][1]['serial_sha256'])]:
            changed = deepcopy(data)
            changed['trials'][0][key] = bad
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                copy.verify(changed)


if __name__ == '__main__':
    unittest.main()
