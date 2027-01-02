#!/usr/bin/env python3
"""Transactional updates for an opt-in VM, with a separate persistent home."""
import argparse
import base64
from contextlib import contextmanager, ExitStack
import datetime
import errno
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_vm as vm
import arch_storage as storage
import arch_release as catalog
import arch_cache as cache
from arch_release import release_record

ROOT = Path(__file__).resolve().parents[1]
BOOT_TIMEOUT = 360
DRIVER_ROOT = '/usr/local/lib/nekoos/graphics'
ID = re.compile(r'gen-[0-9a-f]{32}')
SHA = re.compile(r'[0-9a-f]{64}')
NOTE = 'NekoOS: данные отдельно от версии системы.\n'
HOME_FILE = '/home/neko/Documents/Neko-update-check.txt'
AFTER_FILE = '/home/neko/after-update/README.txt'
HELPERS = ('/usr/local/lib/nekoos/packages.sh', '/usr/local/bin/neko-update')
HELPER_INPUTS = tuple('arch/airootfs' + name for name in HELPERS)
APP_CLIENT = ('/usr/local/bin/neko-apps', '/usr/share/applications/neko-apps.desktop',
              *('/usr/local/lib/nekoos/apps/' + name for name in
                ('arch_app.py', 'neko_apps.py', 'neko_access.py', 'neko_session.py', 'session.desktop',
                 'neko_managed.py', '99-neko-update.rules', 'flatpak_store.py', 'neko_flatpak.py',
                 'flatpak_window.py', 'catalog.json', 'catalog.c', 'build.sh')))
APP_INPUTS = tuple('arch/airootfs' + name for name in APP_CLIENT)


class BootFailure(RuntimeError):
    """The guest started but failed to reach a working desktop."""


class BootCancelled(RuntimeError):
    """A user closed an unconfirmed VM; allow another attempt."""


class InvalidImage(RuntimeError):
    """Image-specific damage, distinct from unsafe paths, busy files and metadata."""


