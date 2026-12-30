#!/usr/bin/env python3
"""Exercise Xfce settings on an isolated managed VM. Audio output goes only to test files."""
import argparse
import array
import base64
from contextlib import contextmanager
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import uuid

import arch_disk_test as disk_test
import arch_inventories as inventories
import arch_update as update
import arch_vm as vm
from arch_workstation_guest import FIRST, SECOND, REGION, UNITS

ROOT = vm.ROOT
PREFIX = 'arch-workstation'
HELPER = ROOT / 'tools/arch_workstation_guest.py'
ACTIONS = ('session', 'enable', 'mixer', 'first', 'quiet', 'loud', 'mute', 'play', 'offline', 'online',
           'beforelock', 'locked', 'prompt', 'cancelled', 'unlocked',
           'settings', 'screens', *(verb + str(i) for i in range(4) for verb in ('edit', 'saved')))
STAGES = ('initial', 'rebooted', 'updated', 'returned')


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


class Playback:
    """Temporary QEMU attachments use the manager's private per-boot directory."""
    def devices(self, work):
        self.paths = [work / f'playback-{slot}.wav' for slot in (0, 1)]
        args = []
        for slot, path in enumerate(self.paths):
            require(not os.path.lexists(path), 'Playback capture already exists')
            args.extend(vm.audio_device('wav,path=' + str(path).replace(',', ',,'), slot))
        return args

    @contextmanager
    def connect(self, work):
        require(all(p.parent == work for p in self.paths), 'Unexpected audio capture folder')
        yield

    def collect(self, guest):
        require(guest.process.poll() == 0 and all(p.is_file() for p in self.paths),
                'Playback capture was interrupted before shutdown')

    def play(self, guest):
        start = [max(44, path.stat().st_size) for path in self.paths]
        status = observe(guest, 'play')
        status['pcm'] = [samples(path, offset) for path, offset in zip(self.paths, start)]
        return status


