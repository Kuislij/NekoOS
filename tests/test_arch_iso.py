"""ISO integrity, read-only launch and separation from persistent user disks."""
import hashlib
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('arch_iso', Path(__file__).resolve().parents[1] / 'tools/arch_iso.py')
iso = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iso)


class LiveManifestTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.directory = self.root / 'out/arch/iso'
        self.directory.mkdir(parents=True)
        for name in iso.NAMES:
            (self.directory / name).write_bytes(b'fixture\n')
        (self.directory / 'build-info.json').write_text(json.dumps({'format': 1, 'live_persistence': False}))
        (self.directory / 'boot-modes.txt').write_text(''.join(mode + '\n' for mode in iso.MODES))
        self.manifest()

    def manifest(self):
        (self.directory / 'SHA256SUMS').write_text(''.join(
            f'{hashlib.sha256((self.directory / name).read_bytes()).hexdigest()}  {name}\n' for name in iso.NAMES))

    def test_verified_manifest_and_unchanged_files(self):
        selected, metadata = iso.verify_iso(self.root)
        self.assertEqual(selected, self.directory / iso.NAMES[0])
        self.assertFalse(metadata['live_persistence'])

    def test_gpu_build_cannot_replace_the_regular_live(self):
        expected = self.artifact(profile='live-gpu')
        with self.assertRaisesRegex(RuntimeError, 'different Live profile'):
            iso.verify_iso(self.root)
        target = self.root / 'out/arch/iso-gpu'
        self.directory.rename(target)
        self.directory = target
        iso.verify_artifact(*expected, gpu=True)
        self.artifact()
        with self.assertRaisesRegex(RuntimeError, 'different Live profile'):
            iso.verify_iso(self.root, gpu=True)
        self.artifact(profile='custom')
        with self.assertRaisesRegex(RuntimeError, 'metadata'):
            iso.verify_bundle(self.directory)

    def artifact(self, **changes):
        image = b'\0' * 32768 + b'\x01CD001\x01'
        (self.directory / iso.NAMES[0]).write_bytes(image)
        info = dict(format=1, snapshot='2026/09/29', archiso='90-1', live_persistence=False, secure_boot=False,
                    source_dirty=False, git_commit='a' * 40, profile_sha256='b' * 64)
        (self.directory / 'build-info.json').write_text(json.dumps({**info, **changes}))
        (self.directory / 'archiso-version.txt').write_bytes(b'archiso 90-1\n')
        self.manifest()
        return hashlib.sha256(image).hexdigest(), info['git_commit'], self.root

    def test_artifact_must_be_the_booted_image_even_with_a_valid_manifest(self):
        expected = self.artifact()
        iso.verify_artifact(*expected)
        with iso.vm.file_lock(self.root / 'build/arch/.build.lock'):
            with self.assertRaisesRegex(RuntimeError, 'Another build'):
                iso.verify_artifact(*expected)
        with (self.directory / iso.NAMES[0]).open('ab') as stream:
            stream.write(b'a different build')
        self.manifest()
        iso.verify_iso(self.root)
        with self.assertRaisesRegex(RuntimeError, 'boot-tested'):
            iso.verify_artifact(*expected)

    def test_build_description_travels_with_the_verified_iso(self):
        expected = self.artifact()
        verified = iso.verify_bundle(self.directory)
        iso.validate_bundle(*verified)
        stamp = verified[2]['build-info.json']
        iso.verify_artifact(*expected, build_sha256=stamp)
        with self.assertRaisesRegex(RuntimeError, 'stamp'):
            iso.verify_artifact(*expected, build_sha256='0' * 64)
        (self.directory / 'build-info.json').write_text('{"format":1,"format":1,"live_persistence":false}')
        self.manifest()
        with self.assertRaisesRegex(RuntimeError, 'duplicate'):
            iso.verify_bundle(self.directory)

    def test_guest_info_rejects_malformed_and_persistent_versions(self):
        script = iso.ROOT / 'live/airootfs/usr/local/bin/neko-live-info'
        loader = importlib.machinery.SourceFileLoader('live_info_test', str(script))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        info = importlib.util.module_from_spec(spec)
        loader.exec_module(info)
        self.artifact()
        path = self.directory / 'build-info.json'
        data = info.parse(path.read_bytes())
        self.assertEqual(data['git_commit'], 'a' * 40)
        for update in (dict(git_commit='x' * 40), dict(format=True), dict(profile_sha256=''),
                       dict(source_dirty=1), dict(snapshot='2026/02/30'), dict(live_persistence=True),
                       dict(secure_boot=0), dict(archiso='90-1\n')):
            with self.subTest(update=update), self.assertRaises(ValueError):
                info.parse(json.dumps(dict(data, **update)))
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            info.parse('{"format": 1, "format": 1}')

    def test_published_bundle_must_match_the_windows_downloader(self):
        for defect in (dict(source_dirty=True), dict(source_dirty=0), dict(git_commit='c' * 40),
                       dict(profile_sha256='bad'), dict(snapshot=1), dict(secure_boot=True), dict(format=True),
                       dict(archiso='91-1')):
            with self.subTest(defect=defect), self.assertRaises(RuntimeError):
                iso.verify_artifact(*self.artifact(**defect))
        expected = self.artifact()
        extra = self.directory / 'stale.iso'
        extra.write_bytes(b'old')
        with self.assertRaisesRegex(RuntimeError, 'Unexpected files'):
            iso.verify_artifact(*expected)
        extra.unlink()
        (self.directory / iso.NAMES[0]).write_bytes(b'wrong format')
        self.manifest()
        with self.assertRaisesRegex(RuntimeError, '9660'):
            iso.verify_artifact(hashlib.sha256(b'wrong format').hexdigest(), *expected[1:])

    def test_modified_image_is_rejected(self):
        (self.directory / iso.NAMES[0]).write_bytes(b'corrupt')
        with self.assertRaisesRegex(RuntimeError, 'checksum'):
            iso.verify_iso(self.root)

    def test_duplicate_missing_and_traversal_entries_are_rejected(self):
        original = (self.directory / 'SHA256SUMS').read_text()
        for value in (original + original.splitlines()[0] + '\n', original.split('\n', 1)[1],
                      original.replace(iso.NAMES[0], '../outside.iso')):
            (self.directory / 'SHA256SUMS').write_text(value)
            with self.assertRaises(RuntimeError):
                iso.verify_iso(self.root)

    @unittest.skipUnless(sys.platform == 'linux', 'POSIX symlink fixture')
    def test_symlinked_image_and_output_ancestor_are_rejected(self):
        image = self.directory / iso.NAMES[0]
        image.rename(self.directory / 'real.iso')
        image.symlink_to('real.iso')
        with self.assertRaises(RuntimeError):
            iso.verify_iso(self.root)
        image.unlink()
        (self.directory / 'real.iso').rename(image)
        self.directory.rename(self.directory.parent / 'real')
        self.directory.symlink_to('real', target_is_directory=True)
        with self.assertRaises(RuntimeError):
            iso.verify_iso(self.root)

    def test_persistent_live_metadata_is_rejected_even_with_valid_hashes(self):
        (self.directory / 'build-info.json').write_text(json.dumps({'format': 1, 'live_persistence': True}))
        self.manifest()
        with self.assertRaisesRegex(RuntimeError, 'metadata'):
            iso.verify_iso(self.root)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux CLI')
    def test_no_build_missing_iso_never_calls_builder_or_qemu(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(iso, 'ROOT', Path(directory)), \
                patch.object(iso.os, 'geteuid', return_value=1000), patch.object(iso.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'missing'):
                iso.main(['run', '--no-build'])
            run.assert_not_called()


class LiveCommandTests(unittest.TestCase):
    def test_all_four_modes_use_readonly_iso_without_host_kernel_or_user_disk(self):
        for usb in (False, True):
            for uefi in (False, True):
                command = iso.qemu_command(Path('/fixture/live.iso'), headless=True, usb=usb,
                    firmware=(Path('/fixture/code.fd'), Path('/fixture/private.fd')) if uefi else None)
                drives = [command[index + 1] for index, value in enumerate(command) if value == '-drive']
                live = [value for value in drives if '/fixture/live.iso' in value]
                self.assertEqual(len(live), 1)
                self.assertIn('readonly=on', live[0])
                self.assertNotIn('-kernel', command)
                self.assertNotIn('-initrd', command)
                self.assertNotIn('-no-reboot', command)
                self.assertFalse(any('system.qcow2' in value or '/dev/sd' in value for value in command))
                self.assertEqual(any('usb-storage' in value for value in command), usb)

    def test_only_generated_probe_can_be_writable_and_tests_stop_unexpected_reboot(self):
        command = iso.qemu_command(Path('/fixture/live.iso'), probe=Path('/fixture/internal-probe.img'), test=True)
        self.assertIn('-no-reboot', command)
        drives = [command[index + 1] for index, value in enumerate(command) if value == '-drive']
        writable = [value for value in drives if 'readonly=on' not in value]
        self.assertEqual(writable, ['file=/fixture/internal-probe.img,format=raw,if=virtio'])


if __name__ == '__main__':
    unittest.main()
