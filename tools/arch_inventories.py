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


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def check_template(digest):
    require(digest in (base.BASE, base.BEFORE_ARCHIVES),
            'Нет проверенного плана приложений для этого packages.lock. '
            'Сверьте состав образа и снимки через tools/arch_inventories.py.')


def package_versions(folder, pins, wanted):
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
                names.update(plans.SUPPORT_DEPS)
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


def verify(lock, directory, testing):
    raw = vm.read_regular(lock)
    packages = dict(row.split() for row in raw.decode().splitlines())
    require(listing(packages).encode() == raw and ARCHIVES.issubset(packages),
            'Expected the new sorted pacman -Q output including the archive tools')
    release = vm.read_json(ROOT / 'arch/releases/testing.json')
    require(release['snapshot'] == plans.TESTING, 'Unexpected testing release')
    names = set(packages).union({'librewolf', base.PACKAGE})
    first = package_versions(directory, base.DATABASES, names)
    second = package_versions(testing, release['databases'], names.union(plans.SUPPORT_DEPS, {'flatpak'}))
    require(all(v == first[k] for k, v in packages.items()), 'Template versions differ from the build databases')
    require({k for k in packages if first[k] != second[k]} == set(plans.SYSTEM_UPDATES),
            'Full upgrade changes a different set of packages')
    snapshots = {base.SNAPSHOT: first, plans.TESTING: second}
    current = verify_family(plans.INVENTORIES, packages, snapshots)
    prior = verify_family(plans.BEFORE_ARCHIVES, set(packages) - ARCHIVES, snapshots)
    return {'result': 'passed', 'build_databases': base.DATABASES, 'testing_databases': release['databases'],
            'added': {key: first[key] for key in sorted(ARCHIVES)}, 'before': prior, 'current': current}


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
