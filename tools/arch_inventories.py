#!/usr/bin/env python3
"""Check the ordinary and managed catalog against two pinned Arch snapshots, without writing policy."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/apps'))
import arch_app as base
import arch_vm as vm
import neko_managed as plans


ARCHIVES = {'thunar-archive-plugin', 'xarchiver', '7zip'}
VIDEO = {'mpv', 'libsixel', 'luajit', 'mujs', 'openal', 'uchardet'}
LOCK = {'dbus-glib', 'gobject-introspection-runtime', 'libgirepository', 'python-gobject', 'xfce4-screensaver'}
# Complete delta from the 474-package archive profile, including dependencies.
AUDIO = set((
    'abseil-cpp alsa-card-profiles bluez-libs cairomm-1.16 glibmm-2.68 graphene gssdp '
    'gst-plugins-bad-libs gst-plugins-base-libs gstreamer gtk4 gtkmm-4.0 gupnp gupnp-igd '
    'libebur128 libfdk-aac libfreeaptx libkeybinder3 liblc3 libldac libmysofa libnice '
    'libpipewire libsigc++-3.0 libwireplumber libxkbcommon-x11 lilv lua lv2 orc pangomm-2.48 '
    'pavucontrol pipewire pipewire-alsa pipewire-audio pipewire-pulse sbc serd sord spandsp '
    'sratom webrtc-audio-processing-1 wireplumber xdg-desktop-portal xdg-desktop-portal-gtk '
    'xfce4-pulseaudio-plugin zix'
).split())


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def check_template(digest):
    require(digest in (base.BASE, base.BEFORE_VIDEO, base.BEFORE_LOCK, base.BEFORE_AUDIO, base.BEFORE_ARCHIVES),
            'Нет проверенного плана приложений для этого packages.lock. '
            'Сверьте состав образа и снимки через tools/arch_inventories.py.')


def package_versions(folder, pins, wanted, *, metadata=None):
    versions = {}
    require(set(pins) == {'core', 'extra'}, 'Expected exactly core and extra databases')
    for repo, pin in pins.items():
        path = folder / (repo + '.db')
        require(0 < vm.safe_regular(path).st_size <= 32 * 1024**2, 'Invalid database size')
        data = vm.read_regular(path)
        require(hashlib.sha256(data).hexdigest() == pin, f'Unexpected {repo} database')
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as archive:
            for member in archive:
                if not member.name.endswith('/desc'):
                    continue
                name = member.name.split('/')[0].rsplit('-', 2)[0]
                if name not in wanted:
                    continue
                require(member.isfile() and member.size < 1024**2 and name not in versions, 'Invalid entry ' + name)
                lines = archive.extractfile(member).read().decode().splitlines()
                require(lines[lines.index('%NAME%') + 1] == name, 'Inconsistent name ' + name)
                versions[name] = lines[lines.index('%VERSION%') + 1]
                if metadata is not None:
                    filename = lines[lines.index('%FILENAME%') + 1]
                    archive_bytes = int(lines[lines.index('%CSIZE%') + 1])
                    installed_bytes = int(lines[lines.index('%ISIZE%') + 1])
                    checksum = lines[lines.index('%SHA256SUM%') + 1]
                    row = f'{repo} {name} {versions[name]} {filename} {archive_bytes} {checksum}\n'
                    metadata[name] = (archive_bytes, installed_bytes, row)
    require(set(versions) == wanted, 'Missing package metadata: ' + ', '.join(sorted(wanted - set(versions))))
    return versions


def listing(packages):
    return ''.join(f'{name} {packages[name]}\n' for name in sorted(packages))


def verify_family(family, template, snapshots):
    results = {}
    for day, variants in family.items():
        versions = snapshots[day]
        results[day] = {}
        for optional, approved in variants.items():
            names = set(template).union(optional)
            if 'flatpak' in names:
                names.update(plans.support_plan(family)[0])
            output = listing({key: versions[key] for key in names})
            actual = hashlib.sha256(output.encode()).hexdigest()
            require(actual == approved, f'Inventory mismatch for {day} {optional}: {actual}')
            record = {'snapshot': day, 'facts': {'PACKAGES': actual}}
            snapshot, found, result = plans.match_inventory(record)
            require(snapshot == day and found == set(optional) and result is family, 'Ambiguous package inventory')
            if day == base.SNAPSHOT and set(optional) <= {base.PACKAGE}:
                require(base.package_state(output) == bool(optional), 'Ordinary and managed catalog disagree')
            results[day]['+'.join(optional) or 'base'] = actual
    return results


def budgets(family, template, snapshots, metadata):
    base_versions, target = snapshots[base.SNAPSHOT], snapshots[plans.TESTING]
    changed = {key for key in template if base_versions[key] != target[key]}
    updates, size = plans.system_plan(family)
    require(set(updates) == changed and len(updates) == len(changed)
            and sum(metadata[key][0] for key in changed) == size, 'System upgrade differs from the preview')
    deps, download, installed, digest = plans.support_plan(family)
    added = set(deps) | {'flatpak'}
    require(not added.intersection(template) and len(added) == len(deps) + 1
            and sum(metadata[key][0] for key in added) == download
            and sum(metadata[key][1] for key in added) == installed,
            'Flatpak dependency list or size differs from the preview')
    rows = ''.join(sorted(metadata[key][2] for key in added))
    require(hashlib.sha256(rows.encode()).hexdigest() == digest, 'Unreviewed Flatpak package selection')
    return {'system': sorted(changed), 'system_download': size, 'support': sorted(added),
            'support_download': download, 'support_size': installed, 'support_selection': digest}


def verify(lock, directory, testing):
    raw = vm.read_regular(lock)
    packages = dict(row.split() for row in raw.decode().splitlines())
    require(listing(packages).encode() == raw and (VIDEO | LOCK | AUDIO | ARCHIVES).issubset(packages),
            'Expected sorted pacman -Q output with video, screen lock, archive and audio tools')
    release = vm.read_json(ROOT / 'arch/releases/testing.json')
    require(release['snapshot'] == plans.TESTING, 'Unexpected testing release')
    names = set(packages).union({'librewolf', base.PACKAGE})
    first = package_versions(directory, base.DATABASES, names)
    metadata = {}
    second = package_versions(testing, release['databases'], names.union(plans.OLDER_DEPS, {'flatpak'}),
                              metadata=metadata)
    require(all(v == first[k] for k, v in packages.items()), 'Template versions differ from the build databases')
    snapshots = {base.SNAPSHOT: first, plans.TESTING: second}
    report = {'result': 'passed', 'build_databases': base.DATABASES, 'testing_databases': release['databases'],
              'added': {key: first[key] for key in sorted(VIDEO)}, 'budgets': {}}
    for label, family, omit in (('current', plans.INVENTORIES, set()),
                                ('lock', plans.BEFORE_VIDEO, VIDEO),
                                ('audio', plans.BEFORE_LOCK, VIDEO | LOCK),
                                ('archives', plans.BEFORE_AUDIO, VIDEO | LOCK | AUDIO),
                                ('before', plans.BEFORE_ARCHIVES, VIDEO | LOCK | AUDIO | ARCHIVES)):
        template = set(packages) - omit
        report[label] = verify_family(family, template, snapshots)
        report['budgets'][label] = budgets(family, template, snapshots, metadata)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('testing', type=Path, help='directory containing the approved testing core.db and extra.db')
    parser.add_argument('--lock', type=Path, default=ROOT / 'out/arch/images/packages.lock')
    parser.add_argument('--build-db', type=Path, default=ROOT / 'build/arch/rootfs/var/lib/pacman/sync')
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.lock, args.build_db, args.testing), indent=2))
    except (OSError, RuntimeError, KeyError, ValueError, IndexError, tarfile.TarError) as error:
        sys.exit(f'NEKO_INVENTORY_FAILED: {error}')
