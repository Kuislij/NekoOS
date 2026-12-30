"""Check image integrity and preservation of an installed Arch VM."""

import hashlib
import errno
import io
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
    'arch_vm', Path(__file__).resolve().parents[1] / 'tools/arch_vm.py')
arch_vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(arch_vm)


@unittest.skipUnless(sys.platform == 'linux', 'requires Linux image checks')
class ImageReadCache(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.image = Path(work.name) / 'template.img'
        with self.image.open('xb') as stream:
            stream.write(b'image header')
            stream.seek(8 * 1024**2 + 198)
            stream.write(b'last')
        self.digest = hashlib.sha256(self.image.read_bytes()).hexdigest()

    @patch.object(arch_vm, '_IMAGE_CACHE_LIMIT', 8 * 1024**2)
    @patch.object(arch_vm, '_ADVICE_INTERVAL', 4 * 1024**2)
    def test_only_completed_ranges_of_a_private_image_are_hinted(self):
        block = 4 * 1024**2
        with patch.object(os, 'posix_fadvise') as advise:
            self.assertEqual(arch_vm.sha256_file(self.image), self.digest)
            self.assertEqual([call.args[1:] for call in advise.call_args_list],
                             [(0, block, os.POSIX_FADV_DONTNEED), (block, block, os.POSIX_FADV_DONTNEED),
                              (2 * block, 202, os.POSIX_FADV_DONTNEED)])

    @patch.object(arch_vm, '_IMAGE_CACHE_LIMIT', 1)
    @patch.object(arch_vm, '_ADVICE_INTERVAL', 4 * 1024**2)
    def test_unsupported_advice_does_not_skip_the_tail_or_change_the_digest(self):
        with patch.object(os, 'posix_fadvise', side_effect=OSError(errno.EINVAL, 'unavailable')) as advise:
            self.assertEqual(arch_vm.sha256_file(self.image), self.digest)
            advise.assert_called_once()
            with self.image.open('r+b') as stream:
                stream.seek(-1, os.SEEK_END)
                stream.write(b'!')
            self.assertNotEqual(arch_vm.sha256_file(self.image), self.digest)

    def test_skip_small_unrelated_or_shared_files(self):
        with patch.object(os, 'posix_fadvise') as advise:
            self.assertEqual(arch_vm.sha256_file(self.image), self.digest)
            with patch.object(arch_vm, '_IMAGE_CACHE_LIMIT', 1):
                other = self.image.with_suffix('.txt')
                self.image.rename(other)
                self.assertEqual(arch_vm.sha256_file(other), self.digest)
                os.link(other, self.image)
                self.assertEqual(arch_vm.sha256_file(self.image), self.digest)
                with self.assertRaises(RuntimeError):
                    link = self.image.with_name('link.img')
                    link.symlink_to(self.image)
                    arch_vm.sha256_file(link)
            advise.assert_not_called()


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('qemu-img'),
                     'requires Linux and qemu-img')
