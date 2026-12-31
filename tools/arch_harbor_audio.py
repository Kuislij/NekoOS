"""Give the offline QA program just one reserved QEMU playback card or no sound device."""
import os
from pathlib import Path
import re
import stat

from arch_video_desktop_guest import check, command, wait_for

BASE = Path('/home/neko/harbor-qa')
CARD = 'alsa_card.pci-0000_00_1a.0'
PRIMARY = 'alsa_output.pci-0000_00_1b.0.analog-stereo'
# Only these messages may leave the offline recorder. pactl dumps and arbitrary
# subprocess stderr never become part of the host report.
MONITOR_FAILURES = (
    'No stream before move', 'No stream after move', 'Multiple streams before move',
    'Multiple streams after move', 'Corked stream before move', 'Corked stream after move',
    'Audio stream was replaced', 'Wrong initial output', 'No audio route change',
    'Invalid PipeWire identity', 'Wrong output pair', 'Failed command pw-metadata',
    'Failed command pactl', 'Failed command xdotool', 'Missing virtual output monitor',
    'Need exactly two virtual audio outputs and no input', 'Timeout recording Harbor',
    'Missing audio or video samples', 'Listener thread failed', 'Virtual output stopped',
    'Recorder failed', 'Recorder did not start', 'Recorder did not finish',
)
CONFIG = """</usr/share/alsa/alsa.conf>
pcm.!default {
    type plug
    slave {
        pcm { type hw card @CARD@ device 0 subdevice 0 }
        rate 48000
        channels 2
        format S16_LE
    }
}
ctl.!default { type hw card @CARD@ }
"""


def board(*, product='NekoWindQA'):
    check(product in ('NekoWindQA', 'NekoGameQA')
          and Path('/sys/class/dmi/id/product_name').read_text().strip() == product
          and [p.name for p in Path('/sys/class/net').iterdir()] == ['lo']
          and os.getuid() == 1000 and Path.home() == BASE.parent and BASE.resolve() == BASE,
          'Private output is only for the offline QA machine')
    cards = [n for n in ('0', '1') if Path(f'/sys/class/sound/card{n}/device').resolve()
             == Path('/sys/devices/pci0000:00/0000:00:1a.0')]
    check(len(cards) == 1, 'Expected one secondary HDA controller')
    index, = cards
    hw = Path(f'/sys/class/sound/card{index}/device')
    check((hw / 'driver/module').resolve() == Path('/sys/module/snd_hda_intel')
          and (hw / 'vendor').read_text().strip() == '0x8086' and (hw / 'device').read_text().strip() == '0x2668'
          and not list(Path('/dev/snd').glob('pcmC*D*c')), 'Expected two playback-only controllers')
    for node in (f'/dev/snd/controlC{index}', f'/dev/snd/pcmC{index}D0p'):
        info = os.lstat(node)
        check(stat.S_ISCHR(info.st_mode) and Path(node).resolve() == Path(node)
              and os.major(info.st_rdev) == 116, 'Invalid emulated sound device')
    return index


def reserve(*, product='NekoWindQA'):
    index = board(product=product)
    command('pactl', 'set-card-profile', CARD, 'off')
    status = Path(f'/proc/asound/card{index}/pcm0p/sub0/status')
    wait_for(lambda: status.read_text().strip() == 'closed' and only_desktop(), 'dedicated audio device', 12)
    return dict(card=index, output=PRIMARY, sources=[PRIMARY+'.monitor'])


def only_desktop():
    def devices(kind):
        return [s.split('\t')[1] for s in command('pactl', 'list', 'short', kind).splitlines()]
    return devices('sinks') == [PRIMARY] and devices('sources') == [PRIMARY+'.monitor']


