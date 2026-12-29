"""Executed as the desktop user only in an ephemeral Live QEMU guest."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def out(*argv):
    return subprocess.check_output(argv, text=True, timeout=15).strip()


def inspect(plans):
    columns = 'NAME,TYPE,FSTYPE,PARTLABEL,PARTTYPE,PARTUUID,LABEL,UUID,MOUNTPOINTS,PTTYPE,SERIAL,MAJ:MIN,RO'
    drives = json.loads(out('lsblk', '--json', '--paths', '--tree', '-o', columns))['blockdevices']
    mounts = {line.split()[2] for line in Path('/proc/self/mountinfo').read_text().splitlines()}
    swaps = {Path(line.split()[0]).resolve() for line in Path('/proc/swaps').read_text().splitlines()[1:]}
    result = {}
    for bus, target in plans.items():
        disks = [row for row in drives if row['type'] == 'disk' and row['serial'] == target['serial']]
        check(len(disks) == 1, f'Missing {bus} internal test drive')
        disk = disks[0]
        device = Path(disk['name'])
        syspath = str((Path('/sys/class/block') / device.name).resolve())
        pattern = {'virtio': r'/virtio[0-9]+/', 'sata': r'/ata[0-9]+/', 'nvme': r'/nvme/nvme[0-9]+/'}
        check(re.search(pattern[bus], syspath) and disk['pttype'] == 'gpt' and len(disk['children']) == 3,
              f'Wrong transport or table {bus}: {syspath}')
        found = {}
        for part in target['parts']:
            label = part['label']
            rows = [r for r in disk['children'] if r['partlabel'] == label]
            check(len(rows) == 1, 'Missing GPT entry ' + label)
            row = rows[0]
            node = Path(row['name'])
            check(row['type'] == 'part' and row['fstype'] == part['fs'] and row['label'] == label
                  and row['parttype'].lower() == part['guid'] and row['partuuid'].lower() == part['partuuid']
                  and row['uuid'] == part['uuid'] and (Path('/dev/disk/by-label') / label).resolve() == node,
                  'Unexpected label, ID or filesystem on ' + label)
            found[label] = str(node)
        for row in [disk, *disk['children']]:
            node = Path(row['name'])
            block = Path('/sys/class/block') / node.name
            check(node.is_block_device() and not row['ro'] and not any(row['mountpoints'] or ())
                  and row['maj:min'] not in mounts and node not in swaps
                  and (row is disk or not row.get('children')) and not any((block / 'holders').iterdir()),
                  'In use or not writable: ' + str(node))
            stats = (block / 'stat').read_text().split()
            check(all(int(stats[i]) == 0 for i in (4, 6, 11, 13)), 'Write or discard on ' + str(node))
            properties = out('udevadm', 'info', '-q', 'property', '-n', str(node)).splitlines()
            check('UDISKS_AUTO=0' in properties, 'Missing Live automount rule on ' + str(node))
        result[bus] = dict(drive=str(device), partitions=found)
    return result


def active():
    return out('xdotool', 'getactivewindow')


def dialog(wid):
    return '_NET_WM_WINDOW_TYPE_DIALOG' in out('xprop', '-id', wid, '_NET_WM_WINDOW_TYPE')


def volume_uri(label, node, listing):
    """Match the actual GVfs entry, including when its internal name is not the label."""
    matches = []
    for line in listing.splitlines():
        uri, _, properties = line.partition('\t')
        fields = properties.split()
        if (uri == 'computer:///' + label + '.volume' or 'unix::device-file=' + node in fields
                or 'standard::display-name=' + label in fields):
            check(re.fullmatch(r'computer:///[a-zA-Z0-9_%.+-]+', uri), 'Unrecognized computer URI')
            matches.append(uri)
    check(len(matches) <= 1, 'Ambiguous volume ' + label)
    return matches[0] if matches else None


def thunar_attempt(label, node):
    """Use the same computer:/// virtual entry as the file manager."""
    listing = out('gio', 'list', '-u', '-a', 'standard::display-name,unix::device-file', 'computer:///')
    uri = volume_uri(label, node, listing)
    visible = bool(uri)
    if not visible:
        # A made-up computer:/// entry would fail even if the partition was accessible.
        link = Path('/dev/disk/by-label') / label
        check(str(link.resolve(strict=True)) == node, 'Missing label for hidden volume')
        uri = link.as_uri()
    print('NEKO_THUNAR_VOLUME', label, uri, 'visible' if visible else 'hidden', flush=True)
    out('wmctrl', '-xa', 'Thunar')
    time.sleep(.25)
    window = active()
    check('thunar' in out('xprop', '-id', window, 'WM_CLASS').lower() and not dialog(window),
          'Expected the file manager before entering the path')
    out('xdotool', 'key', '--clearmodifiers', 'ctrl+l')
    time.sleep(.2)
    out('xdotool', 'key', 'ctrl+a')
    out('xdotool', 'type', '--clearmodifiers', '--delay', '12', uri)
    out('xdotool', 'key', 'Return')
    end = time.monotonic() + 10
    while time.monotonic() < end:
        time.sleep(.15)
        current = active()
        if current != window and dialog(current):
            check('thunar' in out('xprop', '-id', current, 'WM_CLASS').lower(),
                  'Unexpected non-Thunar authorization prompt')
            print('NEKO_THUNAR_DIALOG', out('xdotool', 'getwindowname', current), flush=True)
            out('xdotool', 'key', 'Escape')
            time.sleep(.4)
            check(active() == window, 'Thunar did not return to the same window')
            return 'volume-error' if visible else 'hidden-node-error'
    raise RuntimeError('No Thunar error when opening ' + label)


def access(disks):
    result = {}
    for bus, record in disks.items():
        tests = {}
        for label, node in record['partitions'].items():
            if label.endswith('_DATA'):
                tests['thunar'] = thunar_attempt(label, node)
            if label.endswith(('_DATA', '_EFI')):
                reply = subprocess.run(['udisksctl', 'mount', '--no-user-interaction', '-b', node],
                                       capture_output=True, timeout=15, text=True)
                check(reply.returncode != 0 and 'org.freedesktop.UDisks2.Error.NotAuthorized:' in reply.stderr,
                      'Expected policy denial for ' + label + ': ' + reply.stderr[-300:])
                tests[label] = 'NotAuthorized'
        result[bus] = tests
    return result


def main():
    check(os.getuid() == 1000 and Path('/usr/share/nekoos/live-mode').read_text().strip() == 'ephemeral-live'
          and out('findmnt', '-n', '-o', 'FSTYPE', '/') == 'overlay'
          and out('systemd-detect-virt', '--vm') in ('qemu', 'kvm'), 'Not a Live QA guest')
    plans, phase, token = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
    disks = inspect(plans)
    if phase == 'access':
        result = access(disks)
        check(disks == inspect(plans), 'Internal devices changed during the desktop test')
    else:
        result = disks
    print(token, json.dumps(result, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    main()
