"""Run only on the QA copy with two output devices. Never read a host or VM microphone."""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

NOTE = Path('/home/neko/Documents/settings-check.txt')
REGION = 'Europe/Kaliningrad'
DISPLAY = 'Virtual-1'
FIRST = 'pci-0000_00_1b.0'
SECOND = 'pci-0000_00_1a.0'
UNITS = ('pipewire', 'pipewire-pulse', 'wireplumber')
PACKAGES = ('linux', 'xfce4-panel', 'xfce4-pulseaudio-plugin', 'pavucontrol',
            'pipewire', 'pipewire-alsa', 'pipewire-pulse', 'wireplumber', 'networkmanager', 'tzdata')


def require(ok, text):
    if not ok:
        raise RuntimeError(text)


def run(*args, data=None, timeout=15):
    return subprocess.run(args, input=data, capture_output=True, check=True, timeout=timeout).stdout.decode().strip()


def wait_for(predicate, message, seconds=20):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        try:
            result = predicate()
            if result:
                return result
        except subprocess.CalledProcessError:
            pass
        time.sleep(.25)
    raise RuntimeError(message)


def devices():
    rows = json.loads(run('pactl', '-f', 'json', 'list', 'sinks'))
    selected = {}
    for card in (FIRST, SECOND):
        found = [row for row in rows if card in row['name']]
        if len(found) != 1:
            return None
        selected[card] = found[0]
    return selected


def sound_status():
    cards = wait_for(devices, 'Expected two HDA outputs')
    default = run('pactl', 'get-default-sink')
    name, = [name for name, sink in cards.items() if sink['name'] == default]
    volumes = {int(v['value_percent'].removesuffix('%')) for v in cards[name]['volume'].values()}
    require(len(volumes) == 1, 'Expected equal left/right channels')
    return dict(default=name, outputs=[row['name'] for row in cards.values()],
                volume=volumes.pop(), muted=cards[name]['mute'])


def network(online):
    require(run('systemctl', 'is-active', 'NetworkManager') == 'active', 'NetworkManager unavailable')
    paths = sorted(p.name for p in Path('/sys/class/net').iterdir() if p.name != 'lo')
    require(len(paths) == 1, 'Expected only the virtual Ethernet adapter')
    nic, = paths
    require(run('nmcli', '-g', 'GENERAL.TYPE', 'device', 'show', nic) == 'ethernet', 'Expected wired link')

    def check():
        route = bool(run('ip', '-4', 'route', 'list', 'default', 'dev', nic))
        carrier = Path('/sys/class/net', nic, 'carrier').read_text().strip() == '1'
        state = run('nmcli', '-g', 'GENERAL.STATE', 'device', 'show', nic).split()[0]
        if route != online or carrier != online or (state == '100') != online:
            return None
        item = dict(kind='ethernet', manager='active', route=route, carrier=carrier, connected=state == '100')
        if not online:
            return dict(item, dhcp='not-tested', dns='not-tested', https='skipped')
        lease = run('nmcli', '-g', 'DHCP4.OPTION', 'device', 'show', nic)
        if 'dhcp_server_identifier' not in lease or 'ip_address' not in lease:
            return None
        if not run('nmcli', '-g', 'IP4.DNS', 'device', 'show', nic):
            return None
        if not run('getent', 'ahostsv4', 'archlinux.org'):
            return None
        status = run('curl', '-q', '--max-time', '10', '--proto', '=https', '--silent', '--fail', '--output',
                     '/dev/null', '--write-out', '%{http_code}', 'https://archlinux.org/')
        if status != '200':
            return None
        return dict(item, dhcp='lease', dns='resolved', https=status)

    return wait_for(check, 'Wired network state did not converge', seconds=65)


def choose(card, volume):
    outputs = wait_for(devices, 'Expected two HDA outputs')
    sink = outputs[card]['name']
    run('pactl', 'set-default-sink', sink)
    run('pactl', 'set-sink-mute', sink, '0')
    run('pactl', 'set-sink-volume', sink, f'{volume}%')
    return wait_for(lambda: correct_sound(card, volume, False), 'Could not select the expected playback device')


