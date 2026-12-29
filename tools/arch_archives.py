#!/usr/bin/env python3
"""Check Thunar extraction on a temporary GRUB disk or during the Live smoke test."""
import argparse
import base64
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_vm as vm

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/arch_archive_guest.py'
CLIENT = '"$HOME/.neko-archive-test.py"'
FORMATS = ('zip', '7z')


def one(guest, tag):
    prefix = 'NEKO_ARCHIVE_' + tag + ' '
    lines = [line[len(prefix):] for line in guest.content().splitlines() if line.startswith(prefix)]
    if len(lines) != 1:
        raise RuntimeError(f'Expected a single {tag} archive record')
    return vm.parse_json(lines[0], 'archive ' + tag)


def test_driver(guest):
    # The test code runs as the ordinary desktop user. The disk and Live
    # profiles both ship the archive handler and plugin under test.
    data = base64.encodebytes(gzip.compress(vm.read_regular(SCRIPT))).decode()
    digest = vm.sha256_file(SCRIPT)
    guest.check(f'''set -o noclobber
umask 077
base64 -d <<'ARCHIVE_TEST' | gzip -d > {CLIENT}
{data}ARCHIVE_TEST
echo "{digest}  $HOME/.neko-archive-test.py" | sha256sum -c -
''', 'NEKO_ARCHIVE_DRIVER_READY')


def step(guest, stage, kind):
    guest.check(f'desktop_environment\npython3 -IBu {CLIENT} {stage} {kind}',
                f'NEKO_ARCHIVE_DONE_{stage}_{kind}')


def exercise(guest, previews, prefix, formats=FORMATS):
    test_driver(guest)
    step(guest, 'check', 'zip')
    packages = one(guest, 'TOOLS')
    for kind in formats:
        for stage in ('preview', 'menu', 'extract'):
            print('NEKO_ARCHIVE_TEST', kind, stage, flush=True)
            step(guest, stage, kind)
            guest.qmp.screenshot(previews / f'{prefix}-{kind}-{stage}.png')
    return {'packages': packages, 'files': results(guest, formats)}


def results(guest, formats=FORMATS):
    for kind in formats:
        step(guest, 'verify', kind)
    tag = 'NEKO_ARCHIVE_FILES '
    rows = [vm.parse_json(line[len(tag):], 'archive contents') for line in guest.content().splitlines()
            if line.startswith(tag)]
    if [row['format'] for row in rows] != list(formats):
        raise RuntimeError('Missing or duplicate extraction result')
    return rows


def run(timeout):
    images, hashes, mode = vm.verify_images(ROOT)
    if mode != 'grub':
        raise RuntimeError('Expected an Arch GRUB image')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    inputs = (Path(__file__).resolve(), SCRIPT)
    data = {'result': 'running', 'system_sha256': hashes['system-template.img'],
            'packages_sha256': hashes['packages.lock'], 'offline': True,
            'scripts': {path.name: vm.sha256_file(path) for path in inputs}, 'boots': []}

    def save():
        with vm.open_guarded_log(logs / 'arch-archives-summary.json') as stream:
            stream.write((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='archives-', dir=ROOT / 'build') as name:
        work = Path(name)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for tag in ('bios', 'uefi'):
            firmware = vm.uefi_firmware(work) if tag == 'uefi' else None
            socket = work / (tag + '.sock')
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=socket, firmware=firmware,
                                  offline=True, no_reboot=True)
            with vm.Guest(cmd, logs / f'arch-archives-{tag}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(socket)
                try:
                    guest.check(vm.DESKTOP_CHECK + '\ntest "$(ls /sys/class/net)" = lo', 'NEKO_ARCHIVE_DESKTOP')
                    if tag == 'bios':
                        data.update(exercise(guest, previews, 'arch-archives'))
                    else:
                        guest.check(f'echo "{data["scripts"][SCRIPT.name]}  $HOME/.neko-archive-test.py" | sha256sum -c -',
                                    'NEKO_ARCHIVE_DRIVER_UNCHANGED')
                        data['reopened'] = results(guest)
                except (RuntimeError, ValueError, OSError):
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / 'arch-archives-failed.png')
                    raise
                guest.poweroff()
            data['boots'].append(tag)
            save()
    if any(vm.sha256_file(path) != data['scripts'][path.name] for path in inputs):
        raise RuntimeError('Test scripts changed during the test')
    if vm.sha256_file(images / 'system-template.img') != data['system_sha256']:
        raise RuntimeError('Base image changed')
    if data['files'] != data['reopened']:
        raise RuntimeError('Extracted files changed across login')
    data['result'] = 'passed'
    save()
    print('NEKO_ARCHIVES_PASSED')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--timeout', type=int, default=540)
    args = parser.parse_args()
    if os.geteuid() == 0 or sys.platform != 'linux' or str(ROOT).startswith('/mnt/') or args.timeout < 1:
        parser.error('use the regular Linux user, native workspace and positive timeout')
    try:
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            run(args.timeout)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_ARCHIVES_FAILED: {error}')
