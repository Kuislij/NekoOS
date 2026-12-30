"""The explicit build shortcut must verify the image without touching generations or HOME."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_reuse as reuse


class ReuseTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        for file in ('arch/sources.sh', 'scripts/arch-profile.sh', 'scripts/arch-build-root.sh', 'tools/arch_snapshot.py'):
            (self.root / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / file, self.root / file)
        self.images = self.root / 'out/arch/images'
        self.images.mkdir(parents=True)
        for name in reuse.vm.IMAGE_NAMES:
            (self.images / name).write_bytes(name.encode())
        self.snapshot = reuse.profile(self.root)
        (self.images / 'snapshot.txt').write_bytes(self.snapshot)
        (self.images / 'boot-mode.txt').write_bytes(b'grub\n')
        self.signatures()

    def signatures(self):
        lines = [hashlib.sha256((self.images / n).read_bytes()).hexdigest() + '  ' + n + '\n'
                 for n in reuse.vm.IMAGE_NAMES]
        (self.images / 'SHA256SUMS').write_text(''.join(lines))

    def test_existing_template_and_shared_base_are_untouched(self):
        folder = self.images.parent / 'disks'
        folder.mkdir()
        (folder / 'base.img').hardlink_to(self.images / 'system-template.img')
        (folder / 'home.img').write_bytes(b'user')
        before = {p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                  for p in [*folder.iterdir(), *self.images.iterdir()]}
        self.assertEqual(reuse.inspect(self.root), 'verified')
        self.assertEqual(before, {p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in before})

    def test_local_python_bytecode_is_not_a_guest_input(self):
        overlay = self.root / 'arch/airootfs'
        cache = overlay / '__pycache__'
        cache.mkdir(parents=True, exist_ok=True)
        (cache / 'helper.cpython-314.pyc').write_bytes(b'host-private-path')
        (overlay / 'helper.pyo').write_bytes(b'local-optimization')
        self.assertEqual(reuse.inspect(self.root), 'verified')
        (overlay / 'helper.py').write_bytes(b'new-source')
        self.assertEqual(reuse.inspect(self.root), 'stale')

    def test_every_profile_input_including_symlinks_invalidates_reuse(self):
        for file in ('arch/new settings.conf', 'scripts/arch-build-root.sh', 'tools/arch_snapshot.py'):
            path = self.root / file
            old = path.read_bytes() if path.exists() else None
            path.write_bytes(b'changed')
            self.assertEqual(reuse.inspect(self.root), 'stale')
            if old is None:
                path.unlink()
            else:
                path.write_bytes(old)
        (self.root / 'arch/link').symlink_to('missing')
        self.assertEqual(reuse.inspect(self.root), 'stale')
        (self.root / 'arch/link').unlink()
        (self.images / 'boot-mode.txt').write_bytes(b'direct\n')
        self.signatures()
        self.assertEqual(reuse.inspect(self.root), 'direct')
        self.images.rename(self.images.with_name('saved'))
        self.assertEqual(reuse.inspect(self.root), 'missing')
        self.assertFalse(self.images.exists())

    def test_graphics_probe_invalidation_and_dangling_link(self):
        helper = self.root / 'build/arch/graphics-probe'
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_bytes(b'old probe')
        self.assertEqual(reuse.inspect(self.root), 'stale')
        (self.images / 'snapshot.txt').write_bytes(reuse.profile(self.root))
        self.signatures()
        self.assertEqual(reuse.inspect(self.root), 'verified')
        helper.write_bytes(b'new probe')
        self.assertEqual(reuse.inspect(self.root), 'stale')
        helper.unlink()
        helper.symlink_to('missing')
        with self.assertRaises(subprocess.CalledProcessError):
            reuse.inspect(self.root)

    def test_never_silently_rebuild_on_checksum_mismatch_or_busy_lock(self):
        with reuse.vm.file_lock(self.root / 'build/arch/.build.lock'):
            with self.assertRaisesRegex(RuntimeError, 'Another build'):
                reuse.inspect(self.root)
        with patch.object(reuse, 'profile', side_effect=[self.snapshot, b'changed during read']):
            with self.assertRaisesRegex(RuntimeError, 'changed while'):
                reuse.inspect(self.root)
        path = self.images / 'system-template.img'
        path.write_bytes(b'bad')
        with self.assertRaisesRegex(RuntimeError, 'checksum'):
            reuse.inspect(self.root)
        self.assertEqual(path.read_bytes(), b'bad')
        path.unlink()
        path.symlink_to('packages.lock')
        with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
            reuse.inspect(self.root)
        path.unlink()
        with self.assertRaisesRegex(RuntimeError, 'Missing file'):
            reuse.inspect(self.root)
