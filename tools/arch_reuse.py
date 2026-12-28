#!/usr/bin/env python3
"""Verify a trusted local template against all current inputs before skipping disk construction."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_vm as vm


def profile(root):
    return subprocess.check_output(['bash', str(root / 'scripts/arch-profile.sh')], cwd=root, timeout=60)


def inspect(root):
    with vm.file_lock(root / 'build/arch/.build.lock', shared=True):
        folder = vm.safe_directory(root / 'out/arch') / 'images'
        try:
            folder.lstat()
        except FileNotFoundError:
            return 'missing'
        expected = profile(root)
        # Reuse requires the exact manifest, all six regular files and their complete hashes.
        # An erroneous or partial set must be diagnosed, not replaced by this check.
        images, _, mode = vm.verify_images(root)
        if profile(root) != expected:
            raise RuntimeError('Arch profile changed while checking the template')
        if vm.read_regular(images / 'snapshot.txt') != expected:
            return 'stale'
        return 'verified' if mode == 'grub' else 'direct'


if __name__ == '__main__':
    try:
        if len(sys.argv) != 1 or os.geteuid() == 0:
            raise RuntimeError('Use bash os arch build --reuse as a regular user')
        print(inspect(ROOT))
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(f'NEKO_TEMPLATE_CHECK_FAILED: {error}')
