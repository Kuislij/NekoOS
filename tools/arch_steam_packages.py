#!/usr/bin/env python3
"""Reproduce the opt-in profile's inventory from the pinned Arch databases and package cache."""
import base64
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_graphics_audit as audit
import arch_personal as personal
import arch_snapshot as snapshot
import arch_vm as vm

require = snapshot.require


def fields(raw):
    values = {}
    for group in raw.decode('utf-8').strip().split('\n\n'):
        key, *data = group.splitlines()
        require(key.startswith('%') and key.endswith('%') and key not in values, 'Invalid pacman metadata')
        values[key] = '|'.join(data)
    return values


def inventory(root):
    system = root / 'build/arch/games/rootfs'
    config, pins = audit.pins(system)
    pins['multilib'] = config['MULTILIB_SHA256']
    raw = vm.read_regular(root / personal.GAMES_TEMPLATE / 'packages.lock')
    require(audit.digest(raw) == personal.GAMES_PACKAGES, 'Unreviewed Steam package list')
    wanted = dict(line.split() for line in raw.decode().splitlines())
    cache = vm.safe_directory(root / 'cache/arch/packages')
    bootstrap = root / 'cache/arch' / ('bootstrap-' + config['BOOTSTRAP_VERSION'] + '.tar.zst')
    snapshot.verify_file(bootstrap, config['BOOTSTRAP_SHA256'], 512 * 1024**2)
    entries = set(subprocess.check_output(['tar', '--zstd', '-tf', bootstrap], timeout=120,
                                          stderr=subprocess.DEVNULL, text=True).splitlines())
    rows = {}
    for repo, pin in pins.items():
        db = system / 'var/lib/pacman/sync' / (repo + '.db')
        require(vm.safe_regular(db).st_size <= 32 * 1024**2, 'Unexpected database size')
        raw = vm.read_regular(db)
        require(hashlib.sha256(raw).hexdigest() == pin, 'Wrong database for ' + repo)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            for entry in archive:
                if not entry.name.endswith('/desc'):
                    continue
                name = entry.name.split('/')[0].rsplit('-', 2)[0]
                if name not in wanted:
                    continue
                require(entry.isfile() and entry.size < 1024**2, 'Unexpected package entry')
                meta = fields(archive.extractfile(entry).read())
                version = wanted[name]
                require(name == meta['%NAME%'] and version == meta['%VERSION%'] and name not in rows,
                        'Ambiguous package or wrong version for ' + name)
                filename = meta['%FILENAME%']
                require(snapshot.FILE.fullmatch(filename) and filename.startswith(name + '-')
                        and filename.endswith('.pkg.tar.zst'), 'Invalid package filename')
                digest = meta['%SHA256SUM%']
                signature = base64.b64decode(meta['%PGPSIG%'], validate=True)
                require(snapshot.SHA.fullmatch(digest) and signature, 'Unsigned entry ' + name)
                if f'root.x86_64/var/lib/pacman/local/{name}-{version}/desc' in entries:
                    source = 'bootstrap'
                else:
                    snapshot.verify_file(cache / filename, digest, int(meta['%CSIZE%']))
                    require(vm.read_regular(cache / (filename + '.sig')) == signature,
                            'Unexpected signature for ' + name)
                    source = 'package'
                values = (name, version, repo, meta.get('%BASE%', name), meta['%LICENSE%'], meta['%URL%'],
                          digest, source)
                require(all(s and '\t' not in s and '\n' not in s for s in values), 'Invalid metadata for ' + name)
                rows[name] = '\t'.join(values)
    require(rows.keys() == wanted.keys(), 'Incomplete package inventory')
    header = 'name\tversion\trepo\tpkgbase\tlicenses\turl\tarchive_sha256\tsource\n'
    return header + ''.join(rows[name] + '\n' for name in wanted)


if __name__ == '__main__':
    try:
        sys.stdout.write(inventory(ROOT))
    except (OSError, ValueError, RuntimeError, tarfile.TarError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_STEAM_INVENTORY_FAILED: {error}')
