"""Run a trusted, silent PE probe with or without a playback-only virtual HDA."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_harbor_audio as audio
from arch_video_desktop_guest import check


def run(folder, index, enabled, architecture):
    # No display, system bus, desktop sound server, network or host home.
    home = folder / 'home'
    home.mkdir(mode=0o700)
    app = folder / 'test'
    app.mkdir(mode=0o700)
    exe = app / ('Output.exe' if architecture == 'x64' else 'Другой путь.exe')
    shutil.copyfile(Path(__file__).with_name(architecture + '.exe'), exe)
    args = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
            '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
            '--clearenv', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',
            '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64', '--dev', '/dev',
            '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run', '--ro-bind', str(app), '/app',
            '--bind', str(home), '/home/check', '--chdir', '/app']
    for src in ('/etc/ld.so.cache', '/etc/nsswitch.conf', '/etc/fonts'):
        args.extend(('--ro-bind', src, src))
    for dst, value in {'/etc/passwd': 'check:x:1000:1000:QA:/home/check:/bin/sh\n',
                       '/etc/group': 'check:x:1000:\n',
                       '/run/alsa.conf': audio.CONFIG.replace('@CARD@', index)}.items():
        local = folder / Path(dst).name
        local.write_text(value)
        args.extend(('--ro-bind', str(local), dst))
    env = dict(PATH='/usr/bin', HOME='/home/check', LANG='C.UTF-8', LC_ALL='C.UTF-8', WINEDEBUG='-all',
               XDG_RUNTIME_DIR='/run/client', ALSA_CONFIG_PATH='/run/alsa.conf',
               WINEPREFIX='/home/check/prefix', WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=')
    for k, v in env.items():
        args.extend(('--setenv', k, v))
    if enabled:
        for device in (f'/dev/snd/pcmC{index}D0p', f'/dev/snd/controlC{index}'):
            args.extend(('--dev-bind', device, device))
    args.extend(('--', '/bin/bash', '-ceu', r'''
mkdir -m 700 /run/client
test ! -e /run/user && test ! -e /home/neko && test ! -e /mnt/center && test ! -e /tmp/.X11-unix
if test "$3" = 1; then
    test "$(ls /dev/snd | sort | xargs)" = "controlC$2 pcmC${2}D0p"
else
    test ! -e /dev/snd
fi
wineboot --init >/dev/null
wine reg add 'HKCU\Software\Wine\Drivers' /v Audio /t REG_SZ /d alsa /f >/dev/null
wineserver -w
status=0
wine "$1" || status=$?
wineserver -w
exit "$status"
''', '--', exe.name, index, str(int(enabled))))
    proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=100)
    check(len(proc.stdout) <= 512 and proc.returncode in (0, 11, 12, 13, 14), 'Unexpected audio probe status')
    return dict(sha256=hashlib.sha256(exe.read_bytes()).hexdigest(), exit=proc.returncode,
                lines=proc.stdout.decode('ascii').splitlines())


def observe(action):
    if action == 'reserve':
        return audio.reserve(product='NekoGameQA')
    mode, arch = action.split('-')
    check(mode in ('muted', 'output') and arch in ('x86', 'x64'), 'Unexpected trial')
    index = audio.board(product='NekoGameQA')
    check(audio.only_desktop(), 'No dedicated output')
    with tempfile.TemporaryDirectory(prefix='.sound-', dir=Path.home()) as scratch:
        return run(Path(scratch), index, mode == 'output', arch)


if __name__ == '__main__':
    action, = sys.argv[1:]
    print(json.dumps(observe(action), separators=(',', ':')))