def correct_sound(card, volume, muted):
    item = sound_status()
    if item['default'] == card and abs(item['volume'] - volume) <= 1 and item['muted'] is muted:
        return item


def toggle():
    before = sound_status()
    run('xdotool', 'key', '--clearmodifiers', 'XF86AudioMute')
    return wait_for(lambda: correct_sound(before['default'], before['volume'], not before['muted']),
                    'The Xfce mute shortcut did not affect the selected output')


def play():
    # A one-second, fixed-level, 500 Hz calibration signal, identical on both channels.
    # No input streams or host sound devices are accessed.
    state = sound_status()
    block = struct.pack('<h', 8192) * 96 + struct.pack('<h', -8192) * 96
    run('pacat', '--playback', '--raw', '--rate=48000', '--channels=2', '--format=s16le', data=block*500)
    time.sleep(.8)
    require(sound_status() == state, 'Unexpected playback routing change')
    return state


def hda_route():
    cards = json.loads(run('pactl', '-f', 'json', 'list', 'cards'))
    sinks = wait_for(devices, 'Expected two HDA outputs')
    # Read the amplifier of the two emulated output codecs only.
    amplifiers = []
    for path in sorted(Path('/proc/asound').glob('card[0-9]*/codec#*')):
        raw = path.read_text()
        settings = re.findall(r'Amp-Out vals:\s+\[0x([0-9a-f]{2}) 0x([0-9a-f]{2})\]', raw)
        amplifiers.extend([[int(left, 16), int(right, 16)] for left, right in settings])
    return dict(profiles=[c['properties'].get('device.profile-set') for c in cards],
                ports=[s.get('active_port') for s in sinks.values()], amplifiers=amplifiers)


def session():
    units = {unit: run('systemctl', '--user', 'is-active', unit + '.service') for unit in UNITS}
    require(set(units.values()) == {'active'}, 'Audio services unavailable')
    info = run('pactl', 'info')
    require('PulseAudio (on PipeWire ' in info, 'Expected the PipeWire Pulse server')
    plugin = run('xfconf-query', '-c', 'xfce4-panel', '-lv')
    require(re.search(r'^/plugins/plugin-[0-9]+\s+pulseaudio$', plugin, re.M), 'Volume control missing')
    cards = {}
    for row in json.loads(run('pactl', '-f', 'json', 'list', 'cards')):
        fields = row['properties']
        cards[row['name']] = {'model': fields.get('device.product.id'), 'label': fields.get('device.description'),
                              'software': str(fields.get('api.alsa.soft-mixer')).lower() == 'true'}
    sources = json.loads(run('pactl', '-f', 'json', 'list', 'sources'))
    require(len(sources) == 2 and all(r['name'].endswith('.monitor') for r in sources),
            'Only output monitors may be present')
    return dict(services=units, server=next(row.split(': ', 1)[1] for row in info.splitlines()
                                            if row.startswith('Server Name: ')),
                packages=dict(row.split(' ', 1) for row in run('pacman', '-Q', *PACKAGES).splitlines()),
                boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                kernel=run('uname', '-r'), volume_control='pulseaudio', sound=sound_status(), cards=cards,
                monitors=sorted(r['name'] for r in sources), route=hda_route())


