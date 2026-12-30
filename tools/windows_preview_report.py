"""Replay a disposable preview's public release proof and desktop events offline."""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_vm as vm
import arch_windows_preview as preview
import windows_preview_bundle as bundle
from windows_desktop_build import require, sha
from windows_native_report import read

PUBLIC = {'authority.gpg', 'release.tsv.sig'}
TRUST = PUBLIC | {'windows-control', 'windows-defaults', 'neko-apps-gtk', 'panel.py',
                  'org.nekoos.windows.policy', 'release.tsv'}

# Historical reports pin both the package builder and the privileged
# helper to the desktop they were measured on. New trials use bundle.BASE.
BEFORE_VIDEO = 'f054eba8079cd696d5453d9a830ef8177f3e42c3371316aaefad50a9d65f3a33'
HISTORICAL_INPUTS = {
    ('068a52a984a3fe8ce5521c14c58384dd9d01740dd4af562091d16019c45624bc',
     '31739789efdf29cacdcf1d13a07f4b3d853cecf3edb14256c371074859c7b7db'),
    ('733651b933511c339a1d932be59012eab2b337497c242e8ddd1e9b9c9d10fce9',
     '8b3458290fae24129869ed7397e639683b01ce722c93070fdff8cd507d50aca3'),
}


def checksums(rows, keys):
    require(set(rows) == set(keys) and all(vm.valid_digest(value) for value in rows.values()),
            'Missing or invalid prepared files')


