"""Verify the console-only Wine file permission experiment on a disposable disk."""
import os
import shutil
import subprocess

import arch_vm as vm
from arch_windows_kit import require


def prepare(root, dest):
    source = root / 'compat/windows/probes/permissions.c'
    exe = dest / 'runner/FileCheck.exe'
    cc = os.environ.get('WINCC', 'x86_64-w64-mingw32-gcc')
    subprocess.run([cc, '-std=c17', '-O2', '-Wextra', '-Wall', '-Werror', '-municode', '-s',
                    '-Wl,--no-insert-timestamp', '-o', str(exe), str(source)], check=True, timeout=90)
    shutil.copyfile(root / 'tools/arch_access_guest.py', dest / 'access.py')
    shutil.copyfile(source.parent / 'clipboard.c', dest / 'clipboard.c')
    helper = root / 'arch/airootfs/usr/local/lib/nekoos/apps/neko_access.py'
    shutil.copyfile(helper, dest / 'neko_access.py')
    return {'probe_sha256': vm.sha256_file(source), 'exe_sha256': vm.sha256_file(exe),
            'access_sha256': vm.sha256_file(helper), 'clipboard_sha256': vm.sha256_file(dest / 'clipboard.c')}


def collect(guest, stage):
    guest.check('desktop_environment\ncmp /mnt/neko_access.py /usr/local/lib/nekoos/apps/neko_access.py\n'
                'python3 -IBu /mnt/access.py ' + stage, 'NEKO_ACCESS_COMPLETE')
    events = [vm.parse_json(line.split(' ', 1)[1], 'Permission event') for line in guest.content().splitlines()
              if line.startswith('NEKO_WIN_EVENT ')]
    require(len(events) == 1, 'Expected one access event per boot')
    return events


CHECKS = ('loopback_private', 'control_socket_hidden', 'only_loopback', 'no_session_env',
          'no_devices', 'no_desktop', 'link_dangling', 'private_home', 'windows_blocked',
          'pointer_blocked', 'clipboard_x11_blocked', 'drive_c', 'drive_z', 'netns_distinct', 'profile_removed')


def actors(granted):
    return [dict(actor=role, read=granted, exists=granted, write=False, sibling=False, link=False,
                 session=False, devices=False, environment=False, private_c=True, private_z=True)
            for role in ('parent', 'child')]


def verify(events, sha):
    require(isinstance(events, list) and all(isinstance(e, dict) and set(e) == {
        'stage', 'uid', 'fixture_sha256', 'graphical_allowed', 'increases_denied', 'unchanged',
        'outside_controls', 'rows'} for e in events), 'Unexpected access event fields')
    require([e['stage'] for e in events] == ['install', 'menu'], 'Expected both desktop sessions')
    for event in events:
        require(type(event['uid']) is int and event['uid'] == 1000 and event['fixture_sha256'] == sha
                and event['graphical_allowed'] is False
                and all(event[k] is True for k in ('increases_denied', 'unchanged', 'outside_controls')),
                'Invalid access, display or association evidence')
        rows = event['rows']
        require(isinstance(rows, list) and all(isinstance(r, dict) and set(r) == {
            *CHECKS, 'client', 'grant', 'actors'} for r in rows), 'Unexpected access result fields')
        require([r['grant'] for r in rows] == ([['document-read'], []] if event['stage'] == 'install' else [[]]),
                'Grant or revocation missing')
        for row in rows:
            require(all(row[k] is True for k in CHECKS) and row['client'] == event['stage'],
                    'Missing isolation evidence')
            # JSON numbers 0 and 1 compare equal to False and True in Python.
            require(row['actors'] == actors(bool(row['grant'])) and all(
                type(value) is bool for actor in row['actors'] for key, value in actor.items() if key != 'actor'),
                'Incorrect parent or child permissions')