def command_line(app, logs, exe, granted):
    index = board()
    check(only_desktop() and Path(f'/proc/asound/card{index}/pcm0p/sub0/status').read_text().strip() == 'closed',
          'Sound card was not reserved')
    check(re.fullmatch(r'(Harbor|Beacon)\.exe', exe), 'Unknown executable')
    for p in (app, logs):
        check(p.resolve() == p and p.parent.parent == BASE and p.is_dir()
              and p.stat().st_uid == os.getuid(), 'Expected a private work folder')
    display = os.environ['DISPLAY']
    match = re.fullmatch(r':([0-9]{1,3})(?:\.0)?', display)
    check(match, 'Expected a local X display')
    sock = Path('/tmp/.X11-unix/X' + match[1])
    auth = Path(os.environ.get('XAUTHORITY') or str(BASE.parent / '.Xauthority'))
    check(sock.is_socket() and sock.resolve() == sock and auth.is_file() and auth.resolve() == auth
          and auth.stat().st_uid == os.getuid(), 'Expected the disposable Xfce session')
    home = logs / 'home'
    home.mkdir(mode=0o700)
    env = dict(PATH='/usr/bin', DISPLAY=display, XAUTHORITY='/run/authority', HOME='/home/check', LANG='C.UTF-8',
               LC_ALL='C.UTF-8', XDG_RUNTIME_DIR='/run/client', ALSA_CONFIG_PATH='/run/alsa.conf',
               WINEPREFIX='/home/check/prefix', WINEDEBUG='-all,+loaddll,err+all',
               WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=', GST_DEBUG_NO_COLOR='1')
    args = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns', '--assert-userns-disabled',
            '--new-session', '--die-with-parent', '--cap-drop', 'ALL', '--clearenv',
            '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/bin', '/sbin',
            '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64', '--dev', '/dev', '--proc', '/proc',
            '--tmpfs', '/tmp', '--tmpfs', '/run', '--ro-bind', str(sock), str(sock),
            '--ro-bind', str(auth), '/run/authority', '--bind', str(home), '/home/check',
            '--bind', str(app), '/game', '--chdir', '/game']
    for name in ('/etc/fonts', '/etc/ld.so.cache', '/etc/nsswitch.conf'):
        args.extend(['--ro-bind', name, name])
    for name, value in env.items():
        args.extend(['--setenv', name, value])
    files = {'/etc/passwd': 'check:x:1000:1000:QA:/home/check:/bin/sh\n',
             '/etc/group': 'check:x:1000:\n', '/run/alsa.conf': CONFIG.replace('@CARD@', index)}
    for path, text in files.items():
        local = logs / Path(path).name
        with local.open('x') as out:
            out.write(text)
        args.extend(['--ro-bind', str(local), path])
    if granted:
        for node in (f'/dev/snd/pcmC{index}D0p', f'/dev/snd/controlC{index}'):
            args.extend(['--dev-bind', node, node])
    return args + ['--', '/usr/bin/bash', '-ceu', r'''
mkdir -m 700 /run/client
test ! -e /run/user && test ! -S /run/client/pulse/native && test ! -S /run/client/pipewire-0 || exit 87
if pactl info >/dev/null 2>&1 || pw-cli info 0 >/dev/null 2>&1; then exit 88; fi
if test -d /dev/snd; then
    test "$(ls /dev/snd | sort | xargs)" = "controlC$2 pcmC${2}D0p"
    echo HARBOR_ONLY_VIRTUAL_OUTPUT
else
    echo HARBOR_NO_DEVICE
fi
if timeout 3 arecord --quiet -D "hw:$2,0,0" --duration=1 -c 2 -f S16_LE -r 48000 -t raw >/dev/null 2>&1; then exit 90; fi
test ! -e "/dev/snd/pcmC${2}D0c" || exit 91
echo HARBOR_CAPTURE_DENIED
wineboot --init
wine reg add 'HKCU\Software\Wine\Drivers' /v Audio /t REG_SZ /d alsa /f
wine "$1" --guest
wineserver -w''', '--', exe, index]


def image_mapping(maps, exe, identity):
    """Use the mount-visible path AND device and inode of the original executable."""
    for line in maps.splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or fields[-1] != '/game/' + exe.name:
            continue
        device = ':'.join(f'{n:02x}' for n in (os.major(identity.st_dev), os.minor(identity.st_dev)))
        if fields[3] == device and fields[4] == str(identity.st_ino):
            return True
    return False


def owner(inner_pid, exe):
    """Match the PID reported by X11 inside the namespace to the actual process mapping the image."""
    candidates = []
    identity = exe.lstat()
    check(stat.S_ISREG(identity.st_mode) and identity.st_uid == os.getuid(), 'Expected a private executable')
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            match = re.search(r'^NSpid:\s+\d+\s+(\d+)$', (proc/'status').read_text(), re.M)
            if (match and int(match[1]) == inner_pid
                    and image_mapping((proc/'maps').read_text(), exe, identity)):
                candidates.append(proc)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    check(len(candidates) == 1, 'Expected one isolated window owner')
    proc, = candidates
    check(os.readlink(proc / 'ns/mnt') != os.readlink('/proc/self/ns/mnt')
          and os.readlink(proc / 'ns/net') != os.readlink('/proc/self/ns/net'),
          'Game shares mount or network namespace')
    return proc