def samples(path, offset):
    """Read only new complete s16le stereo frames from the WAV backend of this test VM."""
    with path.open('rb') as stream:
        header = stream.read(44)
        if not header and offset == 44:
            # The WAV backend may have a buffered header until first use.
            return dict(frames=0, peak=0, audible_frames=0, rms=0)
        require(header[:4] == b'RIFF' and header[8:16] == b'WAVEfmt ' and header[36:40] == b'data'
                and struct.unpack_from('<HHI', header, 20) == (1, 2, 44100)
                and struct.unpack_from('<H', header, 34)[0] == 16, 'Unexpected QEMU PCM format')
        stream.seek(offset)
        chunk = stream.read(4 * 1024**2 + 1)
    require(len(chunk) <= 4 * 1024**2 and len(chunk) % 4 == 0, 'Invalid playback interval')
    signal = array.array('h', chunk)
    if sys.byteorder == 'big':
        signal.byteswap()
    # Include the onset transient in the peak measurement. Compare sustained
    # levels using RMS, excluding only the variable silent padding around the tone.
    active = [v for v in signal[::2] if abs(v) > 24]
    rms = math.isqrt(sum(v * v for v in active) // len(active)) if active else 0
    return {'frames': len(signal) // 2, 'peak': max(map(abs, signal), default=0),
            'audible_frames': len(active), 'rms': rms}


def deliver(guest):
    payload = vm.read_regular(HELPER)
    blob = '\n'.join(textwrap.wrap(base64.b64encode(payload).decode('ascii'), 768))
    guest.check(f"""test "$(id -u)" = 1000
test "$(findmnt -rn -o SOURCE,FSTYPE /home)" = '/dev/vdb ext4'
umask 077
set -C
base64 -d > /run/user/1000/neko-workstation.py <<'DATA'
{blob}
DATA
echo '{hashlib.sha256(payload).hexdigest()}  /run/user/1000/neko-workstation.py' | sha256sum -c -
""", 'NEKO_WORKSTATION_DELIVERED')


def observe(guest, action):
    require(action in ACTIONS, 'Unexpected operation')
    tag = uuid.uuid4().hex
    marker = f'NEKO_SETTINGS_{tag}'
    guest.check('desktop_environment\nexport LC_ALL=C.UTF-8\n'
                f'python3 -IB /run/user/1000/neko-workstation.py {action} {tag}', marker)
    prefix = 'NEKO_WORKSTATION ' + tag + ' '
    lines = [line for line in guest.content().splitlines() if line.startswith(prefix)]
    require(len(lines) == 1, 'Expected one observation for ' + action)
    return vm.parse_json(lines[0][len(prefix):], action)


def verify_sound(audio):
    require(set(audio) == {'first', 'quiet', 'loud', 'muted', 'again'}, 'Missing playback step')
    for test, device, volume, muted in (('first', 0, 75, False), ('quiet', 1, 35, False),
                                        ('loud', 1, 75, False), ('muted', 1, 75, True),
                                        ('again', 1, 75, False)):
        row = audio[test]
        expected = (FIRST, SECOND)
        require(len(row['outputs']) == 2 and all(card in row['outputs'][i] for i, card in enumerate(expected))
                and row['default'] == expected[device] and type(row['volume']) is int
                and abs(row['volume'] - volume) <= 1 and row['muted'] is muted,
                f'Unexpected sound settings at {test}')
        require(len(row['pcm']) == 2, 'Expected one measurement per card')
        for index, signal in enumerate(row['pcm']):
            require(set(signal) == {'frames', 'peak', 'audible_frames', 'rms'}
                    and all(type(value) is int and value >= 0 for value in signal.values())
                    and signal['rms'] <= signal['peak'] <= 32768 and signal['frames'] >= signal['audible_frames'],
                    'Invalid audio measurement')
            if index != device or muted:
                require(signal['peak'] <= 24 and not signal['audible_frames'], 'Sound reached a muted output')
            else:
                require(signal['audible_frames'] >= 19000 and signal['peak'] > 64,
                        f'Insufficient PCM on the active output at {test}')
    levels = {key: audio[key]['pcm'][1]['rms'] for key in ('quiet', 'loud', 'again')}
    require(24 < levels['quiet'] and levels['quiet'] * 2 < min(levels['loud'], levels['again']),
            'Volume control did not affect PCM')


def playback(guest, capture, row):
    # Keep even partial PCM measurements in an incomplete report. A failed
    # routing check must not erase the samples that explain the failure.
    result = row['playback'] = {}
    for command, name in (('first', 'first'), ('quiet', 'quiet'), ('loud', 'loud'),
                          ('mute', 'muted'), ('mute', 'again')):
        observe(guest, command)
        time.sleep(.65)
        result[name] = capture.play(guest)
        print('NEKO_PLAYBACK_RMS', name, [c['rms'] for c in result[name]['pcm']], flush=True)
    verify_sound(result)


def check_lock(data, note):
    states = ('beforelock', 'locked', 'prompt', 'cancelled', 'again', 'unlocked')
    require(set(data) == set(states), 'Missing lock test step')
    first = data['beforelock']
    require(first['session'].isdigit() and first['editor'].isdigit(), 'Missing Xfce session or document')
    for key in states:
        got = data[key]
        require(got['session'] == first['session'] and got['editor'] == first['editor']
                and got['note'] == note and got['active'] is (key not in ('beforelock', 'unlocked')),
                'Lock lost the session or document')
        if key != 'locked':
            require(got['dialog'] is (key in ('prompt', 'again')), 'Unexpected authentication dialog')


def lock_screen(guest, note, picture=None):
    # This route requires the public development user on the disposable
    # managed disk. Never use a real profile or a host keyboard.
    qmp = guest.qmp
    data = {'beforelock': observe(guest, 'beforelock')}
    qmp.key('ctrl-alt-l')
    data['locked'] = observe(guest, 'locked')
    qmp.key('shift')
    data['prompt'] = observe(guest, 'prompt')
    time.sleep(.8)
    if picture:
        qmp.screenshot(picture)
    qmp.key('x')
    qmp.key('esc')
    data['cancelled'] = observe(guest, 'cancelled')
    qmp.key('shift')
    data['again'] = observe(guest, 'prompt')
    time.sleep(.8)
    qmp.type_ascii('neko')
    qmp.key('ret')
    data['unlocked'] = observe(guest, 'unlocked')
    check_lock(data, note)
    print('NEKO_SETTINGS_UNLOCKED', flush=True)
    return data


def edit(guest, tag, screenshot=None, *, report=None, lock_picture=None):
    step = STAGES.index(tag)
    before = observe(guest, f'edit{step}')
    if report is not None:
        report['lock'] = lock_screen(guest, before['previous'], lock_picture)
    qmp = guest.qmp
    change = 'ctrl-shift' if step else 'alt-shift'
    qmp.key('ctrl-end')
    qmp.key('ret')
    qmp.type_ascii('neko ')
    qmp.key(change)
    time.sleep(.4)
    qmp.type_ascii('ghbdtn')
    qmp.key('ctrl-s')
    qmp.key(change)
    time.sleep(.5)
    if screenshot:
        qmp.screenshot(screenshot)
    return dict(**before, **observe(guest, f'saved{step}'))


def check_route(route):
    require(isinstance(route, dict) and route.get('profiles') == ['neko-qemu-hda.conf'] * 2
            and route.get('ports') == ['neko-qemu-hda'] * 2, 'QEMU output route is not active')
    amps = route.get('amplifiers')
    require(isinstance(amps, list) and len(amps) == 2
            and all(isinstance(pair, list) and len(pair) == 2 and pair[0] == pair[1]
                    and all(type(value) is int and 0 < value < 128 for value in pair) for pair in amps),
            'QEMU stereo amplifier missing, muted or unbalanced')


def verify_login(row, *, schema=4):
    legacy, route = schema == 1, schema >= 3
    stage, environment = row['tag'], row['session']
    require(stage in STAGES, 'Unknown desktop login')
    updated = stage == 'updated'
    versions = environment['packages']
    require(environment['services'] == {unit: 'active' for unit in UNITS} and
            environment['volume_control'] == 'pulseaudio' and
            environment['server'] == 'PulseAudio (on PipeWire 1.6.9)' and
            versions['wireplumber'] == ('0.5.18-1' if updated else '0.5.17-2')
            and versions['pipewire-pulse'] == versions['pipewire'] == '1:1.6.9-1',
            'Incomplete playback session')
    family = (inventories.plans.BEFORE_LOCK if legacy else
              inventories.plans.BEFORE_VIDEO if schema < 4 else inventories.plans.INVENTORIES)
    if route:
        check_route(environment.get('route'))
    require(environment['cards'] == {
        'alsa_card.' + FIRST: dict(model='0x293e', label='QEMU HDA (ICH9)', software=True),
        'alsa_card.' + SECOND: dict(model='0x2668', label='QEMU HDA (ICH6)', software=True)},
        'Missing or misidentified QEMU software mixer')
    require(environment['monitors'] == sorted(s + '.monitor' for s in environment['sound']['outputs']),
            'Expected only output monitors, no microphone')
    snapshot = inventories.plans.TESTING if updated else inventories.base.SNAPSHOT
    require(row['package_inventory'] == family[snapshot][()], 'Unexpected desktop package inventory')
    if not legacy:
        check_lock(row.get('lock', {}), row['document']['previous'])
    def digest(n):
        return hashlib.sha256(('Work offline' + '\nneko привет' * n).encode()).hexdigest()

    edits = STAGES.index(stage) + 1
    require(row['document'] == dict(editor='mousepad', edits=edits, document=digest(edits),
                                    previous=digest(edits - 1)),
            'Lost document after a network or system change')
    wired = dict(kind='ethernet', manager='active', route=True, carrier=True, connected=True,
                 dhcp='lease', dns='resolved', https='200')
    require(row['link'] == wired, 'Expected network and TLS after login')
    configured = row['settings']
    if stage == 'initial':
        require(row['disconnected'] == dict(wired, route=False, carrier=False, connected=False,
                                            dhcp='not-tested', dns='not-tested', https='skipped')
                and row['reconnected'] == wired, 'Link did not go down and recover')
        verify_sound(row['playback'])
        require(row['mixer'] == {'mixer': 'pavucontrol', 'tab': 'outputs'}, 'Unverified volume control')
        require(configured['resolution'] == [1280, 800] and configured['scale'] == 1
                and configured['shortcuts'] == ['alt_shift'] and configured['us_ru'] is True
                and configured['dpi'] == 96 and configured['timezone'] == 'Europe/Moscow',
                'The clean desktop was preconfigured')
        configured = row['configured']
    else:
        saved = environment['sound']
        require(saved['default'] == SECOND and saved['muted'] is False
                and abs(saved['volume'] - 75) <= 1, 'Default device or volume did not survive login')
        audio = row['playback']
        require(all(audio.get(k) == v for k, v in saved.items()) and len(audio['pcm']) == 2
                and audio['pcm'][0]['peak'] <= 24 and audio['pcm'][1]['audible_frames'] >= 19000,
                'Saved sound settings no longer play on the selected output')
    require(configured['resolution'] in ([1088, 614], [1088, 615]) and configured['mode'] == '1360x768'
            and configured['scale'] == 1.25 and configured['dpi'] == configured['actual_dpi'] == 120
            and configured['us_ru'] is True and configured['shortcuts'] == ['ctrl_shift']
            and configured['timezone'] == REGION, 'Xfce settings not applied')


def verify_result(data):
    require(type(data['schema']) is int and data['schema'] in (1, 2, 3, 4), 'Unknown desktop settings report')
    rows = data['logins']
    require([r['tag'] for r in rows] == list(STAGES) and [r['firmware'] for r in rows] ==
            ['bios', 'uefi', 'uefi', 'bios'], 'Missing desktop login')
    require(all(re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', r['session']['boot']) and
                update.ID.fullmatch(r['generation']) for r in rows)
            and len({r['session']['boot'] for r in rows}) == 4, 'Login checks need separate boots')
    before, again, update_row, returned = rows
    require(before['generation'] == again['generation'] == returned['generation'] != update_row['generation'],
            'Unexpected boot selection after the rollback')
    for row in rows:
        verify_login(row, schema=data['schema'])


def login(manager, tag, identifier, report, *, uefi=False):
    captured = Playback()
    print('NEKO_SETTINGS_LOGIN', tag, flush=True)
    with manager.guarded_boot(tag='settings-' + tag, uefi=uefi, timeout=manager.timeout,
                              channel=captured) as guest:
        row = dict(tag=tag, generation=identifier, firmware='uefi' if uefi else 'bios')
        report['logins'].append(row)
        try:
            require(manager.load(check_disks=False)['active'] == identifier, 'Unexpected recovered generation')
            guest.check(vm.DESKTOP_CHECK, 'NEKO_WORKSTATION_READY')
            deliver(guest)
            row['session'] = observe(guest, 'session')
            row['settings'] = observe(guest, 'settings')
            row['link'] = observe(guest, 'online')
            print('NEKO_SETTINGS_VALUES', row['settings'], row['session']['sound'], flush=True)
            if tag == 'initial':
                row['mixer'] = observe(guest, 'mixer')
                playback(guest, captured, row)
                guest.qmp.screenshot(manager.previews / (PREFIX + '-mixer.png'))
                guest.check("desktop_environment\nxdotool key alt+F4\nsleep 1\n"
                            "! wmctrl -lx | grep -i pavucontrol", 'NEKO_MIXER_CLOSED')
                guest.qmp.execute('set_link', {'name': 'neko-net', 'up': False})
                row['disconnected'] = observe(guest, 'offline')
                row['document'] = edit(guest, tag, manager.previews / (PREFIX + '-offline.png'),
                                       report=row, lock_picture=manager.previews / (PREFIX + '-lock.png'))
                guest.qmp.execute('set_link', {'name': 'neko-net', 'up': True})
                row['reconnected'] = observe(guest, 'online')
                print('NEKO_SETTINGS_RECONNECTED', flush=True)
                row['display'] = observe(guest, 'screens')
                guest.qmp.screenshot(manager.previews / (PREFIX + '-display.png'))
                row['configured'] = observe(guest, 'enable')
                print('NEKO_SETTINGS_CONFIGURED', row['configured'], flush=True)
                time.sleep(3)
            else:
                row['document'] = edit(guest, tag, manager.previews / (PREFIX + '-' + tag + '.png'),
                                       report=row)
                row['playback'] = captured.play(guest)
            guest.poweroff()
        except (RuntimeError, ValueError, OSError, KeyError, TypeError):
            if guest.process.poll() is None:
                guest.qmp.screenshot(manager.previews / (PREFIX + '-failed.png'))
            raise
    state = manager.load()
    require(state['active'] == identifier and state['trial'] is None, 'Selected login not confirmed')
    row['package_inventory'] = state['generations'][identifier]['facts']['PACKAGES']
    verify_login(row)
    print('NEKO_SETTINGS_CONFIRMED', tag, flush=True)


def scenario(manager, verified, result):
    manager.initialize(verified)
    original = manager.load()['active']
    login(manager, 'initial', original, result)
    login(manager, 'rebooted', original, result, uefi=True)
    print('NEKO_SETTINGS_UPGRADE', flush=True)
    plan = manager.plan()
    require(not plan['prepare_blockers'] and plan['previous'] is None, 'Cannot stage the test update')
    manager.prepare(reviewed_approval=plan['approval']['sha256'])
    state = manager.load()
    require(state['pending']['phase'] == 'ready' and state['active'] == original, 'Update not staged')
    new = state['pending']['id']
    manager.activate()
    login(manager, 'updated', new, result, uefi=True)
    manager.rollback()
    login(manager, 'returned', original, result)
    require(manager.load()['previous'] == new, 'Rollback did not keep the new system')
    verify_result(result)


INPUTS = tuple(dict.fromkeys((*disk_test.INPUTS, 'tools/arch_workstation.py', 'tools/arch_workstation_guest.py',
                              'tools/arch_inventories.py', 'arch/packages.x86_64',
                              'arch/airootfs/usr/local/lib/nekoos/apps/panel.py',
                              'arch/airootfs/etc/wireplumber/wireplumber.conf.d/55-neko-qemu-hda.conf',
                              'arch/airootfs/etc/alsa-card-profile/paths/neko-qemu-hda.conf',
                              'arch/airootfs/etc/alsa-card-profile/profile-sets/neko-qemu-hda.conf')))


def preserve(manager, logs, previews):
    for folder, pattern, target in ((manager.logs, 'arch-update-*.log', logs),
                                    (manager.previews, PREFIX + '-*.png', previews)):
        for path in folder.glob(pattern):
            name = path.name.replace('arch-update-', PREFIX + '-')
            vm.safe_regular(path)
            with path.open('rb') as source, vm.open_guarded_log(target / name) as out:
                shutil.copyfileobj(source, out)


def run(timeout):
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    summary = logs / f'{PREFIX}-summary.json'
    result = dict(schema=4, result='incomplete', logins=[], adapter='virtio-net-pci', network='user',
                  wifi='not-tested', physical_audio='not-tested', pcm='QEMU WAV 44100 Hz stereo s16le',
                  acceleration=vm.acceleration()[1])
    update.atomic_json(summary, result)
    try:
        result['qemu'] = subprocess.check_output(['qemu-system-x86_64', '--version'],
                                                  text=True, timeout=10).splitlines()[0]
        verified = vm.verify_images(ROOT)
        images, hashes, mode = verified
        require(mode == 'grub' and hashes['packages.lock'] == inventories.base.BASE,
                'Build the current GRUB desktop with audio support before testing')
        result['template'] = hashes['system-template.img']
        result['sources'] = {name: vm.sha256_file(ROOT / name) for name in INPUTS}
        with tempfile.TemporaryDirectory(prefix='ws-', dir=ROOT / 'build') as name:
            work = Path(name)
            for path in INPUTS:
                (work / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / path, work / path)
            manager = update.Manager(work, timeout=timeout)
            try:
                scenario(manager, verified, result)
            finally:
                preserve(manager, logs, previews)
            require(all(result['sources'] == {path: vm.sha256_file(base / path) for path in INPUTS}
                        for base in (ROOT, work)), 'Test inputs changed')
        require(result['template'] == vm.sha256_file(images / 'system-template.img'), 'Template changed')
        result['result'] = 'passed'
    finally:
        update.atomic_json(summary, result)
    print('NEKO_WORKSTATION_PASSED')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--timeout', type=int, default=1200)
    args = parser.parse_args()
    if sys.platform != 'linux' or os.geteuid() == 0 or str(ROOT).startswith('/mnt/') or args.timeout < 1:
        parser.error('use the regular Linux user, native workspace and positive timeout')
    try:
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            run(args.timeout)
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_WORKSTATION_FAILED: {error}')


if __name__ == '__main__':
    main()