class PackageFailure(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class PrepareCancelled(RuntimeError):
    """Stopped between staging steps, without switching the running system."""


def archive_probe(release, marker):
    """Fetch only the signed release's pinned database. No redirects or TLS exceptions."""
    release_record(release)
    return r'''
(
    file=$(mktemp)
    trap 'rm -f -- "$file"' EXIT
    result=unavailable
    for host in archive.archlinux.org umea.archive.pkgbuild.com; do
        url="https://$host/repos/@SNAPSHOT@/core/os/x86_64/core.db"
        if status=$(curl -q --silent --fail --connect-timeout 5 --max-time 25 --max-filesize 1048576 \
                         --proto '=https' --output "$file" --write-out '%{response_code}' -- "$url"); then
            result=invalid
            if [[ "$status" == 200 ]] && printf '%s  %s\n' '@SHA@' "$file" | sha256sum --status -c -; then
                result="$host"
            fi
            break
        else
            case "$?:$status" in
                6:*|7:*|28:*|52:*|55:*|56:*|22:408|22:429|22:500|22:502|22:503|22:504) ;;
                *) result=invalid; break ;;
            esac
        fi
    done
    printf '\n@MARKER@ %s\n' "$result"
)
'''.replace('@SNAPSHOT@', release['snapshot']).replace('@SHA@', release['databases']['core']).replace('@MARKER@', marker)


def release_network(guest, release):
    try:
        vm.check_network(guest, strict=True)
    except vm.NetworkUnavailable as error:
        result = error.result
        if result['network_manager'] != 'active' or result['ipv4_route'] != 'present':
            raise PackageFailure('network', str(error)) from error
        transient = (result['curl_exit'] in (6, 7, 28, 52, 55, 56) or
                     result['curl_exit'] == 22 and result['http_status'] in (408, 429, 500, 502, 503, 504))
        if not transient:
            raise PackageFailure('https', str(error)) from error
        nonce = uuid.uuid4().hex
        marker = 'NEKO_RELEASE_PROBE_' + nonce
        guest.check(archive_probe(release, marker), 'NEKO_RELEASE_PROBED_' + nonce)
        matches = re.findall(r'^' + marker + r' (\S+)$', guest.content(), re.M)
        if matches == ['unavailable']:
            raise PackageFailure('network', 'No release archive responded over HTTPS') from error
        if matches not in (['archive.archlinux.org'], ['umea.archive.pkgbuild.com']):
            raise PackageFailure('https', 'Release archive did not pass TLS and database verification') from error
        print(f'NEKO_RELEASE_HTTPS_FALLBACK host={matches[0]} core.db=verified', flush=True)


THUNAR_PROBE = r'''
# Open a diagnostic window only if no user window appeared. It has a private
# session bus, config and data directories. Never send "quit" to the user's Thunar.
probe_thunar() {
    local child window attempt
    thunar "$HOME" >/dev/null 2>&1 &
    child=$!
    trap 'kill "$child" 2>/dev/null || true' EXIT
    for attempt in {1..180}; do
        if window=$(xdotool search --onlyvisible --all --pid "$child" --class '^[Tt]hunar$' 2>/dev/null | head -n 1) &&
           test -n "$window" &&
           wmctrl -l | awk -v id="$(printf '0x%08x' "$window")" '$1 == id { seen=1 } END { exit !seen }'; then
            wmctrl -ic "$(printf '0x%x' "$window")" || return 1
            wait "$child" || return 1
            trap - EXIT
            echo NEKO_THUNAR_PROBE_CLOSED
            return 0
        fi
        kill -0 "$child" 2>/dev/null || return 1
        sleep .15
    done
    return 1
}
isolated_thunar() (
    umask 077
    scratch=$(mktemp -d /tmp/neko-thunar.XXXXXXXX) || exit 1
    # Avoid starting GVfs mounts or browsing user volumes from the diagnostic bus.
    trap 'rm -rf --one-file-system -- "$scratch" || echo "Temporary probe files left in $scratch" >&2' EXIT
    GIO_USE_VFS=local GIO_USE_VOLUME_MONITOR=unix GSETTINGS_BACKEND=memory \
    HOME="$scratch" XDG_RUNTIME_DIR="$scratch" XDG_DATA_HOME="$scratch/data" \
    XDG_CACHE_HOME="$scratch/cache" XDG_CONFIG_HOME="$scratch/config" XDG_STATE_HOME="$scratch/state" \
        timeout 50 dbus-run-session -- bash -c "$(declare -f probe_thunar); probe_thunar"
)
'''


BOOT_CHECK = THUNAR_PROBE + r'''
test "$(id -u)" = 1000
test "$(cat /proc/1/comm)" = systemd
test "$(uname -r)" = "$(pacman -Qlq linux | sed -n 's@^/usr/lib/modules/\([^/]*\)/pkgbase$@\1@p')"
test "$(systemctl is-enabled lightdm.service)" != masked
attempt=0
until systemctl is-active --quiet lightdm.service &&
      pgrep -u 1000 -x xfce4-session >/dev/null &&
      pgrep -u 1000 -x xfce4-panel >/dev/null &&
      pgrep -u 1000 -x xfdesktop >/dev/null &&
      pgrep -u 1000 -x xfwm4 >/dev/null &&
      desktop_environment; do
    if systemctl is-failed --quiet lightdm.service; then exit 1; fi
    attempt=$((attempt + 1)); test "$attempt" -lt 90; sleep 1
done
panel_ready() {
    mapped_shell_window '[Xx]fce4-panel' DOCK 8 8 && return 0
    # Xfce moves a hidden dock offscreen and exposes a narrow reveal strip.
    xfconf-query -c xfce4-panel -lv |
        grep -E '^/panels/panel-[0-9]+/autohide-behavior[[:space:]]+[12]$' >/dev/null || return 1
    mapped_shell_window '[Xx]fce4-panel' DOCK 8 1 || mapped_shell_window '[Xx]fce4-panel' DOCK 1 8
}
attempt=0
until read -r screen_width screen_height < <(xdotool getdisplaygeometry) &&
      LC_ALL=C wmctrl -m | grep -q '^Name: Xfwm4' &&
      panel_ready &&
      mapped_shell_window '[Xx]fdesktop' DESKTOP "$((screen_width * 9 / 10))" "$((screen_height * 9 / 10))"; do
    attempt=$((attempt + 1)); test "$attempt" -lt 90; sleep 1
done
attempt=0
until xdotool search --onlyvisible --class '^[Tt]hunar$' >/dev/null 2>&1; do
    attempt=$((attempt + 1))
    if (( attempt >= 6 )); then
        isolated_thunar
        break
    fi
    sleep 1
done
'''


def check_graphics_record(record):
    """A missing optional record preserves older generations. A malformed one never downgrades a check."""
    if 'graphics' not in record:
        return
    data = record['graphics']
    if (not isinstance(data, dict) or set(data) != {'profile', 'guard', 'initrd', 'require'}
            or data['require'] not in ('frames', 'nvidia')
            or any(not isinstance(data[k], str) or not SHA.fullmatch(data[k])
                   for k in ('profile', 'guard', 'initrd'))):
        raise RuntimeError('Invalid graphics readiness record')


def require_graphics_transition(source, candidate):
    check_graphics_record(source)
    check_graphics_record(candidate)
    previous = source.get('graphics')
    if previous and ('graphics' not in candidate or
                     previous['require'] == 'nvidia' and candidate['graphics']['require'] != 'nvidia'):
        raise RuntimeError('Candidate lost a required graphics check')


def graphics_check(record):
    check_graphics_record(record)
    if 'graphics' not in record:
        return ''
    data = record['graphics']
    # The unprivileged user runs the measured program. Only reading the root-only
    # initramfs digest uses sudo on this managed demo VM. No password is cached.
    return r'''
desktop_environment
printf '%s\n' '@GUARD@  @ROOT@/driver-guard.py' '@PROFILE@  @ROOT@/driver-profile.json' |
    sha256sum --strict --status -c -
printf 'neko\n' | sudo -k -S -p '' /usr/bin/sha256sum /boot/initramfs-linux.img |
    grep -Fxq '@INITRD@  /boot/initramfs-linux.img'
/usr/bin/python3 -IB @ROOT@/driver-guard.py desktop @REQUIRE@
'''.replace('@ROOT@', DRIVER_ROOT).replace('@GUARD@', data['guard']).replace(
        '@PROFILE@', data['profile']).replace('@INITRD@', data['initrd']).replace('@REQUIRE@', data['require'])


def atomic_json(path, value):
    vm.safe_directory(path.parent, create=True)
    if os.path.lexists(path):
        vm.safe_regular(path, writable=True)
    descriptor, name = tempfile.mkstemp(prefix='.state-', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def standalone(path):
    info = vm.qcow_info(path)
    data = info.get('format-specific', {}).get('data', {})
    if (info.get('format') != 'qcow2' or info.get('backing-filename') or info.get('full-backing-filename')
            or info.get('data-file') or data.get('data-file') or data.get('corrupt')):
        raise InvalidImage(f'Unexpected external backing/data or corrupt managed disk: {path.name}')
    return info


def clone(source, destination, source_format='qcow2', *, compact=False):
    if os.path.lexists(destination):
        raise RuntimeError('Refusing to overwrite a generation')
    vm.safe_regular(source)
    vm.safe_directory(destination.parent)
    options = ['-c', '-o', 'compression_type=zstd'] if compact else []
    subprocess.run(['qemu-img', 'convert', '-f', source_format, '-O', 'qcow2', *options,
                    str(source), str(destination)], check=True)
    destination.chmod(0o600)
    info = standalone(destination)
    if compact and info.get('format-specific', {}).get('data', {}).get('compression-type') != 'zstd':
        raise InvalidImage('qemu-img did not create the requested Zstandard disk')


MIGRATE = r'''
printf 'neko\n' | sudo -S -p '' bash -c '
set -euo pipefail
test "$(blkid -s LABEL -o value /dev/vdb)" = NEKO_HOME
test -z "$(findmnt -rn -S /dev/vdb)"
systemctl stop lightdm.service
install -d -m 0700 /mnt/neko-home-import
mount /dev/vdb /mnt/neko-home-import
rsync -aHAX --numeric-ids /home/ /mnt/neko-home-import/
test -z "$(rsync -aHAXnc --numeric-ids --itemize-changes /home/ /mnt/neko-home-import/)"
home_uuid=$(blkid -s UUID -o value /dev/vdb)
printf "UUID=%s /home ext4 defaults 0 2\n" "$home_uuid" >> /etc/fstab
umount /mnt/neko-home-import
mount /home
printf "snapshot=imported\nchannel=local\n" > /usr/share/nekoos/managed-release
pacman -Q > /usr/share/nekoos/managed-packages.lock
'
cd /home/neko
'''

HOME_CHECK = r'''
test "$(findmnt -n -o TARGET /home)" = /home
test "$(findmnt -n -o FSTYPE /home)" = ext4
test "$(findmnt -n -o SOURCE /home)" = /dev/vdb
test -O "$HOME"; test -w "$HOME"
'''


class Manager:
    readiness_target = 'desktop'

    def __init__(self, root=ROOT, directory=None, timeout=1200):
        self.root = Path(root)
        self.directory = vm.safe_directory(directory or self.root / 'out/arch/managed', create=True)
        self.state_path = self.directory / 'state.json'
        self.home = self.directory / 'home.img'
        self.downloads = cache.DownloadCache(self.directory)
        self.timeout = timeout
        self.logs = vm.safe_directory(self.root / 'build/logs', create=True)
        self.previews = vm.safe_directory(self.root / 'out/previews', create=True)

    def disk(self, identifier):
        if not isinstance(identifier, str) or ID.fullmatch(identifier) is None:
            raise RuntimeError('Unsafe generation identifier')
        return self.directory / f'{identifier}.qcow2'

    def private_home(self, identifier):
        return self.directory / ('work-' + self.disk(identifier).name)

    def save(self, state):
        atomic_json(self.state_path, state)

    def load(self, check_disks=True):
        if check_disks:
            with self.locked_state() as (state, _, _):
                return state
        vm.safe_regular(self.state_path, writable=True)
        state = vm.read_json(self.state_path)
        if not isinstance(state, dict) or type(state.get('format')) is not int:
            raise RuntimeError('Invalid managed VM state')
        # Old VM metadata remains readable. Persist migration with the next
        # state transition, never rewrite a user's disks to enable the guard.
        if isinstance(state, dict) and state.get('format') == 1:
            if set(state) != {'format', 'active', 'previous', 'pending', 'generations'}:
                raise RuntimeError('Invalid legacy managed VM state')
            state = {**state, 'format': 2, 'trial': None, 'last_recovery': None}
            if state['previous'] is not None:
                state['trial'] = self.new_trial(state)
        if (not isinstance(state, dict) or set(state) != {'format', 'active', 'previous', 'pending', 'generations'}
                | {'trial', 'last_recovery'} or state['format'] != 2 or not isinstance(state['generations'], dict)):
            raise RuntimeError('Invalid managed VM state')
        for identifier, record in state['generations'].items():
            self.disk(identifier)
            if (not isinstance(record, dict) or set(record) - {'graphics'} != {'snapshot', 'seal', 'facts'}
                    or not isinstance(record['snapshot'], str)
                    or record['seal'] is not None and (not isinstance(record['seal'], str) or SHA.fullmatch(record['seal']) is None)
                    or not isinstance(record['facts'], dict)):
                raise RuntimeError('Invalid generation metadata')
            check_graphics_record(record)
        pending = state['pending']
        if pending is not None:
            if (not isinstance(pending, dict) or set(pending) - {'approval_sha256', 'application'} not in (
                    {'id', 'phase', 'release'}, {'id', 'phase', 'release', 'source'},
                    {'id', 'phase', 'release', 'source', 'private_home'})
                    or not isinstance(pending['id'], str)
                    or pending['phase'] not in ('preparing', 'failed', 'ready')
                    or pending['id'] not in state['generations']):
                raise RuntimeError('Invalid pending transaction')
            if 'approval_sha256' in pending and (not isinstance(pending['approval_sha256'], str)
                                                  or not SHA.fullmatch(pending['approval_sha256'])):
                raise RuntimeError('Invalid approval digest in pending transaction')
            if 'private_home' in pending and (pending['private_home'] is not True or pending['phase'] == 'ready'):
                raise RuntimeError('Invalid staging HOME metadata')
            if 'source' in pending:
                source = pending['source']
                if (not isinstance(source, dict) or set(source) != {'id', 'sha256'}
                        or source['id'] != state['active'] or not isinstance(source['sha256'], str)
                        or SHA.fullmatch(source['sha256']) is None):
                    raise RuntimeError('Invalid candidate source generation or digest')
            release_record(pending['release'])
            self.disk(pending['id'])
            record = state['generations'][pending['id']]
            if 'application' not in pending and record['snapshot'] != pending['release']['snapshot']:
                raise RuntimeError('Candidate snapshot does not match its transaction')
            if pending['phase'] == 'ready' and (record['seal'] is None or
                    set(record['facts']) != {'KERNEL', 'PACKAGES'} or
                    not isinstance(record['facts']['PACKAGES'], str) or
                    SHA.fullmatch(record['facts']['PACKAGES']) is None):
                raise RuntimeError('Ready candidate lacks its verification seal and release facts')
        references = [state['active']] + ([state['previous']] if state['previous'] is not None else [])
        if pending is not None:
            references.append(pending['id'])
        for identifier in references:
            self.disk(identifier)
        if len(set(references)) != len(references) or set(references) != set(state['generations']):
            raise RuntimeError('Invalid generation references')
        trial = state['trial']
        if trial is not None:
            if (not isinstance(trial, dict) or set(trial) != {'id', 'previous', 'phase', 'nonce'} or
                    trial['id'] != state['active'] or trial['previous'] != state['previous'] or
                    state['previous'] is None or state['pending'] is not None or
                    trial['phase'] not in ('armed', 'booting') or
                    not isinstance(trial['nonce'], str) or not re.fullmatch('[0-9a-f]{32}', trial['nonce'])):
                raise RuntimeError('Invalid first-boot recovery state')
        recovery = state['last_recovery']
        if recovery is not None:
            if (not isinstance(recovery, dict) or set(recovery) != {'failed', 'restored', 'cause', 'time_utc'} or
                    recovery['cause'] not in ('desktop_not_ready', 'graphics_not_ready', 'interrupted_boot') or
                    not isinstance(recovery['time_utc'], str) or
                    not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', recovery['time_utc'])):
                raise RuntimeError('Invalid recovery history')
            self.disk(recovery['failed']); self.disk(recovery['restored'])
        for identifier in references:
            if pending is not None and identifier == pending['id'] and pending['phase'] != 'ready':
                continue  # An interrupted copy is discardable; it is never bootable.
            record = state['generations'][identifier]
            if (set(record['facts']) != {'KERNEL', 'PACKAGES'} or
                    not isinstance(record['facts']['KERNEL'], str) or not record['facts']['KERNEL'] or
                    not isinstance(record['facts']['PACKAGES'], str) or
                    SHA.fullmatch(record['facts']['PACKAGES']) is None):
                raise RuntimeError('Bootable generation lacks its package/kernel verification facts')
            if identifier != state['active'] and record['seal'] is None:
                raise RuntimeError('Inactive generation is missing its verification seal')
        if pending is not None and 'application' in pending:
            import arch_managed_apps as applications
            applications.validate_candidate(state)
        return state

    def inspect_image(self, stack, role, path, record, incomplete):
        # A missing/unfinished copy is removable, but an unsafe path or a live
        # writer can never be downgraded to an ordinary checksum failure.
        if not os.path.lexists(path):
            return None, None if incomplete else f'Missing file: {path.name}'
        before = vm.safe_regular(path, writable=True)
        problem = None
        if role == 'home':
            if not before.st_size:
                problem = 'Empty home image'
        elif not incomplete:
            try:
                standalone(path)
            except InvalidImage as error:
                problem = str(error)
            except subprocess.CalledProcessError:
                problem = f'Cannot read qcow2 metadata: {path.name}'
        # qemu-img info takes its own read locks. Reject any intervening
        # replacement or write before doing the hashes and selection under OFD.
        fd = stack.enter_context(vm.exclusive_image(path))
        after = os.fstat(fd)
        if (not os.path.samestat(before, after) or before.st_size != after.st_size
                or before.st_ctime_ns != after.st_ctime_ns or before.st_mtime_ns != after.st_mtime_ns):
            raise RuntimeError(f'Image changed while inspecting it: {path.name}')
        if role in ('pending', 'previous') and not incomplete and not problem:
            if vm.sha256_file(path) != record['seal']:
                problem = f'Inactive generation checksum failed: {path.name}'
        return fd, problem

    @contextmanager
    def locked_state(self, *, allow_damaged_copy=False, report=False):
        state = self.load(check_disks=False)
        pending = state['pending']
        images = [('home', None, self.home), ('active', state['active'], self.disk(state['active']))]
        if state['previous'] is not None:
            images.append(('previous', state['previous'], self.disk(state['previous'])))
        if pending is not None:
            images.append(('pending', pending['id'], self.disk(pending['id'])))
            if pending.get('private_home'):
                images.append(('scratch', pending['id'], self.private_home(pending['id'])))
        issues, descriptors = [], {}
        with ExitStack() as stack:
            for role, identifier, path in images:
                recoverable = role in ('pending', 'previous') and state['trial'] is None
                try:
                    fd, problem = self.inspect_image(stack, role, path, state['generations'].get(identifier),
                                                     role in ('pending', 'scratch') and pending['phase'] != 'ready')
                    descriptors[role] = fd
                except (OSError, RuntimeError) as error:
                    if not report:
                        raise
                    problem = str(error)
                    recoverable = False
                if problem:
                    if not report and not (recoverable and allow_damaged_copy):
                        raise InvalidImage(problem)
                    actions = ['discard' if role == 'pending' else 'forget-previous'] if recoverable else []
                    issues.append({'role': role, 'id': identifier, 'reason': problem, 'actions': actions})
            yield state, descriptors, issues

    def status(self, *, include_allocations=False):
        with self.locked_state(report=True) as (state, descriptors, issues):
            allowed = all(problem['actions'] for problem in issues)
            pending = state['pending']
            if not allowed:
                for problem in issues:
                    problem['actions'] = ['shut down the owning VM and retry' if 'Image busy' in problem['reason']
                                          else 'preserve the disks and restore a verified backup']
            elif pending and pending['phase'] == 'ready' and not any(i['role'] == 'pending' for i in issues):
                if not self.source_matches(state):
                    issues.append({'role': 'pending', 'id': pending['id'],
                                   'reason': 'Missing or stale source digest', 'actions': ['discard', 'prepare']})
            result = {**state, 'disk_issues': issues, 'run_allowed': allowed}
            if include_allocations and not issues:
                result['allocated_bytes'] = {
                    role: os.fstat(fd).st_blocks * 512 for role, fd in descriptors.items() if fd is not None}
            return result

    def source_matches(self, state):
        proof = state['pending'].get('source')
        return proof is not None and proof['sha256'] == vm.sha256_file(self.disk(state['active']))

    def boot_selection(self):
        with self.locked_state(allow_damaged_copy=True) as (state, _, issues):
            for issue in issues:
                print(f"Warning: {issue['reason']}. See 'bash os arch update status'.", file=sys.stderr)
            return state

    def new_trial(self, state):
        return {'id': state['active'], 'previous': state['previous'],
                'phase': 'armed', 'nonce': uuid.uuid4().hex}

    def ensure_confirmed(self, state):
        if state['trial'] is not None:
            raise RuntimeError('First boot is not confirmed. Run or verify the VM before preparing or deleting recovery generations')

    def begin_boot(self, state):
        if state['trial'] is None or state['trial']['phase'] != 'armed':
            raise RuntimeError('No armed first boot')
        state['trial']['phase'] = 'booting'
        state['trial']['nonce'] = uuid.uuid4().hex
        self.save(state)  # Durable before QEMU starts; power loss cannot count as success.
        return state['trial']['nonce']

    def finish_boot(self, identifier, nonce, cancelled=False):
        # QEMU owns the disk locks now. Validate metadata without opening
        # those disks; the launcher holds the managed lock for this entire run.
        state = self.load(check_disks=False)
        trial = state['trial']
        if trial is None or (trial['id'], trial['nonce'], trial['phase']) != (identifier, nonce, 'booting'):
            raise RuntimeError('Stale or mismatched first-boot confirmation')
        state['trial'] = self.new_trial(state) if cancelled else None
        self.save(state)

    def recover_boot(self, cause):
        with self.locked_state() as (state, _, _):
            return self.restore_selection(state, cause)

    def restore_selection(self, state, cause):
        if state['trial'] is None or state['trial']['phase'] != 'booting':
            raise RuntimeError('No interrupted or failed first boot to recover')
        if cause not in ('desktop_not_ready', 'graphics_not_ready', 'interrupted_boot'):
            raise RuntimeError('Invalid recovery cause')
        failed, restored = state['active'], state['previous']
        state['generations'][failed]['seal'] = vm.sha256_file(self.disk(failed))
        state['active'], state['previous'] = restored, failed
        state['trial'] = None  # Never loop between two broken generations.
        state['last_recovery'] = {'failed': failed, 'restored': restored, 'cause': cause,
                                 'time_utc': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        self.save(state)
        print('Не удалось подтвердить загрузку. Возвращаю предыдущую систему с текущей домашней папкой.', flush=True)
        return state

    def require_space(self, estimate=None):
        storage.require(estimate or storage.estimate(self.directory))

    def approved_release(self):
        release, approval = catalog.verify(self.root)
        catalog.check_history(self.directory, approval)
        return release, approval

    def release(self):
        return self.approved_release()[0]

    def remember_release(self, approval):
        # This history belongs to the host. A local rollback must not rewind it.
        if not catalog.check_history(self.directory, approval):
            atomic_json(self.directory / catalog.CHECKPOINT, catalog.checkpoint(approval))

    @staticmethod
    def approval_matches(pending, release, approval):
        return pending['release'] == release and pending.get('approval_sha256') == approval['sha256']

    def cache_operation(self, clean=False, reviewed=None):
        with self.locked_state() as (state, _, _):
            pending = state['pending'] is not None
            trial = state['trial'] is not None
            if clean:
                return self.downloads.clean(pending, reviewed, trial=trial)
            return self.downloads.plan(pending, trial=trial)

    def staging_plan(self, state, release, use_cache=True, application=None):
        active = state['active']
        previous = state['previous']
        current = state['generations'][active]['snapshot']
        target = release['snapshot'] if release else None
        same_generation = application is not None and not application['full_upgrade']
        if same_generation and release:
            target = current
        capacity = storage.estimate(self.directory, standalone(self.disk(active))['virtual-size'],
                                    self.home.stat().st_size, cache.CAPACITY if use_cache else 0)
        tracked = {self.disk(identifier).name for identifier in state['generations']}
        if state['pending'] and state['pending'].get('private_home'):
            tracked.add(self.private_home(state['pending']['id']).name)
        untracked = sorted(path.name for path in self.directory.iterdir() if path.name not in tracked
                           and re.fullmatch(r'(work-)?gen-[0-9a-f]{32}\.qcow2', path.name))
        allocated = 0 if previous is None else self.disk(previous).stat().st_blocks * 512
        blockers = []
        if target is None:
            blockers.append('release_unavailable')
        elif current == target and not same_generation:
            blockers.append('already_active')
        elif current != 'imported' and target < current:
            blockers.append('older_snapshot')
        if state['trial'] is not None:
            blockers.append('unconfirmed_boot')
        if state['pending'] is not None:
            blockers.append('existing_candidate')
        if capacity['insufficient_space']:
            blockers.append('insufficient_space')
        if untracked:
            blockers.append('untracked_images')
        return {'active': active, 'active_snapshot': current, 'target_snapshot': target,
                'previous': previous, 'previous_allocated_bytes': allocated, 'storage': capacity,
                'can_prepare': not blockers, 'prepare_blockers': blockers,
                'untracked_images': untracked, 'max_system_disks': 3,
                'activation_requires_replace_previous': previous is not None}

    def plan(self, use_cache=True):
        state = self.load()
        try:
            release, approval = self.approved_release()
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            return {**self.staging_plan(state, None, use_cache), 'release_error': str(exc)}
        return self.review_plan(state, release, approval, use_cache)

    def review_plan(self, state, release, approval, use_cache=True):
        pending = state['pending']
        app_plan = None
        if pending and 'application' in pending:
            import arch_managed_apps as applications
            app_plan = applications.transaction(state['generations'][state['active']],
                                                pending['release'], pending['application'])
            use_cache = use_cache and app_plan['full_upgrade']
        result = self.staging_plan(state, release, use_cache, application=app_plan)
        result['approval'] = approval
        if pending is not None:
            result['pending_phase'] = pending['phase']
            if 'application' in pending:
                result['application'] = pending['application']
                result['target_snapshot'] = state['generations'][pending['id']]['snapshot']
            result['can_activate'] = (pending['phase'] == 'ready' and self.source_matches(state)
                                      and self.approval_matches(pending, release, approval))
            if result['can_activate']:
                result['activation'] = 'activate --replace-previous' if state['previous'] else 'activate'
        return result

    @contextmanager
    def staging_home(self, identifier):
        path = self.private_home(identifier)
        clone(self.home, path, 'raw')
        try:
            yield path
        finally:
            if os.path.lexists(path):
                with vm.exclusive_image(path) as fd:
                    self.unlink_image(path, fd)

    @contextmanager
    def boot(self, disk, home, tag, uefi=False, offline=False, home_format='raw',
             headless=True, no_reboot=True, guarded=False, timeout=None, downloads=None, channel=None, *, cpus=2):
        with tempfile.TemporaryDirectory(prefix='managed-boot-', dir=self.directory) as name:
            work = Path(name)
            qmp = work / 'qmp.sock'
            firmware = vm.uefi_firmware(work) if uefi else None
            command = vm.qemu_command(disk, 'grub', headless=headless, qmp_path=qmp, firmware=firmware,
                                      no_reboot=no_reboot, cpus=cpus)
            command += ['-drive', f'file={str(home).replace(",", ",,")},format={home_format},if=virtio']
            if channel is not None:
                if home_format != 'raw' or downloads is not None:
                    raise RuntimeError('Update requests are only available during a normal desktop session')
                command += channel.devices(work)
            if downloads is not None:
                if home_format != 'qcow2' or not tag.startswith('prepare-'):
                    raise RuntimeError('The package cache is restricted to staging')
                command += ['-drive', f'file={str(downloads).replace(",", ",,")},format=raw,if=virtio']
            if offline:
                index = command.index('-nic')
                command[index + 1] = 'none'
            log = self.logs / f'arch-update-{tag}.log'
            with vm.Guest(command, log, timeout=timeout or self.timeout) as guest, ExitStack() as stack:
                while not qmp.exists():
                    if guest.process.poll() is not None or time.monotonic() >= guest.deadline:
                        raise RuntimeError(f'No update QMP socket; see {log}')
                    time.sleep(.1)
                guest.qmp = vm.QMP(qmp)
                if channel is not None:
                    stack.enter_context(channel.connect(work))
                try:
                    guest.wait_for_shell()
                except RuntimeError as error:
                    if guarded:
                        self.raise_boot_error(guest, error)
                    raise
                yield guest
                if channel is not None:
                    channel.collect(guest)

    def raise_boot_error(self, guest, error):
        if 'Kernel panic' in guest.content() or guest.process.poll() is None:
            if guest.qmp is not None:
                try:
                    guest.qmp.screenshot(self.previews / (guest.log.stem + '-failed.png'))
                except (OSError, RuntimeError):
                    pass
            raise BootFailure(str(error)) from error
        if guest.process.returncode == 0:
            raise BootCancelled('First boot was closed before confirmation') from error
        raise error  # Host/display/storage startup failures do not select another OS.

    @contextmanager
    def guarded_boot(self, tag='first-boot', headless=True, uefi=False, timeout=BOOT_TIMEOUT, offline=False,
                     channel=None):
        state = self.boot_selection()
        if state['trial'] is not None and state['trial']['phase'] == 'booting':
            state = self.recover_boot('interrupted_boot')
        identifier = state['active']
        display = graphics_check(state['generations'][identifier])
        cause = 'desktop_not_ready'
        nonce = self.begin_boot(state) if state['trial'] is not None else None
        confirmed = False
        try:
            with self.boot(self.disk(identifier), self.home, tag, uefi, offline,
                           headless=headless, no_reboot=False, guarded=nonce is not None, timeout=timeout,
                           channel=channel) as guest:
                if nonce is not None:
                    try:
                        guest.check(HOME_CHECK + BOOT_CHECK, 'NEKO_BOOT_READY_' + nonce)
                        if display:
                            cause = 'graphics_not_ready'
                            guest.check(display, 'NEKO_GRAPHICS_CONFIRMED_' + nonce)
                    except RuntimeError as error:
                        self.raise_boot_error(guest, error)
                    self.finish_boot(identifier, nonce)
                    print('Рабочий стол новой версии проверен. Предыдущая система сохранена для отката.', flush=True)
                else:
                    guest.check(HOME_CHECK + BOOT_CHECK + display, 'NEKO_RECOVERED_DESKTOP_READY')
                confirmed = True
                yield guest
        except BootFailure:
            if confirmed or nonce is None:
                raise
            # The Guest context has stopped QEMU before changing pointers or hashes.
            recovered = self.recover_boot(cause)
            fallback = graphics_check(recovered['generations'][recovered['active']])
            with self.boot(self.disk(recovered['active']), self.home, tag + '-recovered', uefi, offline,
                           headless=headless, no_reboot=False, timeout=timeout, channel=channel) as guest:
                guest.check(HOME_CHECK + BOOT_CHECK + fallback, 'NEKO_RECOVERED_DESKTOP_READY')
                yield guest  # One fallback attempt; an unhealthy fallback stops here.
        except BaseException:
            if nonce is not None and not confirmed:
                current = self.load(check_disks=False)['trial']
                if current is not None and (current['id'], current['nonce'], current['phase']) == (identifier, nonce, 'booting'):
                    self.finish_boot(identifier, nonce, cancelled=True)
            raise

    def install_helper(self, guest):
        for source, target in zip(HELPER_INPUTS, HELPERS):
            self.upload_script(guest, vm.read_regular(self.root / source), target)

    def install_app_client(self, guest):
        for source, target in zip(APP_INPUTS, APP_CLIENT):
            self.upload_script(guest, vm.read_regular(self.root / source), target)
        guest.check('sudo -n bash /usr/local/lib/nekoos/apps/build.sh\n'
                    'sudo -n install -Dm0644 /usr/local/lib/nekoos/apps/99-neko-update.rules '
                    '/etc/udev/rules.d/99-neko-update.rules\n'
                    'sudo -n install -Dm0644 /usr/local/lib/nekoos/apps/session.desktop '
                    '/etc/xdg/autostart/neko-session-apps.desktop', 'NEKO_MANAGED_CLIENT_READY')

    @staticmethod
    def mark_generation(guest, identifier):
        if not ID.fullmatch(identifier):
            raise RuntimeError('Invalid generation identifier')
        guest.check(f"printf '%s\\n' {identifier} | sudo -n tee /usr/share/nekoos/managed-generation >/dev/null\n"
                    f'test "$(cat /usr/share/nekoos/managed-generation)" = {identifier}', 'NEKO_GENERATION_READY')

    @staticmethod
    def upload_script(guest, payload, target):
        if target not in (*HELPERS, *APP_CLIENT, '/run/neko-package-qa', '/run/neko-stage-app'):
            raise RuntimeError('Unexpected helper destination')
        mode = '0644' if target in APP_CLIENT and target != '/usr/local/bin/neko-apps' else '0755'
        encoded = base64.b64encode(gzip.compress(payload, mtime=0)).decode('ascii')
        nonce = uuid.uuid4().hex
        path = '/run/neko-' + nonce
        guest.check(f"printf 'neko\\n' | sudo -S -p '' install -m 0600 /dev/null {path}.b64",
                    'NEKO_HELPER_BEGIN_' + nonce)
        for index, offset in enumerate(range(0, len(encoded), 1600)):
            chunk = encoded[offset:offset + 1600]
            guest.check(f"printf %s {shlex.quote(chunk)} | sudo -n tee -a {path}.b64 >/dev/null",
                        f'NEKO_HELPER_CHUNK_{index}_{nonce}')
        digest = hashlib.sha256(payload).hexdigest()
        script = (f'set -euo pipefail\numask 077\nbase64 -d {path}.b64 | gzip -dc > {path}\n'
                  f'echo "{digest}  {path}" | sha256sum --status -c -\n'
                  f'install -D -m {mode} {path} {target}\nrm -f -- {path}.b64 {path}')
        guest.check('sudo -n bash -c ' + shlex.quote(script) +
                    f'\ntest "$(sha256sum {target} | cut -d" " -f1)" = {digest}', 'NEKO_HELPER_READY_' + nonce)

    def run_transaction(self, guest, command, interrupt=False, progress=None):
        # A progress line from inside sudo does not mean the interactive shell
        # owns the terminal again. Only that shell can acknowledge completion.
        completed = 'NEKO_UPDATE_SHELL_' + uuid.uuid4().hex
        guest.send(f'if {shlex.join(command)} </dev/null; then {vm.marker_command(completed)}; '
                   f'else {vm.marker_command("ARCH_GUEST_FAILED")}; fi')
        if interrupt:
            guest.wait('NEKO_UPDATE_TRANSACTION_ACTIVE')
            guest.qmp.execute('quit')
            guest.process.wait(timeout=10)
            raise RuntimeError('QA interrupted a real ALPM transaction')
        try:
            if progress is None:
                guest.wait(completed)
            else:
                guest.wait(completed, observe=lambda text: progress(
                    'install' if 'NEKO_UPDATE_DOWNLOAD_READY' in text.splitlines() else 'download'))
        except RuntimeError as error:
            # Only the helper's machine-readable status is interpreted. Never
            # display arbitrary lines from an untrusted remote response here.
            failed = re.findall(r'^NEKO_PACKAGE_ERROR code=([a-z_-]+) package=([a-zA-Z0-9@_+.-]+)$',
                                guest.content(), re.M)
            if not failed:
                for marker, category in (
                    ('No network route', 'network'), ('Cannot synchronize the pinned', 'network'),
                    ('Archive database checksum', 'download-checksum'), ('Unsupported foreign package', 'dependency'),
                    ('Target is older than installed', 'dependency'), ('Package, size, repository', 'dependency'),
                ):
                    if re.search(r'^NEKO_(?:UPDATE|STAGE_APP)_ERROR: ' + re.escape(marker), guest.content(), re.M):
                        raise PackageFailure(category, str(error)) from error
                raise
            code, package = failed[-1]
            reasons = {'network': 'нет связи с архивами', 'not_found': 'файл не найден в архивах',
                       'http_unavailable': 'архивы временно недоступны', 'space': 'мало места в гостевой системе',
                       'local_write': 'ошибка записи файла', 'cache-checksum': 'нарушена целостность кэша',
                       'download-checksum': 'неверная сумма скачанного файла', 'tls_trust': 'ошибка проверки TLS',
                       'shared-checksum': 'повреждён кэш загрузок. После discard проверьте cache-plan',
                       'signature_invalid': 'подпись не прошла проверку', 'signature_missing': 'нет подписи'}
            reason = reasons.get(code, 'проверка пакета не пройдена')
            raise PackageFailure(code, f'{package} — {reason} ({code}). {error}') from error
        if 'NEKO_UPDATE_PREPARED' not in guest.content().splitlines():
            raise RuntimeError('Update command exited without confirming preparation')

    def facts(self, guest):
        guest.check('printf "NEKO_FACT_KERNEL=%s\\n" "$(uname -r)"\n'
                    'printf "NEKO_FACT_PACKAGES=%s\\n" "$(pacman -Q | sha256sum | cut -d\" \" -f1)"', 'NEKO_FACTS_READY')
        facts = dict(re.findall(r'^NEKO_FACT_(KERNEL|PACKAGES)=([^\n]+)$', guest.content(), re.M))
        if set(facts) != {'KERNEL', 'PACKAGES'} or SHA.fullmatch(facts['PACKAGES']) is None:
            raise RuntimeError('Missing guest release facts')
        return facts

    def import_vm(self):
        with vm.file_lock(self.root / 'out/arch/disks/.run-lock'):
            verified = vm.verify_images(self.root)
            original = self.root / 'out/arch/disks/system.qcow2'
            source = vm.prepare_persistent(self.root, verified)[0] if os.path.lexists(original) else None
            before = vm.sha256_file(source) if source is not None else None
            self.initialize(verified, source)
            if source is not None and vm.sha256_file(source) != before:
                raise RuntimeError('Original VM changed during import')

    def initialize(self, verified, source=None):
        if os.path.lexists(self.state_path) or os.path.lexists(self.home) or any(self.directory.glob('gen-*.qcow2')):
            raise RuntimeError('Managed VM already exists or initialization was interrupted; preserving it')
        self.require_space()
        identifier = 'gen-' + uuid.uuid4().hex
        root_disk = self.disk(identifier)
        images = verified[0]
        if verified[2] != 'grub':
            raise RuntimeError('Managed updates require the GPT/GRUB image')
        clone(source or images / 'system-template.img', root_disk, 'qcow2' if source else 'raw')
        with self.home.open('xb') as stream:
            stream.truncate(8 * 1024**3)
        self.home.chmod(0o600)
        subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-L', 'NEKO_HOME', str(self.home)], check=True)
        with self.boot(root_disk, self.home, 'init', offline=True) as guest:
            guest.check(MIGRATE, 'NEKO_HOME_IMPORTED')
            self.install_helper(guest)
            self.install_app_client(guest)
            self.mark_generation(guest, identifier)
            guest.check(HOME_CHECK, 'NEKO_HOME_READY')
            facts = self.facts(guest)
            guest.poweroff()
        self.health(identifier, self.home, 'init-verify')
        self.save({'format': 2, 'active': identifier, 'previous': None, 'pending': None,
                   'trial': None, 'last_recovery': None,
                   'generations': {identifier: {'snapshot': 'imported', 'seal': None, 'facts': facts}}})
        print('NEKO_MANAGED_INIT_PASSED: copied system, separate home; original VM retained', flush=True)

    def health(self, identifier, home, tag, uefi=False, extra='', home_format='raw', *, release=None, samples=None):
        with self.boot(self.disk(identifier), home, tag, uefi, offline=not release, home_format=home_format) as guest:
            guest.check(HOME_CHECK + vm.SYSTEM_CHECK + BOOT_CHECK + '\n' + extra,
                        'NEKO_MANAGED_HEALTH_READY')
            if release:
                release_network(guest, release)
            else:
                vm.check_network(guest)
            guest.qmp.screenshot(self.previews / f'arch-update-{tag}.png')
            facts = self.facts(guest)
            if samples is not None:
                samples.append(vm.guest_storage(guest, tag))
            guest.poweroff()
        return facts

    def stage_guest(self, identifier, private_home, release, checkpoint, *, downloads, cache_id, change, fault, progress):
        """Prepare and check a private pair of disks. Installed profiles use their own boot protocol."""
        if change:
            import arch_managed_apps as applications

        checkpoint('startup')
        with self.boot(self.disk(identifier), private_home, 'prepare-' + (fault or 'normal'),
                       offline=fault == 'offline', home_format='qcow2', downloads=downloads) as guest:
            guest.check(HOME_CHECK, 'NEKO_STAGE_HOME_READY')
            self.install_helper(guest)
            self.mark_generation(guest, identifier)
            if change:
                self.install_app_client(guest)
                try:
                    guest.check(applications.check_before(change), 'NEKO_APP_BEFORE_READY')
                except RuntimeError as error:
                    if re.search(r'^NEKO_APP_PIN_CONFLICT ', guest.content(), re.M):
                        raise PackageFailure('pin', str(error)) from error
                    raise PackageFailure('inventory', str(error)) from error
            token = uuid.uuid4().hex
            guest.check(f'printf %s {token} | sudo -n tee /run/neko-update-staging >/dev/null', 'NEKO_STAGING_READY')
            command = ['sudo', '-n', '/usr/local/bin/neko-update', 'prepare', token, release['snapshot'],
                       release['databases']['core'], release['databases']['extra']]
            if fault == 'wrong-pin':
                command[-1] = '0' * 64
            if cache_id is not None:
                command.append(cache_id)
            if change and not change['full_upgrade']:
                self.upload_script(guest, vm.read_regular(self.root / 'tools/arch_stage_app.sh'),
                                   '/run/neko-stage-app')
                command = applications.command(token, change, release)
            if fault in ('primary-down', 'archives-down'):
                # systemd-resolved reads the guest-wide hosts file, even when
                # its client is in a private mount namespace.
                blocked = ['archive.archlinux.org']
                if fault == 'archives-down':
                    blocked.append('umea.archive.pkgbuild.com')
                hosts = ' '.join(blocked)
                guest.check("sudo -n cp -p /etc/hosts /run/neko-qa-hosts\n"
                            f"printf '127.0.0.1 {hosts}\\n::1 {hosts}\\n' | "
                            "sudo -n tee -a /etc/hosts >/dev/null\n"
                            f"for host in {hosts}; do\n"
                            "  attempt=0\n"
                            "  while :; do\n"
                            "    addresses=$(getent ahostsv4 \"$host\" | awk '{print $1}' | sort -u) || addresses=''\n"
                            "    if test \"$addresses\" = 127.0.0.1; then break; fi\n"
                            "    attempt=$((attempt + 1))\n"
                            "    printf 'NEKO_QA_WAITING_FOR_RESOLVER %s %s\\n' \"$host\" \"$addresses\"\n"
                            "    test \"$attempt\" -lt 30; sleep 1\n"
                            "  done\n"
                            "done", 'NEKO_QA_HOSTS_READY')
            if progress and progress('download'):
                guest.poweroff(timeout=150)
                raise PrepareCancelled('Подготовка остановлена до установки пакетов.')
            self.run_transaction(guest, command, interrupt=fault == 'interrupt', progress=progress)
            if change:
                guest.check(applications.check_after(change), 'NEKO_APP_AFTER_READY')
            if fault == 'primary-down':
                guest.check("sudo -k\nprintf 'neko\\n' | sudo -S -p '' cp -p /run/neko-qa-hosts /etc/hosts\n"
                            'cmp /run/neko-qa-hosts /etc/hosts', 'NEKO_QA_HOSTS_RESTORED')
            if progress:
                progress('shutdown')
            # Permit one normal systemd stop timeout after package hooks.
            # The guest still has to acknowledge a clean power-off.
            guest.poweroff(timeout=150)
        extra = applications.health_check(change) if change else ''
        release_check = release if not change or change['full_upgrade'] else None
        checkpoint('bios')
        facts = self.health(identifier, private_home, 'candidate', extra=extra, home_format='qcow2',
                            release=release_check)
        # Second firmware gate uses the same isolated home, never real user data.
        checkpoint('uefi')
        uefi_facts = self.health(identifier, private_home, 'candidate-uefi', uefi=True, extra=extra,
                                 home_format='qcow2', release=release_check)
        if uefi_facts != facts:
            raise RuntimeError('BIOS and UEFI disagree on package or kernel versions')
        if change and facts['PACKAGES'] != change['after_sha256']:
            raise RuntimeError('Unexpected packages after application transaction')
        return facts

    @contextmanager
    def staging_transaction(self, state):
        # A partial clone may fill the filesystem. Discard must still be able
        # to atomically save state *before* unlinking the failed generation.
        # Reserve real blocks on the same filesystem. An anonymous fd is
        # released even if this process is killed, without a stale lock file.
        published = False
        try:
            with tempfile.TemporaryFile(dir=self.directory) as reserve:
                size = max(256 * 1024, len(json.dumps(state, indent=2)) * 4)
                try:
                    os.posix_fallocate(reserve.fileno(), 0, size)
                except OSError as error:
                    if error.errno not in (errno.ENOSYS, errno.EOPNOTSUPP):
                        raise
                    for offset in range(0, size, 65536):
                        reserve.write(os.urandom(min(65536, size - offset)))
                    reserve.flush()
                    os.fsync(reserve.fileno())
                self.save(state)
                published = True
                yield
        except BaseException:
            if published:
                state['pending']['phase'] = 'failed'
                self.save(state)
            raise

    def prepare(self, fault=None, use_cache=True, application=None, *, progress=None, reviewed_approval=None,
                compact=False):
        def checkpoint(phase):
            # Never interrupt an in-flight ALPM operation or kill a running
            # guest on cancellation. Stop only with the staging VM powered off.
            if progress and progress(phase):
                raise PrepareCancelled('Подготовка остановлена. Активная система не менялась.')

        checkpoint('review')
        state = self.load()
        self.ensure_confirmed(state)
        if state['pending'] is not None:
            raise RuntimeError('A candidate already exists; activate it or discard it before preparing another')
        release, approval = self.approved_release()
        if reviewed_approval is not None and reviewed_approval != approval['sha256']:
            raise RuntimeError('Release changed after review')
        change = None
        if application is not None:
            import arch_managed_apps as applications
            change = applications.transaction(state['generations'][state['active']], release, application)
            if not change['change'] or fault:
                raise RuntimeError('Expected a pending application change')
            use_cache = use_cache and change['full_upgrade']
        plan = self.staging_plan(state, release, use_cache, application=change)
        if 'already_active' in plan['prepare_blockers']:
            raise RuntimeError('This snapshot is already active')
        if 'older_snapshot' in plan['prepare_blockers']:
            raise RuntimeError('This snapshot is older than the active system. Use rollback.')
        if plan['untracked_images']:
            raise RuntimeError('Review untracked images shown by plan before creating another generation')
        self.require_space(plan['storage'])
        identifier = 'gen-' + uuid.uuid4().hex
        if (identifier in state['generations'] or os.path.lexists(self.disk(identifier))
                or os.path.lexists(self.private_home(identifier))):
            raise RuntimeError('Unexpected existing generation or temporary disk')
        checkpoint('source')
        original_root = vm.sha256_file(self.disk(state['active']))
        original_home = vm.sha256_file(self.home)
        checkpoint('copy')
        self.remember_release(approval)
        state['generations'][identifier] = {'snapshot': plan['target_snapshot'], 'seal': None, 'facts': {}}
        state['pending'] = {'id': identifier, 'phase': 'preparing', 'release': release, 'private_home': True,
                            'approval_sha256': approval['sha256'],
                            'source': {'id': state['active'], 'sha256': original_root}}
        if change:
            state['pending']['application'] = dict(application)
        with self.staging_transaction(state):
            downloads, cache_id = self.downloads.prepare() if use_cache else (None, None)
            clone(self.disk(state['active']), self.disk(identifier), compact=compact)
            with self.staging_home(identifier) as private_home:
                facts = self.stage_guest(identifier, private_home, release, checkpoint, downloads=downloads,
                                         cache_id=cache_id, change=change, fault=fault, progress=progress)
            del state['pending']['private_home']
            # Only a driver-aware transaction returns this separate boot proof.
            # An ordinary package update cannot drop a required capability.
            facts = dict(facts)
            record = state['generations'][identifier]
            if 'GRAPHICS' in facts:
                record['graphics'] = facts.pop('GRAPHICS')
            require_graphics_transition(state['generations'][state['active']], record)
            checkpoint('seal')
            if vm.sha256_file(self.disk(state['active'])) != original_root or vm.sha256_file(self.home) != original_home:
                raise RuntimeError('Staging unexpectedly changed active system or home')
            subprocess.run(['qemu-img', 'check', '-q', '-f', 'qcow2', str(self.disk(identifier))], check=True)
            state['generations'][identifier]['seal'] = vm.sha256_file(self.disk(identifier))
            state['generations'][identifier]['facts'] = facts
            checkpoint('finish')
            state['pending']['phase'] = 'ready'
            self.save(state)
            action = 'application candidate' if change else 'signed full upgrade'
            print(f'NEKO_UPDATE_READY: {action}, BIOS+UEFI {self.readiness_target} tested, '
                  'active system/home unchanged', flush=True)

    def activate(self, replace_previous=False):
        with self.locked_state() as (state, locks, _):
            if state['pending'] is None or state['pending']['phase'] != 'ready':
                raise RuntimeError('Only a completely tested candidate may be activated')
            require_graphics_transition(state['generations'][state['active']],
                                        state['generations'][state['pending']['id']])
            retired = state['previous']
            if retired is not None and not replace_previous:
                raise RuntimeError('A recovery generation is retained. Review plan before activate --replace-previous')
            if retired is None and replace_previous:
                raise RuntimeError('No previous generation to replace. Use activate.')
            if not self.source_matches(state):
                raise RuntimeError('Source system changed or has no recorded digest. '
                                   'Keep using it or run discard and prepare before activation.')
            release, approval = self.approved_release()
            if not self.approval_matches(state['pending'], release, approval):
                raise RuntimeError('Missing or changed release approval. Run discard and prepare before activation.')
            self.remember_release(approval)
            previous = state['active']
            state['generations'][previous]['seal'] = state['pending']['source']['sha256']
            state['active'] = state['pending']['id']
            state['previous'] = previous
            state['pending'] = None
            state['trial'] = self.new_trial(state)
            if retired is not None:
                del state['generations'][retired]
            self.save(state)  # All roots and the current HOME remain locked until durable.
            if retired is not None:
                try:
                    self.unlink_image(self.disk(retired), locks['previous'])
                except (RuntimeError, OSError) as exc:
                    raise RuntimeError(f'Selection committed. Check plan for leftover {retired} before staging again.') from exc
        print('NEKO_UPDATE_ACTIVATED: previous system retained; home was not switched', flush=True)

    def rollback(self):
        with self.locked_state() as (state, _, _):
            if state['pending'] is not None or state['previous'] is None:
                raise RuntimeError('Rollback requires a retained generation and no pending transaction')
            state['generations'][state['active']]['seal'] = vm.sha256_file(self.disk(state['active']))
            state['active'], state['previous'] = state['previous'], state['active']
            state['trial'] = self.new_trial(state)
            self.save(state)
        print('NEKO_UPDATE_ROLLED_BACK: previous system selected; current home retained', flush=True)

    def discard(self):
        with self.locked_state(allow_damaged_copy=True) as (state, locks, _):
            if state['pending'] is None:
                raise RuntimeError('No pending transaction')
            identifier = state['pending']['id']
            self.remove_generation(state, 'pending', identifier, locks['pending'])
            if locks.get('scratch') is not None:
                self.unlink_image(self.private_home(identifier), locks['scratch'])

    def unlink_image(self, path, fd):
        vm.verify_locked_path(path, fd)
        path.unlink()
        vm.sync_directory(path.parent)

    def remove_generation(self, state, role, identifier, fd):
        path = self.disk(identifier)
        # A failed copy can be missing or too short for qemu-img info. Never
        # unlink a replacement that appeared after we checked for a missing file.
        state[role] = None
        del state['generations'][identifier]
        self.save(state)
        if fd is not None:
            self.unlink_image(path, fd)

    def forget_previous(self):
        with self.locked_state(allow_damaged_copy=True) as (state, locks, issues):
            self.ensure_confirmed(state)
            if state['previous'] is None:
                raise RuntimeError('No retained generation')
            if state['pending'] is not None and not any(i['role'] == 'previous' for i in issues):
                raise RuntimeError('Keep the fallback during staging. Use activate --replace-previous when ready.')
            self.remove_generation(state, 'previous', state['previous'], locks['previous'])

    def run(self, headless=False, uefi=False, timeout=BOOT_TIMEOUT):
        state = self.boot_selection()
        if state['trial'] is not None:
            print('Проверяю первый запуск. Журнал: build/logs/arch-update-first-boot.log', flush=True)
            if headless:
                print('При первом запуске консоль занята проверкой. Для обычной консоли запустите VM повторно после подтверждения.', flush=True)
            with self.guarded_boot(headless=headless, uefi=uefi, timeout=timeout) as guest:
                guest.process.wait()
            return
        with tempfile.TemporaryDirectory(prefix='managed-run-', dir=self.directory) as name:
            firmware = vm.uefi_firmware(Path(name)) if uefi else None
            command = vm.qemu_command(self.disk(state['active']), 'grub', headless=headless, firmware=firmware)
            command += ['-drive', f'file={str(self.home).replace(",", ",,")},format=raw,if=virtio']
            vm.run_vm(command, headless, self.root)

    def verify(self, uefi=False, timeout=BOOT_TIMEOUT):
        with self.guarded_boot(tag='verify-boot', uefi=uefi, timeout=timeout) as guest:
            guest.qmp.screenshot(self.previews / 'arch-verified-boot.png')
            guest.poweroff()
        print('NEKO_MANAGED_BOOT_VERIFIED', flush=True)


def check_rollback(manager, before, checks, *, samples=None):
    """Prove that the public guarded selection, including its next boot, works."""
    wanted, other = before['previous'], before['active']
    if not wanted or before['trial'] is not None or before['pending'] is not None:
        raise RuntimeError('Expected a confirmed update and a retained recovery generation')
    expected = before['generations'][wanted]['facts']

    def selected(armed=False, guest_running=False):
        state = manager.load(check_disks=not guest_running)
        if (state['active'] != wanted or state['previous'] != other or state['pending'] is not None
                or state['last_recovery'] != before['last_recovery']):
            raise RuntimeError('Wrong rollback selection or unexpected automatic recovery')
        trial = state['trial']
        if armed:
            if not trial or trial['id'] != wanted or trial['previous'] != other or trial['phase'] != 'armed':
                raise RuntimeError('Manual rollback did not arm the selected first boot')
        elif trial is not None:
            raise RuntimeError('Rollback did not confirm the selected first boot')

    manager.rollback()
    selected(armed=True)
    evidence = {}
    for tag, uefi in (('rollback', True), ('rollback-repeat', False)):
        with manager.guarded_boot(tag=tag, uefi=uefi, offline=True) as guest:
            selected(guest_running=True)
            guest.check(HOME_CHECK + checks, 'NEKO_ROLLBACK_FILES_READY')
            facts = manager.facts(guest)
            if facts != expected:
                raise RuntimeError('Rollback did not restore the original kernel and package versions')
            guest.qmp.screenshot(manager.previews / f'arch-update-{tag}.png')
            if samples is not None:
                samples.append(vm.guest_storage(guest, tag))
            guest.poweroff()
        selected()
        evidence['uefi' if uefi else 'bios'] = {'selected': wanted, 'facts': facts,
                                                'confirmed': True, 'both_files_verified': True}
    return evidence


def copy_evidence(disk, compact):
    """Distinguish a compressed image from a header that merely allows zstd."""
    meta = vm.safe_regular(disk)
    info = standalone(disk)
    algorithm = info['format-specific']['data']['compression-type']
    regions = json.loads(subprocess.check_output(
        ['qemu-img', 'map', '-f', 'qcow2', '--output=json', disk], timeout=120))
    compressed = sum(row['length'] for row in regions if row.get('compressed') is True)
    if (algorithm != ('zstd' if compact else 'zlib') or bool(compressed) != compact
            or sum(row['length'] for row in regions) != info['virtual-size']
            or any(row['depth'] != 0 for row in regions)):
        raise RuntimeError('Unexpected independent system copy format')
    return dict(method='zstd' if compact else 'plain', virtual_bytes=info['virtual-size'],
                compressed_logical_bytes=compressed, allocated_bytes=meta.st_blocks * 512)


def test_updates(root=ROOT, timeout=1200, *, compact=False):
    inputs = {name: vm.sha256_file(root / name) for name in (
        'tools/arch_update.py', 'tools/arch_storage.py', 'tools/arch_cache.py', 'tools/arch_vm.py', *HELPER_INPUTS,
        *APP_INPUTS, *catalog.INPUTS)}
    label = 'arch-update-compact-summary.json' if compact else 'arch-update-test-summary.json'
    report = root / 'build/logs' / label
    atomic_json(report, {'result': 'running'})
    verified = vm.verify_images(root)
    work_parent = vm.safe_directory(root / 'build/arch-update', create=True)
    with tempfile.TemporaryDirectory(prefix='qa-', dir=work_parent) as name:
        manager = Manager(root, Path(name), timeout)
        manager.initialize(verified)
        state = manager.load()
        old = state['active']
        digest = hashlib.sha256(NOTE.encode()).hexdigest()
        write = f'printf %s {shlex.quote(NOTE)} > {HOME_FILE}\n'
        check = f'test -O {HOME_FILE}; test "$(sha256sum {HOME_FILE} | cut -d\" \" -f1)" = {digest}\n'
        samples = []
        manager.health(old, manager.home, 'data-before', extra=write + check, samples=samples)
        root_hash, home_hash = vm.sha256_file(manager.disk(old)), vm.sha256_file(manager.home)
        expected_errors = {
            'offline': 'NEKO_UPDATE_ERROR: No network route;',
            'archives-down': 'NEKO_UPDATE_ERROR: Cannot synchronize the pinned archive databases.',
            'wrong-pin': 'NEKO_UPDATE_ERROR: Archive database checksum differs from the pinned release.',
        }
        for fault in (*expected_errors, 'interrupt'):
            try:
                manager.prepare(fault=fault, use_cache=False, compact=compact)
            except RuntimeError as error:
                if manager.load()['pending']['phase'] != 'failed':
                    raise
                if fault == 'interrupt' and str(error) != 'QA interrupted a real ALPM transaction':
                    raise RuntimeError('The interruption test did not reach an ALPM upgrade') from error
                if fault in expected_errors:
                    serial = (manager.logs / f'arch-update-prepare-{fault}.log').read_text(errors='replace')
                    if expected_errors[fault] not in serial or 'NEKO_UPDATE_DOWNLOAD_READY' in serial:
                        raise RuntimeError(f'Unexpected failure point for {fault}') from error
                print(f'Expected failure ({fault}): {error}', flush=True)
            else:
                raise RuntimeError(f'{fault} unexpectedly succeeded')
            if manager.load()['active'] != old or vm.sha256_file(manager.disk(old)) != root_hash or vm.sha256_file(manager.home) != home_hash:
                raise RuntimeError('A failed transaction modified active system or user data')
            manager.discard()
        manager.prepare(fault='primary-down', compact=compact)
        serial = (manager.logs / 'arch-update-prepare-primary-down.log').read_text(errors='replace')
        if not re.search(r"failed retrieving file '[^']+\.db' from archive\.archlinux\.org", serial):
            raise RuntimeError('Expected a real primary archive download failure')
        staged = manager.load()
        candidate = staged['pending']['id']
        if staged['generations'][candidate]['facts']['PACKAGES'] == staged['generations'][old]['facts']['PACKAGES']:
            raise RuntimeError('QA release did not actually update packages')
        details = copy_evidence(manager.disk(candidate), compact)
        manager.activate()
        create_after = r'''desktop_environment
wmctrl -xa Thunar
'''
        with manager.guarded_boot(tag='activated') as guest:
            guest.check(HOME_CHECK + vm.DESKTOP_CHECK + check + create_after, 'NEKO_ACTIVATED_DESKTOP_READY')
            vm.check_network(guest, strict=True)
            guest.qmp.key('ctrl-shift-n'); time.sleep(.7)
            guest.qmp.type_ascii('after-update'); guest.qmp.key('ret')
            guest.check('attempt=0\nwhile ! test -d "$HOME/after-update"; do\n'
                        'attempt=$((attempt+1)); test "$attempt" -lt 30; sleep 1\ndone\n'
                        f'printf %s {shlex.quote(NOTE)} > {AFTER_FILE}\n', 'NEKO_AFTER_UPDATE_DATA_READY')
            samples.append(vm.guest_storage(guest, 'activated'))
            guest.poweroff()
        selected = manager.load()
        if (selected['active'] != candidate or selected['previous'] != old
                or selected['trial'] is not None or selected['last_recovery'] != staged['last_recovery']):
            raise RuntimeError('The updated generation did not confirm its first desktop boot')
        rollback = check_rollback(manager, selected, check +
                                  f'test -O {AFTER_FILE}; test "$(sha256sum {AFTER_FILE} | cut -d\" \" -f1)" = {digest}\n',
                                  samples=samples)
        if any(s['shared_volume'] for s in samples):
            raise RuntimeError('Expected an independent HOME during update and rollback')
        summary = {'result': 'passed', 'system_copy': details, 'source_packages': staged['generations'][old]['facts'],
                   'updated_packages': staged['generations'][candidate]['facts'],
                   'snapshot': manager.release()['snapshot'], 'offline_preserved_active': True,
                   'interrupted_alpm_preserved_active': True, 'home_survived_update_and_rollback': True,
                   'primary_archive_outage_updated': True, 'both_archives_down_preserved_active': True,
                   'wrong_database_pin_preserved_active': True,
                   'post_update_gui_file_survived_rollback': True, 'candidate_bios_uefi': True,
                   'guarded_manual_rollback': rollback, 'guest_storage': samples,
                   'unchanged_active_sha256_after_failures': root_hash,
                   'unchanged_home_sha256_after_failures': home_hash,
                   'persistent_test_file_sha256': digest, 'validation_inputs_sha256': inputs}
        if inputs != {name: vm.sha256_file(root / name) for name in inputs}:
            raise RuntimeError('Update sources changed while QA was running; rerun the test')
        atomic_json(report, summary)
    print('NEKO_MANAGED_UPDATE_TEST_PASSED', flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', choices=('init', 'status', 'plan', 'check-release', 'prepare', 'activate', 'rollback', 'discard',
                                        'forget-previous', 'run', 'verify', 'center', 'test', 'test-boot', 'test-disks', 'test-chain',
                                        'test-packages', 'test-apps', 'test-center', 'test-window', 'test-flatpak',
                                        'cache-plan', 'clean-cache', 'test-cache', 'test-space', 'test-cache-window'))
    parser.add_argument('--no-cache', action='store_true', help='skip the separate download image for this preparation')
    parser.add_argument('--compact', action='store_true',
                        help='compress only a new system copy with Zstandard, keeping the full space reserve')
    parser.add_argument('--confirm-cache', metavar='CONFIRMATION',
                        help='confirm exactly the download image shown by cache-plan')
    parser.add_argument('--replace-previous', action='store_true',
                        help='retire the oldest recovery disk only after committing activation')
    parser.add_argument('--summary', action='store_true', help='show the update plan in plain language')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--uefi', action='store_true')
    parser.add_argument('--timeout', type=int, help='seconds per guest boot, 360 for run/verify, 1200 for staging')
    args = parser.parse_args(argv)
    if sys.platform != 'linux' or os.geteuid() == 0 or str(ROOT).startswith('/mnt/'):
        parser.error('use an ordinary user in the native Linux workspace')
    if args.timeout is None:
        args.timeout = BOOT_TIMEOUT if args.action in ('run', 'verify') else 1200
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    if args.no_cache and args.action not in ('prepare', 'plan'):
        parser.error('--no-cache is valid only with prepare or plan')
    if args.compact and args.action not in ('plan', 'prepare', 'test', 'test-space'):
        parser.error('--compact is valid only with plan, prepare, test or test-space')
    if args.confirm_cache is not None and (args.action != 'clean-cache' or
                                           not re.fullmatch('[a-f0-9]{64}', args.confirm_cache)):
        parser.error('pass the confirmation from cache-plan only with clean-cache')
    if args.replace_previous and args.action != 'activate':
        parser.error('--replace-previous is valid only with activate')
    if args.summary and args.action != 'plan':
        parser.error('--summary is valid only with plan')
    if args.action not in ('run', 'verify') and (args.uefi or args.headless):
        parser.error('only run accepts display/firmware flags; update tests are always headless BIOS+UEFI')
    if args.action == 'check-release':
        release, approval = catalog.verify(ROOT)
        print(json.dumps({'release': release, 'approval': approval}, indent=2))
        return
    if args.action == 'test-space':
        from arch_space_test import test_space
        test_space(ROOT, compact=args.compact)
        return
    for tool in ('qemu-img', 'qemu-system-x86_64', 'mkfs.ext4'):
        if shutil.which(tool) is None:
            raise RuntimeError(f'Missing host tool: {tool}')
    if args.action == 'center':
        import arch_update_window
        arch_update_window.run(ROOT, args.timeout)
        return
    with vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True), vm.file_lock(ROOT / 'out/arch/.managed.lock'):
        if args.action == 'test':
            test_updates(ROOT, args.timeout, compact=args.compact)
            return
        if args.action == 'test-boot':
            from arch_boot_test import test_boot_guard
            test_boot_guard(ROOT)
            return
        if args.action == 'test-disks':
            from arch_disk_test import test_disk_guards
            test_disk_guards(ROOT)
            return
        if args.action == 'test-chain':
            from arch_chain_test import test_chain
            test_chain(ROOT, args.timeout)
            return
        if args.action == 'test-packages':
            from arch_package_test import test_packages
            test_packages(ROOT, args.timeout)
            return
        if args.action in ('test-apps', 'test-center'):
            from arch_managed_apps_test import test_managed_apps
            test_managed_apps(ROOT, args.timeout, center=args.action == 'test-center')
            return
        if args.action in ('test-window', 'test-flatpak', 'test-cache-window'):
            from arch_update_window_test import test_window
            test_window(ROOT, args.timeout, flatpak=args.action == 'test-flatpak',
                        cache=args.action == 'test-cache-window')
            return
        if args.action == 'test-cache':
            from arch_cache_test import test_cache
            test_cache(ROOT, args.timeout)
            return
        manager = Manager(timeout=args.timeout)
        if args.action == 'init':
            manager.import_vm()
        elif args.action == 'status':
            print(json.dumps(manager.status(), indent=2, ensure_ascii=False))
        elif args.action == 'plan':
            plan = manager.plan(use_cache=not args.no_cache)
            if args.compact:
                # This describes a request for the next preparation. It changes no
                # defaults and never claims the existing candidate is compressed.
                plan['requested_system_copy'] = 'zstd'
            print(storage.describe(plan) if args.summary else json.dumps(plan, indent=2, ensure_ascii=False))
        elif args.action in ('cache-plan', 'clean-cache'):
            print(json.dumps(manager.cache_operation(clean=args.action == 'clean-cache',
                                                     reviewed=args.confirm_cache), indent=2))
        elif args.action == 'prepare':
            manager.prepare(use_cache=not args.no_cache, compact=args.compact)
        elif args.action == 'activate':
            manager.activate(replace_previous=args.replace_previous)
        elif args.action == 'run':
            manager.run(args.headless, args.uefi, timeout=args.timeout)
        elif args.action == 'verify':
            manager.verify(args.uefi, timeout=args.timeout)
        elif args.action == 'forget-previous':
            manager.forget_previous()
        else:
            getattr(manager, args.action)()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f'NEKO_MANAGED_UPDATE_FAILED: {error}', file=sys.stderr)
        sys.exit(1)
