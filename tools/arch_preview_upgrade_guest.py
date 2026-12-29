"""Read the two actual saves and exercise Xfce inside the disposable update test."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import play
from exercise import HOME, digest, require

DENIED = ['host-admin', 'host-clipboard', 'host-devices', 'host-displays', 'host-home', 'network']


def summary():
    require(not play.BASE.is_symlink() and play.BASE.stat().st_uid == 1000
            and play.BASE.stat().st_dev == HOME.stat().st_dev and not (play.BASE.stat().st_mode & 0o077),
            'Expected private Windows application data in the test home')
    snapshot = play.snapshot()
    profiles = {}
    for arch, file in [('x86', play.PORTABLE), ('x64', play.INSTALLED)]:
        plan = play.plan(file, arch)
        slot = play.BASE / 'profiles' / plan['profile'] / 'Save/slot.txt'
        require(slot.stat().st_uid == 1000 and not slot.is_symlink()
                and slot.stat().st_dev == HOME.stat().st_dev and sorted(plan['denied']) == DENIED,
                'Save file or access policy changed')
        profiles[arch] = dict(profile=plan['profile'], save=digest(slot), permissions=plan['permissions'],
                              denied=sorted(plan['denied']), binary=plan['sha256'])
    require(len(snapshot.pop('profiles')) == 2, 'Expected one save per game')
    package = subprocess.check_output(['/usr/bin/pacman', '-Q', 'neko-windows'], text=True, timeout=15)
    return dict(package=package.strip(), profiles=profiles, handlers=digest(HOME / '.config/mimeapps.list'),
                shortcut=snapshot['shortcut'], document=snapshot['secret'],
                folders=hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest())


def main(phase):
    require(os.getuid() == 1000 and HOME == Path.home() and list(Path('/sys/class/net').iterdir()) == [
            Path('/sys/class/net/lo')], 'Only the disposable offline test account is supported')
    before = summary()
    if phase == 'busy':
        play.play('busy', play.INSTALLED, '1.2', '2.3', during=HERE / 'busy.sh')
    elif phase == 'resume':
        play.play('folder', play.INSTALLED, '1.2', '2.3')
        play.play('menu', play.INSTALLED, '2.3', '2.2')
        play.play('portable-resumed', play.PORTABLE, '1.2', '2.3')
    elif phase == 'again':
        play.play('again', play.INSTALLED, '2.2', '2.1')
        play.play('archive-again', play.PORTABLE, '2.3', '2.2')
    elif phase != 'inspect':
        raise RuntimeError('Unexpected test phase')
    after = summary()
    details = dict(events=play.EVENTS, saves=sorted(x['save'] for x in after['profiles'].values()),
                   document=after['document'], shortcut=after['shortcut'])
    print('NEKO_PREVIEW_OBSERVATION', json.dumps(dict(before=before, after=after, games=details),
                                                 sort_keys=True), flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:])
