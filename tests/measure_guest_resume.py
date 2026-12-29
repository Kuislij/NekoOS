"""Replay a recorded LibreWolf timeout in a throwaway NekoOS, on explicit invocation."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_update as update
from arch_vm import Guest, qemu_command, create_qcow, verify_images, DESKTOP_CHECK, file_lock
from arch_vm import open_guarded_log, safe_directory, read_regular, sha256_file

EARLIER = 'docs/validation/managed-librewolf-timeout-2026-12-29.json'
HELPER = 'arch/airootfs/usr/local/lib/nekoos/packages.sh'
FIXTURE = 'tests/fixtures/arch-guest-resume.sh'
PROFILE = 'arch/airootfs/usr/local/lib/nekoos/apps/neko_managed.py'
PIN = '131729e586f71560f3dbd76d0ace6132ce7a6f6c46781c857e661b6cb05cf63d'
NAME = 'librewolf-156.0.1_1-1-x86_64.pkg.tar.zst'
SOURCES = (EARLIER, HELPER, FIXTURE, PROFILE, 'tests/measure_guest_resume.py', 'tools/arch_update.py', 'tools/arch_vm.py')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def verified(events, original):
    old = original['lines']
    case = re.fullmatch(r'curl: \(28\) Operation timed out after 600000 milliseconds with '
                        r'(\d+) out of (\d+) bytes received', old[0])
    require(case and len(old) == 5 and 'primary reason=network http=200 curl=28' in old[1]
            and 'secondary reason=http_unavailable http=503 curl=22' in old[2]
            and 'packages http=200 bytes=102321020 file=' + NAME in old[3]
            and old[4].endswith('sha256=' + PIN + ' signature=ok'), 'Not the recorded timeout')
    received, full = map(int, case.groups())
    require((received, full) == (100597688, 102321020), 'Wrong split')
    seed = f'NEKO_RESUME_SEED bytes={full} verified=1'
    first = old[1] + f' bytes={received}'
    second = old[2] + f' bytes={received}'
    done = 'NEKO_RESUME_GUEST_OK'
    resumed = old[3].replace('http=200', 'http=206') + f' resumed={received}'
    if events == [seed, first, second, resumed, old[4], done]:
        reused = received
    else:
        require(len(events) == 7 and events[:3] == [seed, first, second]
                and re.fullmatch('NEKO_PACKAGE_RESTART package=librewolf route=packages '
                                 'http=(?:200 curl=(?:33|63)|416 curl=22)', events[3])
                and events[4:] == [old[3] + ' resumed=0', old[4], done], 'Incomplete or inconsistent guest record')
        reused = 0
    return dict(preparation_bytes=full, prefix_from_verified_file=received, http_body_bytes=full-reused,
                reused_bytes=reused, package_bytes=full, package_sha256=PIN, events=events)


def main():
    require(os.geteuid() and sys.platform == 'linux' and not str(ROOT).startswith('/mnt/'), 'Linux user required')
    logs = safe_directory(ROOT / 'build/logs', create=True)
    summary = logs / 'arch-guest-resume-summary.json'
    log = logs / 'arch-guest-resume.log'
    original = json.loads(read_regular(ROOT / EARLIER))
    inputs = {path: sha256_file(ROOT / path) for path in SOURCES}
    require(PIN in (ROOT / PROFILE).read_text() and (ROOT / FIXTURE).read_text().count(PIN) == 1, 'Pin changed')
    with file_lock(ROOT / 'build/arch/.test.lock'), file_lock(ROOT / 'build/arch/.build.lock', shared=True):
        images, digests, boot = verify_images(ROOT)
        template = images / 'system-template.img'
        require(boot == 'grub', 'GRUB image required')
        with open_guarded_log(summary) as f:
            f.write(b'{"result":"running"}\n')
        with tempfile.TemporaryDirectory(prefix='guest-range-', dir=ROOT / 'build') as name:
            disk = Path(name) / 'trial.qcow2'
            create_qcow(disk, template)
            with Guest(qemu_command(disk, boot, headless=True, no_reboot=True), log, timeout=2200) as guest:
                guest.wait_for_shell()
                guest.check(DESKTOP_CHECK, 'NEKO_RESUME_DESKTOP')
                update.Manager.upload_script(guest, read_regular(ROOT / HELPER), '/usr/local/lib/nekoos/packages.sh')
                update.Manager.upload_script(guest, read_regular(ROOT / FIXTURE), '/run/neko-package-qa')
                guest.check('sudo -n /run/neko-package-qa </dev/null', 'NEKO_RESUME_COMPLETE')
                events = [row for row in guest.content().splitlines() if row.startswith(
                    ('NEKO_PACKAGE_', 'NEKO_RESUME_SEED ', 'NEKO_RESUME_GUEST_OK'))]
                findings = verified(events, original)
                guest.poweroff()
        require(inputs == {path: sha256_file(ROOT / path) for path in SOURCES}
                and sha256_file(template) == digests[template.name], 'Input changed during replay')
        record = dict(schema=1, result='passed', template=digests[template.name], inputs=inputs,
                      simulated=['primary_timeout', 'secondary_503'], real='HTTPS package archive',
                      serial_sha256=sha256_file(log), **findings)
        with open_guarded_log(summary) as f:
            f.write((json.dumps(record, indent=2) + '\n').encode())
        print('NEKO_RESUME_PASSED', findings['http_body_bytes'], 'body bytes')


if __name__ == '__main__':
    main()
