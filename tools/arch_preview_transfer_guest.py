"""Exercise an offline file-level HOME copy before mounting it on the next boot."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import play
import upgrade
from exercise import HOME, digest, require

COPY = Path('/mnt/neko-home-import')
TOOL = HERE / 'transfer'
BASE = COPY / play.BASE.relative_to(HOME)
CHECKS = []


def rejected(name, args, fragment, env=None, status=1):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, env=env, capture_output=True, timeout=30)
    require(result.returncode == status and not result.stdout and fragment.encode() in result.stderr,
            'Unexpected result ' + name + ' ' + result.stderr.decode(errors='replace')[:240])
    CHECKS.append(name)


def get(args, env=None):
    return json.loads(subprocess.check_output(args, env=env, stdin=subprocess.DEVNULL, timeout=30))


def relink(arch, file):
    rel = file.relative_to(HOME)
    origin = play.plan(file, arch)
    command = [play.WORKER, 'local', 'plan', 'launch', '', '--', COPY / rel]
    env = dict(os.environ, HOME=str(COPY))
    request = [TOOL, 'plan', '--', COPY, rel]
    with (BASE / 'lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rejected('locked-' + arch, request, 'Закройте приложения Windows')
    plan = get(request)
    require(plan['state'] == 'ready' and plan['old_profile'] == origin['profile']
            and plan['sha256'] == origin['sha256'] and plan['tree'] == origin['tree']
            and plan['old_identity'] == origin['folder_id'] and plan['save']['sha256'] == origin['save']
            and plan['save']['bytes'] == origin['saved_bytes'] > 0
            and plan['source_disk'][0] != plan['target_disk'][0]
            and plan['old_identity'] != plan['new_identity'], 'Unexpected migration plan')
    if arch == 'x86':
        lost = get(command, env)
        require(not lost['saved_files'] and lost['saved_bytes'] == 0
                and lost['profile'] == plan['new_profile'] != origin['profile'],
                'Did not reproduce the missing portable slot')
        CHECKS.append('lost-portable')
    else:
        require(plan['new_profile'] == origin['profile'], 'Installed profile should be stable')
        rejected('stale-installed', command, 'Изменён ярлык или запись', env, status=125)
    submit = [TOOL, 'apply', '--accept', plan['confirmation'], '--', COPY, rel]
    bad = submit.copy()
    bad[3] = '0' * 64
    rejected('ticket-' + arch, bad, 'Состав программы')
    old = BASE / 'profiles' / origin['profile']
    save = old / 'Save/slot.txt'
    original = save.read_bytes()
    try:
        # Only the disposable copy is used for this fault injection.
        save.write_bytes(b'changed after the review\n')
        rejected('changed-' + arch, submit, 'Состав программы')
    finally:
        save.write_bytes(original)
    if arch == 'x86':
        occupied = BASE / 'profiles' / plan['new_profile']
        occupied.mkdir(mode=0o700)
        try:
            rejected('occupied', submit, 'уже имеет свой прогресс')
        finally:
            occupied.rmdir()
    require(get(request) == plan, 'Stale or non-reproducible plan')
    done = get(submit)
    require(done['state'] == 'current' and 'confirmation' not in done and get(request) == done,
            'Unexpected state after migration')
    rejected('replay-' + arch, submit, 'уже подготовлена')
    current = get(command, env)
    for key in ('sha256', 'tree', 'format', 'machine', 'saved_bytes', 'saved_files', 'save',
                'files', 'permissions', 'denied', 'installed', 'scope', 'runtime', 'unverified'):
        require(current[key] == origin[key], 'Changed launch plan field ' + key)
    require(current['folder_id'] == plan['new_identity'] and current['profile'] == plan['new_profile']
            and (BASE / 'profiles' / current['profile'] / 'Save/slot.txt').read_bytes() == original
            and play.plan(file, arch)['confirmation'] == origin['confirmation'], 'Source or migrated profile changed')
    return dict(binary=current['sha256'], old=origin['profile'], new=current['profile'],
                tree=current['tree'], save=current['save'], bytes=current['saved_bytes'],
                plan=plan['confirmation'], action=plan['action'], replay='blocked')


def main():
    require(os.getuid() == 1000 and HOME == Path.home() and HERE == HOME / '.preview-check'
            and COPY.is_mount() and COPY.stat().st_uid == 1000 and COPY.stat().st_dev != HOME.stat().st_dev
            and {n.name for n in Path('/sys/class/net').iterdir()} == {'lo'}
            and subprocess.check_output(['findmnt', '-n', '-o', 'SOURCE', COPY], text=True).strip() == '/dev/vdb'
            and subprocess.check_output(['lsblk', '-dnro', 'LABEL', '/dev/vdb'],
                                        text=True).strip() == 'NEKOTRANSFER', 'Wrong transfer test environment')
    before = upgrade.summary()
    records = {arch: relink(arch, file) for arch, file in [('x86', play.PORTABLE), ('x64', play.INSTALLED)]}
    require(upgrade.summary() == before and digest(COPY / play.SECRET.name) == before['document']
            and digest(COPY / '.config/mimeapps.list') == before['handlers']
            and len(list((BASE / 'profiles').iterdir())) == 2, 'Source or unrelated file changed')
    print('NEKO_TRANSFER_RESULT', json.dumps(dict(original=before, profiles=records, checks=CHECKS),
                                              sort_keys=True), flush=True)


if __name__ == '__main__':
    main()