class ArchVMTests(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory(prefix='neko-arch-guards-')
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.images = self.root / 'out/arch/images'
        self.images.mkdir(parents=True)
        for name in arch_vm.IMAGE_NAMES:
            (self.images / name).write_bytes(('artifact ' + name).encode())
        (self.images / 'system-template.img').write_bytes(b'original base' + bytes(1024 * 1024))
        (self.images / 'boot-mode.txt').write_bytes(b'grub\n')
        self.write_manifest()

    def write_manifest(self):
        (self.images / 'SHA256SUMS').write_text(''.join(
            hashlib.sha256((self.images / name).read_bytes()).hexdigest() + '  ' + name + '\n'
            for name in arch_vm.IMAGE_NAMES))

    def test_corrupted_kernel_is_refused_before_disk_creation(self):
        (self.images / 'vmlinuz-linux').write_bytes(b'corrupt')
        with self.assertRaisesRegex(RuntimeError, 'checksum verification failed'):
            arch_vm.verify_images(self.root)
        self.assertFalse((self.root / 'out/arch/disks').exists())

    def test_incomplete_duplicate_and_traversal_manifests_are_refused(self):
        manifest = self.images / 'SHA256SUMS'
        original = manifest.read_text()
        invalid = ((''.join(original.splitlines(keepends=True)[1:]), 'incomplete'),
                   (original + original.splitlines(keepends=True)[0], 'repeats'),
                   (original + '0' * 64 + '  ../outside.img\n', 'unsafe entry'))
        for content, reason in invalid:
            with self.subTest(reason=reason):
                manifest.write_text(content)
                with self.assertRaisesRegex(RuntimeError, reason):
                    arch_vm.verify_images(self.root)

    def test_symlinked_image_and_output_directory_are_refused(self):
        kernel = self.images / 'vmlinuz-linux'
        outside = self.root / 'external-kernel'
        kernel.rename(outside)
        kernel.symlink_to(outside)
        with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
            arch_vm.verify_images(self.root)
        kernel.unlink()
        outside.rename(kernel)
        real_images = self.images.with_name('external-images')
        self.images.rename(real_images)
        self.images.symlink_to(real_images, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, 'Unsafe directory'):
            arch_vm.verify_images(self.root)

    def test_rebuild_keeps_existing_disk_and_its_original_base(self):
        installed = arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        disk, mode, _, _ = installed
        metadata = disk.with_name('system.json')
        old_metadata = metadata.read_bytes()
        old_disk = disk.read_bytes()
        record = json.loads(old_metadata)
        old_base = disk.parent / f'base-{record["base"]}.img'
        old_content = old_base.read_bytes()
        source = self.images / 'system-template.img'
        replacement = source.with_name('.replacement')
        replacement.write_bytes(b'new base' + bytes(1024 * 1024))
        replacement.replace(source)
        self.write_manifest()
        reloaded = arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        self.assertEqual(reloaded, installed)
        self.assertEqual(mode, 'grub')
        self.assertEqual(disk.read_bytes(), old_disk)
        self.assertEqual(metadata.read_bytes(), old_metadata)
        self.assertEqual(old_base.read_bytes(), old_content)
        self.assertNotEqual(old_base.read_bytes(), source.read_bytes())

    def test_invalid_saved_metadata_preserves_disk(self):
        disk, _, _, _ = arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        original = disk.read_bytes()
        disk.with_name('system.json').write_text('{"version":1,"base":"../outside","mode":"grub"}')
        with self.assertRaisesRegex(RuntimeError, 'Invalid persistent VM metadata'):
            arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        self.assertEqual(disk.read_bytes(), original)

    def test_interrupted_creation_retries_before_and_after_disk_publication(self):
        for mode in ('grub', 'direct'):
            (self.images / 'boot-mode.txt').write_text(mode + '\n')
            self.write_manifest()
            verified = arch_vm.verify_images(self.root)
            for fail_at in ('system.creating.json', 'system.qcow2', 'system.json'):
                with self.subTest(mode=mode, fail_at=fail_at), tempfile.TemporaryDirectory(
                        dir=self.root) as name:
                    work = Path(name)
                    publish = arch_vm.publish_new

                    def interrupt(source, destination):
                        if destination.name == fail_at:
                            raise OSError(errno.ENOSPC, 'simulated full volume')
                        return publish(source, destination)

                    with patch.object(arch_vm, 'publish_new', interrupt):
                        with self.assertRaises(OSError) as exc:
                            arch_vm.prepare_persistent(work, verified)
                    self.assertEqual(exc.exception.errno, errno.ENOSPC)
                    directory = work / 'out/arch/disks'
                    disk = directory / 'system.qcow2'
                    journal = directory / 'system.creating.json'
                    self.assertEqual(disk.exists(), fail_at == 'system.json')
                    self.assertFalse((directory / 'system.json').exists())
                    self.assertEqual(journal.exists(), fail_at != 'system.creating.json')
                    previous = disk.stat().st_ino if disk.exists() else None
                    result = arch_vm.prepare_persistent(work, verified if not journal.exists() else None)
                    self.assertEqual(result[:2], (disk, mode))
                    if previous is not None:
                        self.assertEqual(disk.stat().st_ino, previous)
                    self.assertEqual(all(result[2:]), mode == 'direct')
                    self.assertFalse(journal.exists())
                    self.assertFalse(list(directory.glob('.system-new-*')))
                    self.assertEqual(arch_vm.prepare_persistent(work, None), result)

    def test_json_write_failure_leaves_no_orphan_and_user_writes_survive_retry(self):
        verified = arch_vm.verify_images(self.root)
        with patch.object(json, 'dump', side_effect=OSError(errno.ENOSPC, 'disk full')):
            with self.assertRaises(OSError):
                arch_vm.prepare_persistent(self.root, verified)
        directory = self.root / 'out/arch/disks'
        self.assertFalse((directory / 'system.qcow2').exists())
        self.assertFalse((directory / 'system.json').exists())
        disk = arch_vm.prepare_persistent(self.root, verified)[0]
        subprocess.run(['qemu-io', '-f', 'qcow2', '-c', 'write -P 0xca 0 512',
                        str(disk)], check=True, stdout=subprocess.DEVNULL)
        before = disk.read_bytes()
        self.assertEqual(arch_vm.prepare_persistent(self.root, None)[0], disk)
        self.assertEqual(disk.read_bytes(), before)
        (directory / 'system.json').unlink()
        with self.assertRaisesRegex(RuntimeError, 'unrecognized|incomplete'):
            arch_vm.prepare_persistent(self.root, verified)
        self.assertEqual(disk.read_bytes(), before)

    def test_recovery_rejects_an_unknown_base_or_changed_uncommitted_disk(self):
        verified = arch_vm.verify_images(self.root)
        publish = arch_vm.publish_new

        def interrupt(source, destination):
            if destination.name == 'system.json':
                raise OSError('simulated interruption')
            publish(source, destination)

        with patch.object(arch_vm, 'publish_new', interrupt), self.assertRaises(OSError):
            arch_vm.prepare_persistent(self.root, verified)
        directory = self.root / 'out/arch/disks'
        disk = directory / 'system.qcow2'
        journal = directory / 'system.creating.json'
        original = journal.read_bytes()
        record = json.loads(original)
        record['record']['base'] = '1' * 64
        journal.write_text(json.dumps(record))
        with self.assertRaisesRegex(RuntimeError, 'Missing file'):
            arch_vm.prepare_persistent(self.root, verified)
        journal.write_bytes(original)
        with disk.open('ab') as stream:
            stream.write(b'unexpected user data')
        before = disk.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            arch_vm.prepare_persistent(self.root, verified)
        self.assertEqual(disk.read_bytes(), before)
        self.assertEqual(journal.read_bytes(), original)
        self.assertFalse((directory / 'system.json').exists())

    def test_publish_never_replaces_a_concurrent_destination(self):
        staged, wanted = self.root / 'new', self.root / 'owned'
        staged.write_bytes(b'new')
        wanted.write_bytes(b'personal')
        with self.assertRaises(FileExistsError):
            arch_vm.publish_new(staged, wanted)
        self.assertEqual(wanted.read_bytes(), b'personal')
        self.assertTrue(staged.exists())

    def test_changed_saved_base_is_refused_and_disk_is_preserved(self):
        disk, _, _, _ = arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        original = disk.read_bytes()
        record = json.loads(disk.with_name('system.json').read_text())
        base = disk.parent / f'base-{record["base"]}.img'
        base.chmod(0o644)
        base.write_bytes(b'changed saved base')
        with self.assertRaisesRegex(RuntimeError, 'checksum failed'):
            arch_vm.prepare_persistent(self.root, (self.images, {}, 'grub'))
        self.assertEqual(disk.read_bytes(), original)

    def test_shared_vm_lock_excludes_builder(self):
        lock = self.root / 'build/arch/.build.lock'
        with arch_vm.file_lock(lock, shared=True):
            with arch_vm.file_lock(lock, shared=True):
                with self.assertRaisesRegex(RuntimeError, 'Another build or VM'):
                    with arch_vm.file_lock(lock):
                        self.fail('An exclusive builder lock entered while VMs held the image')

    def test_direct_disk_keeps_its_saved_kernel_when_new_image_becomes_grub(self):
        (self.images / 'boot-mode.txt').write_bytes(b'direct\n')
        self.write_manifest()
        installed = arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        disk, mode, kernel, initramfs = installed
        self.assertEqual(mode, 'direct')
        saved_kernel, saved_initramfs = kernel.read_bytes(), initramfs.read_bytes()
        for name in ('system-template.img', 'vmlinuz-linux', 'initramfs-linux.img', 'boot-mode.txt'):
            replacement = self.images / ('.new-' + name)
            replacement.write_bytes(b'grub\n' if name == 'boot-mode.txt' else b'new artifact ' + name.encode())
            replacement.replace(self.images / name)
        self.write_manifest()
        self.assertEqual(arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root)), installed)
        self.assertEqual(kernel.read_bytes(), saved_kernel)
        self.assertEqual(initramfs.read_bytes(), saved_initramfs)
        command = arch_vm.qemu_command(disk, mode, kernel, initramfs, headless=True)
        self.assertEqual(command[command.index('-kernel') + 1], str(kernel))

    def test_changed_qcow_backing_is_refused_without_repairing_user_disk(self):
        disk, _, _, _ = arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        external = self.root / 'unexpected-base.img'
        external.write_bytes(bytes(1024 * 1024))
        subprocess.run(['qemu-img', 'rebase', '-u', '-f', 'qcow2', '-F', 'raw',
                        '-b', str(external), str(disk)], check=True)
        changed_disk = disk.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'unexpected backing file'):
            arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        self.assertEqual(disk.read_bytes(), changed_disk)

    def test_new_profile_keeps_the_ordinary_vm_and_uses_a_relative_base(self):
        ordinary, *_ = arch_vm.prepare_persistent(self.root, arch_vm.verify_images(self.root))
        original = ordinary.read_bytes()
        arch_vm.create_profile(self.root, 'sound-check', True)
        disk, mode, _, _ = arch_vm.prepare_persistent(self.root, profile='sound-check')
        self.assertEqual(mode, 'grub')
        info = arch_vm.qcow_info(disk)
        self.assertEqual(Path(info['full-backing-filename']).parent, disk.parent)
        self.assertEqual(Path(info['full-backing-filename']).name, info['backing-filename'])
        self.assertTrue(os.path.samefile(info['full-backing-filename'], self.images / 'system-template.img'))
        self.assertFalse(os.path.samefile(disk, ordinary))
        before = disk.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'already exists'):
            arch_vm.create_profile(self.root, 'sound-check', True)
        self.assertEqual(ordinary.read_bytes(), original)
        self.assertEqual(disk.read_bytes(), before)
        self.assertFalse((disk.parent / 'system.creating.json').exists())

    def test_new_profile_failure_does_not_publish_a_partial_disk_or_replace_an_existing_folder(self):
        parent = self.root / 'out/arch/profiles'
        with patch.object(arch_vm, 'create_qcow', side_effect=OSError('full volume')):
            with self.assertRaisesRegex(OSError, 'full volume'):
                arch_vm.create_profile(self.root, 'fresh')
        self.assertEqual(list(parent.iterdir()), [])
        (parent / 'fresh').mkdir()
        with self.assertRaisesRegex(RuntimeError, 'already exists'):
            arch_vm.create_profile(self.root, 'fresh')
        (parent / 'link').symlink_to(parent / 'fresh', target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, 'already exists'):
            arch_vm.create_profile(self.root, 'link')
        self.assertEqual(list((parent / 'fresh').iterdir()), [])
        for invalid in (None, '', '..', 'a/b', '../disks', '-bad', 'A', 'a' * 49):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                arch_vm.create_profile(self.root, invalid)

    def test_new_profile_cli_never_runs_the_ordinary_disk_or_creates_on_a_typo(self):
        if os.geteuid() == 0:
            self.skipTest('CLI runs as a regular user')
        with patch.object(arch_vm, 'ROOT', self.root), \
                patch.object(arch_vm.shutil, 'which', return_value='/fake/tool'), \
                patch.object(arch_vm, 'run_vm') as launch:
            arch_vm.main(['run', '--new-profile', 'a1', '--offline', '--headless', '--cpus', '4'])
            with self.assertRaisesRegex(RuntimeError, 'already exists'):
                arch_vm.main(['run', '--new-profile', 'a1', '--headless'])
            with self.assertRaises(RuntimeError):
                arch_vm.main(['run', '--profile', 'a2', '--headless'])
            arch_vm.main(['run', '--profile', 'a1', '--offline', '--headless'])
            self.assertEqual(launch.call_count, 2)
            for entry, cpus in zip(launch.call_args_list, ('4', '2'), strict=True):
                cmd = entry.args[0]
                self.assertEqual(cmd[cmd.index('-smp') + 1], cpus)
                self.assertIn('profiles/a1/system.qcow2', cmd[cmd.index('-drive') + 1])
                self.assertEqual(cmd[cmd.index('-nic') + 1], 'none')
        self.assertFalse((self.root / 'out/arch/disks').exists())
        self.assertFalse((self.root / 'out/arch/profiles/a2').exists())

    def test_no_build_missing_images_never_invokes_a_builder_or_qemu(self):
        if os.geteuid() == 0:
            self.skipTest('CLI runs as a regular user')
        self.images.rename(self.images.with_name('saved-images'))
        with patch.object(arch_vm, 'ROOT', self.root), \
                patch.object(arch_vm.shutil, 'which', return_value='/fake/tool'), \
                patch.object(arch_vm.subprocess, 'run') as launch:
            with self.assertRaisesRegex(RuntimeError, 'images are missing'):
                arch_vm.main(['run', '--no-build', '--headless'])
        launch.assert_not_called()


class ArchVMCommandTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('pwsh'), 'Requires PowerShell')
    def test_windows_run_cpu_arguments_do_not_persist_or_reach_other_modes(self):
        test = Path(__file__).with_name('Test-NekoRun.ps1')
        result = subprocess.run(['pwsh', '-NoProfile', '-File', str(test)], check=True,
                                capture_output=True, timeout=30, text=True)
        self.assertIn('NEKO_RUN_CPUS_PASSED', result.stdout)

    def test_video_cpu_choice_is_bounded_and_changes_only_smp(self):
        opts = dict(disk=Path('/tmp/test.qcow2'), mode='grub', headless=True,
                    firmware=(Path('code.fd'), Path('vars.fd')), offline=True)
        default = arch_vm.qemu_command(**opts)
        index = default.index('-smp') + 1
        self.assertEqual(default[index], '2')
        faster = arch_vm.qemu_command(**opts, cpus=4)
        self.assertEqual(faster, [*default[:index], '4', *default[index + 1:]])
        for invalid in (False, 4.0, 0, '4', '2,sockets=3', 256):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                arch_vm.qemu_command(**opts, cpus=invalid)

    def test_long_qa_socket_keeps_the_same_endpoint_without_truncating_it(self):
        project = Path('/home/neko/src/NekoOS/build/isolated-project')
        nested = project / 'build/ma-abcdefgh/out/arch/managed/managed-boot-abcdefgh/qmp.sock'
        with patch.object(Path, 'cwd', return_value=project):
            name = arch_vm.unix_socket(nested)
            self.assertLess(len(os.fsencode(name)), 108)
            self.assertEqual(project / name, nested)
            cmd = arch_vm.qemu_command(Path('/tmp/test.qcow2'), 'grub', qmp_path=nested)
            self.assertIn(f'unix:{name},server=on,wait=off', cmd)
            with self.assertRaises(RuntimeError):
                arch_vm.unix_socket(project / ('я' * 54))

    def test_grub_launch_boots_guest_disk_with_usb_input_without_external_kernel(self):
        command = arch_vm.qemu_command(Path('/tmp/system.qcow2'), 'grub', headless=True)
        for option in ('-kernel', '-initrd', '-append'):
            self.assertNotIn(option, command)
        self.assertIn('usb-kbd', command)
        self.assertIn('usb-tablet', command)
        self.assertNotIn('virtio-tablet-pci', command)
        self.assertNotIn('-no-reboot', command)

    def test_disposable_qa_exits_on_unexpected_guest_reboot(self):
        command = arch_vm.qemu_command(Path('/tmp/test-system.qcow2'), 'grub',
                                       headless=True, no_reboot=True)
        self.assertEqual(command.count('-no-reboot'), 1)

    def test_headless_run_preserves_interactive_stdio_and_creates_no_log(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(arch_vm.subprocess, 'run') as launch:
            arch_vm.run_vm(['qemu-system-x86_64'], True, Path(directory))
            launch.assert_called_once_with(['qemu-system-x86_64'], check=True)
            self.assertFalse((Path(directory) / 'build').exists())


class ArchVMMarkerTests(unittest.TestCase):
    def guest_with_log(self, content):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        log = Path(directory.name) / 'guest.log'
        log.write_text(content, encoding='utf-8')
        guest = arch_vm.Guest([], log)
        guest.process = Mock()
        guest.process.poll.return_value = 0
        guest.deadline = time.monotonic() + 1
        return guest

    def test_osc_and_dcs_annotations_and_csi_colours_do_not_hide_ready_marker(self):
        for introducer in (']3008;start=login', 'Pconsole-context'):
            for terminator in ('\x1b\\', '\x07'):
                with self.subTest(introducer=introducer, terminator=repr(terminator)):
                    content = (f'\x1b{introducer}{terminator}\x1b[32mNEKO_ARCH_READY'
                               '\x1b[0m\r\n')
                    guest = self.guest_with_log(content)
                    guest.wait('NEKO_ARCH_READY')
                    guest.process.poll.assert_not_called()
                    self.assertIn('\x1b', guest.log.read_text())

    def test_annotated_failure_marker_is_still_a_failure(self):
        guest = self.guest_with_log('\x1b]3008;start=check\x07ARCH_GUEST_FAILED'
                                    '\x1b]3008;end=check\x1b\\\n')
        with self.assertRaisesRegex(RuntimeError, 'assertion failed'):
            guest.wait('NEKO_ARCH_READY')

    def test_echoed_split_marker_command_cannot_claim_guest_readiness(self):
        content = '\x1b]3008;start=command\x1b\\neko$ ' + arch_vm.marker_command('NEKO_ARCH_READY') + '\r\n'
        guest = self.guest_with_log(content)
        with self.assertRaisesRegex(RuntimeError, 'exited before NEKO_ARCH_READY'):
            guest.wait('NEKO_ARCH_READY')
        guest.process.poll.assert_called_once()


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('bash'), 'requires Bash')
class ArchVMShellReadinessTests(unittest.TestCase):
    def test_wait_diagnostics_survive_missing_xfwm_properties(self):
        wait = arch_vm.DESKTOP_CHECK.split('read -r screen_width screen_height', 1)[1]
        wait = wait.split('attempt=0\nuntil wmctrl -xa Thunar', 1)[0].split('\n', 1)[1]
        simulated = r'''
set -euo pipefail
sleep() { :; }
mapped_shell_window() { return 0; }
wmctrl() {
    if [[ "$1" == -lx ]]; then echo "no window list yet"; return 1; fi
    (( attempt >= 11 )) || return 1
    echo "Name: Xfwm4"
}
screen_width=1024 screen_height=768
'''
        result = subprocess.run(['bash', '-c', simulated + wait],
                                capture_output=True, timeout=5, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('no window list yet', result.stdout)
        broken = simulated.replace('attempt >= 11', 'attempt >= 110')
        self.assertNotEqual(subprocess.run(['bash', '-c', broken + wait],
                                           timeout=5, capture_output=True).returncode, 0)

    def test_visible_shell_rejects_normal_dialog_offscreen_and_hidden_windows(self):
        fixture = r'''
xdotool() {
    case "$1" in
        search) test "$VISIBLE" = yes || return 1; printf '51\n' ;;
        getwindowgeometry) printf 'X=0\nY=%s\nWIDTH=1280\nHEIGHT=26\n' "$WINDOW_Y" ;;
    esac
}
xprop() { printf '_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_%s\n' "$WINDOW_TYPE"; }
screen_width=1280 screen_height=800
mapped_shell_window '[Xx]fce4-panel' DOCK 640 16
'''
        cases = (('DOCK', '0', 'yes', True), ('NORMAL', '0', 'yes', False),
                 ('DOCK', '900', 'yes', False), ('DOCK', '0', 'no', False))
        for kind, y, visible, expected in cases:
            with self.subTest(kind=kind, y=y, visible=visible):
                environment = dict(os.environ, WINDOW_TYPE=kind, WINDOW_Y=y, VISIBLE=visible)
                result = subprocess.run(['bash', '-c', arch_vm.GUEST_HELPERS + fixture],
                                        env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(result.returncode == 0, expected, result.stderr)

    def test_serial_handshake_waits_for_a_fresh_non_echoed_marker(self):
        guest = arch_vm.Guest([], Path('/unused-log'))
        events = []
        guest.wait = lambda marker: events.append(('wait', marker))
        guest.send = lambda command: events.append(('send', command))
        guest.wait_for_shell()
        guest.wait_for_shell()
        for i in (0, 3):
            self.assertEqual(events[i], ('wait', 'NEKO_ARCH_READY'))
            self.assertEqual(events[i + 1][0], 'send')
            self.assertIn('stty -echo', events[i + 1][1])
            self.assertEqual(events[i + 2][0], 'wait')
            marker = events[i + 2][1]
            self.assertRegex(marker, '^NEKO_SERIAL_READY_[0-9a-f]{32}$')
            self.assertNotIn(marker, events[i + 1][1])
            self.assertIn(arch_vm.marker_command(marker), events[i + 1][1])
        self.assertNotEqual(events[2], events[5])

    def test_failed_assertion_remains_failure_even_if_diagnostics_fail(self):
        guest = arch_vm.Guest([], Path('/unused-log'))
        guest.process = Mock()
        guest.process.stdin = io.BytesIO()
        guest.wait = Mock()
        guest.check('arch_guest_diagnostics() { printf "fixture diagnostics\\n"; false; }\nfalse',
                    'NEKO_ARCH_DESKTOP_READY')
        command = guest.process.stdin.getvalue().decode()
        result = subprocess.run(['bash', '-c', command], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        lines = arch_vm.terminal_text(result.stdout).splitlines()
        self.assertIn('ARCH_GUEST_FAILED', lines)
        self.assertIn('fixture diagnostics', lines)
        self.assertNotIn('NEKO_ARCH_DESKTOP_READY', lines)


@unittest.skipUnless(sys.platform == 'linux', 'requires Linux file guards')
class ArchVMLogTests(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory(prefix='neko-arch-log-')
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.log = self.root / 'build/logs/arch-run.log'
        self.log.parent.mkdir(parents=True)

    def test_graphical_run_logs_serial_and_errors_with_closed_terminal_input(self):
        command = [sys.executable, '-c',
                   'import sys; print("serial boot output"); '
                   'print("QEMU diagnostic", file=sys.stderr); '
                   'print("INPUT_EOF=" + str(sys.stdin.read() == ""))']
        arch_vm.run_vm(command, False, self.root)
        output = self.log.read_text()
        self.assertIn('serial boot output', output)
        self.assertIn('QEMU diagnostic', output)
        self.assertIn('INPUT_EOF=True', output)

    def test_symlink_and_hardlink_log_guards_preserve_external_file_before_launch(self):
        external = self.root / 'user-file'
        external.write_bytes(b'preserved user data')
        for hardlink in (False, True):
            with self.subTest(hardlink=hardlink):
                if hardlink:
                    os.link(external, self.log)
                else:
                    self.log.symlink_to(external)
                with patch.object(arch_vm.subprocess, 'run') as launch:
                    with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
                        arch_vm.run_vm(['qemu-system-x86_64'], False, self.root)
                launch.assert_not_called()
                self.assertEqual(external.read_bytes(), b'preserved user data')
                self.log.unlink()

    def test_guest_timeout_reaps_the_real_child_and_preserves_its_log(self):
        command = [sys.executable, '-c', 'import time; print("boot stalled", flush=True); time.sleep(30)']
        with self.assertRaisesRegex(RuntimeError, 'Timed out'):
            with arch_vm.Guest(command, self.log, timeout=0.1) as guest:
                process = guest.process
                guest.wait('NEKO_ARCH_READY')
        self.assertIsNotNone(process.poll())
        self.assertIn('boot stalled', self.log.read_text())


if __name__ == '__main__':
    unittest.main()