def display():
    """Choose a resolution and scale in the real Xfce Display dialog, then keep the change."""
    require(run('xdotool', 'getdisplaygeometry') == '1280 800', 'Unexpected initial desktop size')
    with open(os.devnull, 'wb') as log:
        subprocess.Popen(['xfce4-display-settings'], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True)
    wait_for(lambda: 'xfce4-display-settings.' in run('wmctrl', '-lx').lower(), 'No Xfce Display dialog')
    time.sleep(1)
    require(run('xdotool', 'getactivewindow', 'getwindowname') == 'Display', 'Wrong window focus')
    run('xdotool', 'mousemove', '952', '297', 'click', '1')
    time.sleep(.5)
    run('xdotool', 'key', '--delay', '100', 'End', 'Up', 'Up', 'Up', 'Up', 'Return')
    time.sleep(.4)
    run('xdotool', 'mousemove', '828', '336', 'click', '1', 'key', 'ctrl+a', 'type', '1.25')
    run('xdotool', 'key', 'Tab')
    time.sleep(.4)
    run('xdotool', 'mousemove', '935', '502', 'click', '1')
    wait_for(lambda: run('xdotool', 'getdisplaygeometry') in ('1088 614', '1088 615'),
             'Display mode did not change', seconds=8)
    time.sleep(.8)
    run('xdotool', 'key', 'Return')
    time.sleep(1)
    return screen_status()


def screen_status():
    mode = run('xrandr', '--query')
    name, = re.findall(r'^(\S+) connected ', mode, re.M)
    require(name == DISPLAY, 'Unexpected test monitor')
    active, = re.findall(r'^\s+(\d+x\d+)\s+.*?\*', mode, re.M)
    transform = run('xrandr', '--verbose')
    factor = float(re.search(r'Transform:\s+([0-9.]+)', transform)[1])
    return dict(resolution=list(map(int, run('xdotool', 'getdisplaygeometry').split())),
                mode=active, scale=round(1 / factor, 2))


def xfconf(channel, key, kind, value):
    run('xfconf-query', '-c', channel, '-p', key, '--create', '--type', kind, '--set', value)


def settings():
    layouts = run('setxkbmap', '-query')
    dpi = run('xfconf-query', '-c', 'xsettings', '-p', '/Xft/DPI')
    resources = run('xrdb', '-query')
    applied = re.search(r'^Xft\.dpi:\s+([0-9]+)$', resources, re.M)
    return dict(**screen_status(), dpi=int(dpi),
                actual_dpi=int(applied[1]) if applied else None,
                us_ru=bool(re.search(r'^layout:\s+us,ru$', layouts, re.M)),
                shortcuts=[name for name in ('alt_shift', 'ctrl_shift') if 'grp:' + name + '_toggle' in layouts],
                timezone=run('timedatectl', 'show', '-p', 'Timezone', '--value'))


def configure():
    run('xdotool', 'key', 'alt+F4')
    time.sleep(.6)
    # Match the user's settings in this disposable copy. No files are edited in
    # a running xfconfd profile, and changing a default is not proof of persistence.
    xfconf('xsettings', '/Xft/DPI', 'int', '120')
    run('sudo', '-n', 'timedatectl', 'set-timezone', REGION)
    xfconf('keyboard-layout', '/Default/XkbDisable', 'bool', 'false')
    xfconf('keyboard-layout', '/Default/XkbLayout', 'string', 'us,ru')
    xfconf('keyboard-layout', '/Default/XkbVariant', 'string', ',')
    xfconf('keyboard-layout', '/Default/XkbOptions/Group', 'string', 'grp:ctrl_shift_toggle')
    time.sleep(1)
    return settings()


def content(lines):
    return ('Work offline' + '\nneko привет' * lines).encode()


def editor():
    rows = [line for line in run('wmctrl', '-lx').splitlines() if
            'mousepad' in line.lower() and NOTE.name in line]
    if len(rows) == 1:
        return str(int(rows[0].split()[0], 16))


