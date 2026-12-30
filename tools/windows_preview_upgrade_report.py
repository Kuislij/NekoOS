"""Replay the pair of signed catalogs, copy selection and observed Xfce progress."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_preview_upgrade as trial
import arch_vm as vm
import arch_windows_preview as preview
import windows_preview_bundle as bundle
import windows_preview_report as report
from windows_desktop_build import require
from windows_native_report import read

OLD = 'neko-windows ' + bundle.PREVIOUS
NEW = 'neko-windows ' + bundle.VERSION
PAIR = ('system', 'data')
ACTIONS = ('baseline', 'reject-interruption', 'reject-save', 'activate', 'rollback')
BASE = ['desktop', 'data', 'before', 'prepare']
CHANGE = ['confirm', 'approve', 'updated']
CHECKS = {
    'baseline': ['fresh', 'data', 'desktop', 'media', 'cancel', 'confirm', 'install', 'associate', 'play',
                 'profiles', 'baseline'],
    'interrupted': BASE + ['denials', 'busy', 'hook', 'confirm', 'approve', 'interrupted'],
    'damaged': BASE + CHANGE + ['damage', 'after'],
    'candidate': BASE + CHANGE + ['after', 'resume'],
    'restored': ['desktop', 'data', 'recover', 'restored', 'again'],
}
CAPTURES = {'baseline': ('review', 'play-portable', 'wizard'), 'interrupted': ('busy-upgrade',),
            'damaged': (), 'candidate': ('candidate-confirm', 'menu', 'play-menu'), 'restored': ('play-again',)}
OBSERVE = {'baseline': ['baseline'], 'interrupted': ['before', 'busy'], 'damaged': ['before', 'after'],
           'candidate': ['before', 'after', 'resume'], 'restored': ['restored', 'again']}


def inputs(data, *, check_sources=False, verify_signature=False):
    require(type(data['schema']) is int and data['schema'] == 1 and data['suite'] == 'windows-preview-upgrade'
            and data['offline'] is True and data['acceleration'] in ('kvm', 'tcg'), 'Unexpected trial')
    report.checksums(data['images'], vm.IMAGE_NAMES)
    report.checksums(data['inputs'], trial.TOOLS)
    report.checksums(data['template'], PAIR)
    require(data['template']['system'] == data['images']['system-template.img'], 'Unexpected reference')
    require(set(data['components']) == set(data['media']) == {'old', 'new'}, 'Expected two releases')
    old, new = (data['components'][name] for name in ('old', 'new'))
    require('predecessor' not in old and new['predecessor'] == old['trust']['release.tsv']
            and old['signer'] != new['signer'] and old['trust']['release.tsv'] != new['trust']['release.tsv'],
            'Unbound or identical releases')
    for key, version in [('old', bundle.PREVIOUS), ('new', bundle.VERSION)]:
        component = data['components'][key]
        require(data['images']['packages.lock'] == component['base'], 'Different system base')
        report.checksums(data['media'][key], ('anchor', 'packages'))
        report.release(component, bundle.reviewed(vm.ROOT, version), verify_signature=verify_signature)
        require(component['packages'][bundle.COMPONENT]['version'] == version, 'Unexpected revision')
        if check_sources:
            require(component['inputs'] == {p: vm.sha256_file(vm.ROOT / p) for p in bundle.sources_for(version)},
                    'Changed package inputs')
    require(len({v for r in data['media'].values() for v in r.values()}) == 4, 'Repeated media')
    for name in old['packages']:
        if name != bundle.COMPONENT:
            require(old['packages'][name] == new['packages'][name], 'Dependency changed')
    if check_sources:
        require(data['inputs'] == trial.sources(), 'Changed update test inputs')
    preview.game.verify(data['reference'], data['reference']['fixture'])


def parents(data, stage):
    if stage == 'baseline':
        return data['template']
    original = data['records']['baseline']
    require(original['decision'] == 'baseline', 'Missing accepted baseline')
    parent = dict(original['files'])
    if stage == 'restored':
        current = data['records']['candidate']
        require(current['decision'] == 'activate', 'Cannot restore from unapproved data')
        parent['data'] = current['files']['data']
    return parent


def initial(data):
    base = data['records']['baseline']
    state = base['observations']['baseline']['before']
    require(state['document'] == preview.kit.digest(b'Outside\n') and state['package'] == OLD
            and all(vm.valid_digest(state[k]) for k in ('shortcut', 'folders', 'handlers')),
            'Wrong initial release, shortcut or document')
    profiles = state['profiles']
    require(set(profiles) == {'x86', 'x64'} and profiles['x86']['profile'] != profiles['x64']['profile'],
            'Missing or shared profile')
    for arch, item in profiles.items():
        require(item['save'] == preview.save_digest(arch, '1.2') and vm.valid_digest(item['profile'])
                and item['binary'] == data['reference']['fixture']['binaries'][arch]['Game.exe']
                and item['permissions'] == ['input-copy', 'private-data', 'private-window']
                and item['denied'] == ['host-admin', 'host-clipboard', 'host-devices',
                                      'host-displays', 'host-home', 'network'], 'Wrong save, profile or access')
    return state


def session(data, games, end, phase=None):
    if phase:
        preview.check_launches(data['reference'], phase, games['events'],
                               {arch: row['profile'] for arch, row in end['profiles'].items()})
    require(games == dict(events=games['events'] if phase else [], saves=sorted(
            row['save'] for row in end['profiles'].values()), shortcut=end['shortcut'], document=end['document']),
            'Unexpected save, shortcut or document')


def check(data, item, before, phase=None):
    require(item['before'] == before, 'Did not resume from the expected files and permissions')
    after = deepcopy(before)
    if phase:
        for _, arch, _, end in preview.LAUNCHES[phase]:
            after['profiles'][arch]['save'] = preview.save_digest(arch, end)
    require(item['after'] == after, 'Unapproved profile or access change')
    session(data, item['games'], after, phase)
    return after


def decide(data, stage):
    record = data['records'][stage]
    report.checksums(record['files'], PAIR)
    report.checksums(record['captures'], CAPTURES[stage])
    require(record['parent'] == parents(data, stage) and set(record['allocated']) == set(PAIR)
            and all(type(n) is int and n > 0 for n in record['allocated'].values())
            and all(record['files'][key] != record['parent'][key] for key in PAIR), 'Wrong source or unchanged disk')
    require(record['checks'] == CHECKS[stage] and record['boot'] == ('bios' if stage == 'baseline' else 'uefi')
            and record['shutdown'] == ('interrupted' if stage == 'interrupted' else 'clean'),
            'Wrong checks, firmware or shutdown')
    items = record['observations']
    require(set(items) == set(OBSERVE[stage]), 'Unexpected observations')
    start = initial(data)
    if stage == 'baseline':
        check(data, items['baseline'], start)
        session(data, record['games']['play'], start, 'play')
        return 'baseline'
    if stage == 'restored':
        latest = data['records']['candidate']['observations']['resume']['after']
        restored = dict(latest, package=OLD)
        check(data, items['restored'], restored)
        check(data, items['again'], restored, 'again')
        return 'rollback'
    check(data, items['before'], start)
    if stage == 'interrupted':
        check(data, items['busy'], start, 'busy')
        return 'reject-interruption'
    expected = dict(start, package=NEW)
    if items['after']['before'] != expected:
        # Only the negative control may differ, and only in the known slot.
        damaged = deepcopy(expected)
        damaged['profiles']['x64']['save'] = preview.kit.digest(b'changed on candidate\n')
        require(stage == 'damaged', 'Rejecting unexpected regression in the new component')
        check(data, items['after'], damaged)
        return 'reject-save'
    require(stage == 'candidate', 'Failed to detect the deliberately changed save')
    check(data, items['after'], expected)
    check(data, items['resume'], expected, 'resume')
    return 'activate'


def summary(data, *, check_sources=False, verify_signature=False):
    inputs(data, check_sources=check_sources, verify_signature=verify_signature)
    require(data['result'] == 'passed' and set(data['records']) == set(trial.STAGES), 'Incomplete trial')
    disks, shots = set(data['template'].values()), set()
    for stage, decision in zip(trial.STAGES, ACTIONS, strict=True):
        record = data['records'][stage]
        require(decide(data, stage) == record['decision'] == decision, 'Different selection')
        for key, seen in [('files', disks), ('captures', shots)]:
            for digest in record[key].values():
                require(digest not in seen, 'Duplicate disk or capture')
                seen.add(digest)
    return dict(boots=len(trial.STAGES), launches=sum(map(len, preview.LAUNCHES.values())),
                decisions=ACTIONS, final=OLD, signatures_checked=verify_signature)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('report', type=Path)
    cli.add_argument('--check-sources', action='store_true')
    cli.add_argument('--verify-signature', action='store_true')
    args = cli.parse_args()
    try:
        print(json.dumps(summary(read(args.report), check_sources=args.check_sources,
                                 verify_signature=args.verify_signature), sort_keys=True))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f'Incomplete upgrade proof: {error}')