def release(data, reviewed, *, verify_signature=False):
    require(data['schema'] == 1 and data['snapshot'] == bundle.kit.SNAPSHOT
            and re.fullmatch('[A-F0-9]{40}', data['signer']), 'Unexpected signing identity or snapshot')
    rows = data['packages']
    checksums(data['trust'], TRUST)
    version = rows[bundle.COMPONENT]['version']
    checksums(data['inputs'], bundle.sources_for(version))
    pair = (data['inputs']['tools/windows_preview_bundle.py'], data['inputs']['compat/windows/desktop/control.rs'])
    require(data['base'] == (BEFORE_VIDEO if pair in HISTORICAL_INPUTS else bundle.BASE),
            'Different desktop package set for this component')
    require(reviewed == bundle.reviewed(vm.ROOT, version), 'Different release review')
    require(set(data['public']) == PUBLIC, 'Expected exactly a public key and detached signature')
    public = {}
    for key in PUBLIC:
        raw = base64.b64decode(data['public'][key], validate=True)
        require(0 < len(raw) <= 65536 and sha(raw) == data['trust'][key], 'Inconsistent public data')
        public[key] = raw
    name = bundle.COMPONENT
    own = rows[name]
    result = reviewed['builds'][0]
    require(len(reviewed['builds']) == 2 and result == reviewed['builds'][1]
            and own['filename'] == reviewed['package']
            and own['license'] == ['LicenseRef-NekoOS-Local'] and own['origin'] == 'nekoos-local'
            and result[reviewed['package']] == {'bytes': own['bytes'], 'sha256': own['sha256']}
            and data['sources'] == result[reviewed['sources']]['sha256'], 'Different local build')
    for package, row in rows.items():
        require(re.fullmatch('[a-z0-9-]+', package) and 0 < row['installed'] < 2**31
                and type(row['installed']) is int and type(row['bytes']) is int and vm.valid_digest(row['signature'])
                and isinstance(row['license'], list) and row['license'] and row['upstream'].startswith('https://'),
                'Incomplete package provenance')
        if package != name:
            key = package + '-' + row['version']
            require(bundle.ARCH.get(key) == (row['filename'], row['bytes'], row['sha256'])
                    and row['origin'] == 'arch-' + bundle.kit.SNAPSHOT, 'Unexpected Arch package')
    require(len(rows) == len(bundle.ARCH) + 1 and
            {key + '-' + row['version'] for key, row in rows.items() if key != name} == set(bundle.ARCH),
            'Wrong set of dependencies')
    manifest = bundle.text(rows)
    require(sha(manifest) == data['trust']['release.tsv'], 'Different release manifest')
    if verify_signature:
        # This only checks the signed statement archived with the test.
        # The live installer separately pins both key and release, and rejects expiry.
        with tempfile.TemporaryDirectory(prefix='neko-preview-check-') as name:
            folder = Path(name)
            for key, raw in public.items():
                (folder / key).write_bytes(raw)
            (folder / 'release.tsv').write_bytes(manifest)
            check = subprocess.run(['gpgv', '--homedir', folder, '--keyring', folder / 'authority.gpg',
                                    '--status-fd=1', folder / 'release.tsv.sig', folder / 'release.tsv'],
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
            valid = [line.split()[2].decode('ascii') for line in check.stdout.splitlines()
                     if line.startswith(b'[GNUPG:] VALIDSIG ')]
            require(check.returncode == 0 and valid == [data['signer']], 'Unverified catalog signature')
    return dict(packages=len(rows), bytes=sum(r['bytes'] for r in rows.values()),
                installed=sum(r['installed'] for r in rows.values()), signed_catalog_checked=verify_signature)


def summary(data, *, check_sources=False, verify_signature=False):
    require(type(data['schema']) is int and data['schema'] in (1, 2)
            and data['suite'] == 'windows-preview' and data['result'] == 'passed'
            and data['offline'] is True and data['acceleration'] in ('kvm', 'tcg')
            and data['boots'] == ['bios', 'uefi'], 'Expected two complete offline boots')
    checksums(data['images'], vm.IMAGE_NAMES)
    require(data['images']['packages.lock'] == data['component']['base'], 'Different system base')
    checksums(data['inputs'], preview.HARNESS)
    checksums(data['media'], {'anchor', 'packages'})
    require(data['media']['anchor'] != data['media']['packages'], 'Trust and package media must be distinct')
    component = data['component']
    require('predecessor' not in component, 'Clean install expected, not an update')
    version = component['packages'][bundle.COMPONENT]['version']
    result = release(component, bundle.reviewed(vm.ROOT, version), verify_signature=verify_signature)
    if check_sources:
        require(preview.sources(vm.ROOT) == data['inputs'] and component['inputs'] == {
            source: vm.sha256_file(vm.ROOT / source) for source in bundle.sources_for(version)}, 'Preview inputs changed')
    cycle = data['schema'] == 2
    expected = ['desktop-bios', 'media', 'denials']
    if cycle:
        expected += ['low-space']
    expected += ['cancel', 'confirm', 'install', 'associate', 'profiles']
    pictures = {'cancel', 'confirm', 'install', 'reopen'}
    games = 'games' in data
    samples = 'local' in data
    if samples:
        require(cycle and not games, 'The local test requires its own clean profile')
        expected += ['local-install']
        result['local'] = preview.local.verify(data['local'], current=check_sources)
    require(games == ('reference' in data), 'Missing game test results')
    if games:
        expected += ['play']
        captures = preview.CYCLE if cycle else preview.CAPTURES
        require(sorted(data['games']) == sorted(captures), 'Missing game stages')
        preview.game.verify(data['reference'], data['reference']['fixture'])
        preview.verify_games(data)
        pictures.update(shot for shots in captures.values() for shot in shots)
    expected += ['desktop-uefi', 'reopen']
    if games or samples:
        expected += ['close', 'resume' if games else 'local-reopen', 'centre']
    expected += ['user-choice', 'remove', 'user-restored']
    if games:
        expected += ['after-removal']
    if cycle:
        expected += ['reinstall']
        pictures.add('reinstall')
        if games:
            expected += ['second-close', 'again', 'second-centre']
        expected += ['second-remove', 'services']
        if samples:
            expected += ['documents']
        if games:
            expected += ['final']
    require(data['checks'] == expected, 'Unexpected check sequence')
    checksums(data['captures'], pictures)
    require(len(set(data['captures'].values())) == len(pictures), 'Repeated capture')
    return dict(result, boots=data['boots'], checked=len(expected), plays=(7 if cycle else 5) if games else 0)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('report', type=Path)
    cli.add_argument('--check-sources', action='store_true')
    cli.add_argument('--verify-signature', action='store_true', help='verify the archived catalog with gpgv')
    args = cli.parse_args()
    try:
        print(json.dumps(summary(read(args.report), check_sources=args.check_sources,
                                 verify_signature=args.verify_signature), indent=2))
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_PREVIEW_INVALID {error}')