def lock_state(action):
    """Observe the locker and the existing document, without generating input."""
    def active():
        return run('busctl', '--user', 'call', 'org.xfce.ScreenSaver', '/org/xfce/ScreenSaver',
                   'org.xfce.ScreenSaver', 'GetActive')

    def prompt():
        result = subprocess.run(['pgrep', '-u', '1000', '-f', r'^/usr/lib/xfce4-screensaver-dialog( |$)'],
                                stdout=subprocess.DEVNULL, timeout=5)
        return result.returncode == 0

    locked = action in ('locked', 'prompt', 'cancelled')
    expected = 'b true' if locked else 'b false'
    wait_for(lambda: active() == expected, 'Unexpected locker state: ' + action)
    if action == 'prompt':
        wait_for(prompt, 'Authentication dialog did not appear', seconds=8)
    elif action in ('unlocked', 'cancelled'):
        wait_for(lambda: not prompt(), 'Authentication dialog still present', seconds=8)
    wid = editor()
    require(wid and active() == expected, 'Lost the document or unexpected screen state')
    if not locked:
        wait_for(lambda: run('xdotool', 'getactivewindow') == wid, 'Editor focus was not restored', seconds=8)
    return dict(active=locked, dialog=prompt(), editor=wid, note=hashlib.sha256(NOTE.read_bytes()).hexdigest(),
                session=run('pgrep', '-u', '1000', '-x', 'xfce4-session'))


def document(step):
    if step == 0:
        with NOTE.open('x') as out:
            out.write('Work offline')
    require(NOTE.is_file() and NOTE.resolve() == NOTE and NOTE.stat().st_nlink == 1, 'Wrong document')
    require(NOTE.read_bytes() == content(step), 'Wrong document from previous login')
    # The editor inherits the launcher's descriptors. Waiting for pipe EOF
    # here would block until the very window we want to exercise has closed.
    subprocess.run(['gio', 'open', str(NOTE)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True, timeout=15, start_new_session=True)
    wid = wait_for(editor, 'Document did not open', seconds=45)
    run('xdotool', 'windowactivate', '--sync', wid)
    time.sleep(.5)
    require(run('xdotool', 'getactivewindow') == wid, 'No editor focus')
    return dict(previous=hashlib.sha256(content(step)).hexdigest())


def saved(step):
    expected = content(step + 1)
    wid = editor()
    require(wid and run('xdotool', 'getactivewindow') == wid, 'Expected editor window')
    wait_for(lambda: NOTE.read_bytes() == expected, 'Editing failed')
    result = dict(document=hashlib.sha256(expected).hexdigest(), editor='mousepad', edits=step + 1)
    run('wmctrl', '-i', '-c', wid)
    wait_for(lambda: not editor(), 'Document stayed open')
    return result


def mixer():
    with open(os.devnull, 'wb') as log:
        subprocess.Popen(['pavucontrol', '--tab=3'], env=dict(os.environ, LC_ALL='ru_RU.UTF-8'),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    wait_for(lambda: 'pavucontrol' in run('wmctrl', '-lx').lower(), 'No volume mixer')
    time.sleep(1)
    return dict(mixer='pavucontrol', tab='outputs')


def execute(action):
    if action == 'session':
        return session()
    if action in ('beforelock', 'locked', 'prompt', 'cancelled', 'unlocked'):
        return lock_state(action)
    if action == 'mixer':
        return mixer()
    if action == 'settings':
        return settings()
    if action == 'screens':
        return display()
    if action == 'enable':
        return configure()
    if action == 'first':
        return choose(FIRST, 75)
    if action == 'quiet':
        return choose(SECOND, 35)
    if action == 'loud':
        return choose(SECOND, 75)
    if action == 'mute':
        return toggle()
    if action == 'play':
        return play()
    if action in ('offline', 'online'):
        return network(action == 'online')
    if re.fullmatch(r'(edit|saved)[0-3]', action):
        return (document if action.startswith('edit') else saved)(int(action[-1]))
    raise ValueError('Unknown workstation test')


if __name__ == '__main__':
    action, tag = sys.argv[1:]
    require(re.fullmatch('[a-f0-9]{32}', tag) and Path.home() == NOTE.parent.parent and os.getuid() == 1000
            and Path('/run/user/1000/neko-workstation.py').samefile(__file__)
            and run('findmnt', '-rn', '-o', 'SOURCE,FSTYPE', '/home') == '/dev/vdb ext4'
            and len(list(Path('/proc/asound').glob('card[0-9]*'))) == 2, 'Expected a disposable audio test session')
    print('\nNEKO_WORKSTATION', tag, json.dumps(execute(action), separators=(',', ':')), flush=True)
