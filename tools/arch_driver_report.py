"""Replay a managed graphics trial. Only locally selected source paths are passed to Git."""
import hashlib
import re

import arch_driver_kit as kit
import arch_driver_trial as trial
import arch_driver_video as media
import arch_graphics_test as ui
from arch_report import require, same, verify_blob
import arch_update as update
import arch_vm as vm

INPUTS = (*update.HELPER_INPUTS, *update.APP_INPUTS, trial.INSTALL, trial.GUARD,
          'tools/arch_driver_trial.py', 'tools/arch_driver_kit.py', 'tools/arch_driver_test.py',
          'tools/arch_driver_report.py', 'tools/arch_render_kit.py', 'tools/arch_graphics_audit.py',
          'tools/arch_snapshot.py', 'tools/arch_update.py', 'tools/arch_storage.py', 'tools/arch_cache.py',
          'tools/arch_release.py', 'tools/arch_release_qa.py', 'arch/sources.sh', 'arch/releases/qa-kernel.json')
SOURCES = ui.SOURCES + INPUTS
VIDEO_SOURCES = tuple(dict.fromkeys((*SOURCES, *media.SOURCES)))
# Full sorted pacman -Q digests for the reviewed desktop and both
# transactions, including packages already present on the image.
INVENTORIES = {
    603: ('f054eba8079cd696d5453d9a830ef8177f3e42c3371316aaefad50a9d65f3a33',
          '35fc0a27338a0b2a9409d3d8b509e3e50429d462e5fcfc516ad4e7d7a94cb347',
          '053235dcf8695c5d05aabefb8288af08686981b2fa03a4849f0866da7aff62d1'),
    609: ('f534ab0320643eb1310e8745f5be0d6ef570c80032705152d0860c4e086a24b4',
          '9a2e365f4686353c75aa426f7526abcce2060c1f1c33e9368630717110e373d0',
          '3322a4e3f952cd1277ecd092aa58db00c5ceeb48f100845c29342acf17bd71c0'),
}
FILES = {kit.BASE: '563f11622319e96411fb6b3b374650737e56901392d5641bb9f7bacb3f05f843',
         kit.NEXT: '046c3750c64fe206c3c73a4bfe1fffa2288b9e9c3ca4373ae786d9c1c6fb2b5d'}
# Live GPU still uses FILES and its own three additional entries.
UPDATE_FILES = {kit.BASE: 'a681a774dd113d5205b28bdaa174a6cf81811b946a30f34b855457e0e272a344',
                kit.NEXT: '00293778aa935457890e43bbf0d0dca443aa65d28ca967719b71c71b7cb4f001'}
# Earlier reports do not establish that the additional files were checked.
PREVIOUS_GUARDS = {
    '03839046899175f74af62a927273d4bd1ee2e7d9fccf1efbdbb0961c31ced6a6':
        '97ac304aff5871831782341cde9a310e2b8853e875943037f1220d3f7b123057',
    '3d87114f2fc8cb25f1b675ea51666a8f0fa1ea5c6371753ef416a905d43e6482':
        '62a66f2cce95da0d96a08b1b6893bd99a0309f98fba6ce1abb2f58f403473896',
}
NOTES = {
    'Маяк 01.txt': 'Маяк на острове\n\nГотовы эскизы башни. Следующий шаг — свет.\n',
    'Маяк 02.txt': 'Маяк на острове\n\nДобавил два источника света и отражение в воде.\n',
    'Маяк 03.txt': 'Маяк на острове\n\nСвет и отражение готовы. Осталось нарисовать лодку.\n',
}
BOOTS = ('init', 'init-verify', 'seed', 'stage-before', 'before-bios', 'before-uefi', 'first-base',
         'stage-incomplete', 'stage-after', 'after-bios', 'after-uefi', 'first-update', 'manual', 'acceleration',
         'acceleration-recovered', 'restored-update', 'before-xorg', 'xorg', 'xorg-recovered', 'repeat')
UEFI = ('before-uefi', 'after-uefi', 'first-update', 'restored-update', 'before-xorg', 'xorg', 'xorg-recovered')
UPDATED = ('after-bios', 'after-uefi', 'first-update', 'acceleration', 'restored-update', 'xorg')
RECOVERIES = {'acceleration-recovered': 'graphics_not_ready', 'xorg-recovered': 'desktop_not_ready'}
INTERRUPTED = ('acceleration', 'xorg')
SELECTED = ('first-base', 'first-update', 'manual', 'acceleration-recovered',
            'restored-update', 'before-xorg', 'xorg-recovered', 'repeat')
RENDERED = (*SELECTED, 'before-bios', 'before-uefi', 'after-bios', 'after-uefi')
VIDEO_BOOTS = ('init', 'init-verify', 'seed', 'stage-before', 'before-bios', 'before-uefi',
               'first-base', 'stage-after', 'after-bios', 'after-uefi', 'first-update', 'manual', 'repeat')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def note_hashes(number):
    return [digest(t.encode()) for t in list(NOTES.values())[:number]]


def source_check(data, commit):
    names = (ui.window_inputs(data['sources'], VIDEO_SOURCES) if data['schema'] == 4
             else ui.sources(data['sources']) + INPUTS)
    for name in names:
        verify_blob(commit, name, data['sources'][name])


def hashes(values, names):
    require(isinstance(values, dict) and set(values) == set(names) and all(vm.valid_digest(h) for h in values.values()),
            'Wrong set of hashes')


def check_kit(medium, schema=3):
    digests = UPDATE_FILES if schema in (3, 4) else FILES
    require(set(medium) == {'sha256', 'size', 'profiles', 'plans'} and vm.valid_digest(medium['sha256'])
            and type(medium['size']) is int and 1334319995 < medium['size'] < 1400 * 1024**2
            and set(medium['plans']) == set(medium['profiles']) == set(FILES), 'Wrong offline kit')
    helper = medium['profiles'][kit.BASE]['probe32']
    require(vm.valid_digest(helper), 'Invalid helper digest')
    for stamp, expected in digests.items():
        plan = medium['plans'][stamp]
        spec = kit.validate(plan, stamp)
        profile = medium['profiles'][stamp]
        require(digest(kit.encode(profile['files'])) == expected and len(profile['files']) == (43 if schema in (3, 4) else 36),
                'Wrong signed files or firmware')
        wanted = dict(schema=1, snapshot=stamp, plan=spec['plan'], kernel=spec['kernel'], version=kit.COMMON,
                      files=profile['files'], repos=plan['repos'], probe32=helper,
                      packages={k: p['version'] for k, p in plan['packages'].items()})
        require(same(profile, wanted), 'Installed profile and approved plan disagree')


def releases(data, installed):
    approved = INVENTORIES[installed]
    require(data['images']['packages.lock'] == approved[0], 'Different driver trial base')
    medium = data['kit']
    check_kit(medium, data['schema'])
    require(medium['sha256'] == data['kit_after'] and set(data['catalogs']) == set(data['verified'])
            == set(trial.NAMES.values()), 'Changed medium or missing generation')
    for sequence, (stamp, key) in enumerate(trial.NAMES.items(), 1):
        spec = kit.PROFILES[stamp]
        profile = medium['profiles'][stamp]
        if data['schema'] >= 2:
            profile = trial.bind_profile(profile, data)
        entry = data['catalogs'][key]
        release = dict(format=1, architecture='x86_64', channel='testing', snapshot=stamp,
                       databases={k: profile['repos'][k] for k in ('core', 'extra')})
        approval = dict(format=1, key_id='qa-drivers', sequence=sequence, expires_utc=entry['expires'])
        expected = digest(update.catalog.payload(release, approval))
        require(same(entry, dict(sequence=sequence, snapshot=stamp, plan=spec['plan'], expires=entry['expires'],
                                 approval=expected)), 'Unrelated approval')
        verified = data['verified'][key]
        info = verified['graphics']
        update.check_graphics_record(dict(graphics=info))
        facts = verified['facts']
        require(facts['PACKAGES'] == approved[sequence] and info['require'] == 'frames'
                and info['guard'] == data['sources'][trial.GUARD] and info['profile'] == digest(kit.encode(profile)),
                'Changed first-boot guard')
        require(same(verified, dict(graphics=info, facts=dict(KERNEL=spec['kernel'], PACKAGES=facts['PACKAGES']),
                                    archive_count=spec['packages'], installed=installed, checked=len(profile['files']))),
                'Wrong package or file inventory')
    old, new = (data['verified'][k] for k in ('before', 'after'))
    require(old['graphics']['initrd'] != new['graphics']['initrd']
            and old['facts']['PACKAGES'] != new['facts']['PACKAGES'], 'Kernel components were not updated')
    require(same(data['history'], update.catalog.checkpoint({'sequence': 2, 'sha256': expected})),
            'Catalog checkpoint changed')


def boots(rows, expected_tags=BOOTS):
    require(isinstance(rows, list) and [r['tag'] for r in rows] == list(expected_tags), 'Missing or repeated boot')
    seen = set()
    for r in rows:
        tag = r['tag']
        firmware = 'uefi' if tag in UEFI else 'bios'
        kernel = kit.PROFILES[kit.NEXT if tag in UPDATED else kit.BASE]['kernel']
        require(re.fullmatch(trial.BOOT_ID, r['boot']) and r['boot'] not in seen, 'Repeated boot id')
        seen.add(r['boot'])
        expected = dict(boot=r['boot'], tag=tag, firmware=firmware, kernel=kernel, shutdown=tag not in INTERRUPTED)
        if tag in RENDERED:
            expected.update(renderer=trial.MODES, checked=kernel)
        require(same(r, expected), 'Wrong kernel, renderer or boot status for ' + tag)


def controls(data):
    expected = {1: trial.PREVIOUS_FAILURES[:-1], 2: trial.PREVIOUS_FAILURES, 3: trial.FAILURES}[data['schema']]
    require(same(data['refused'], list(expected)), 'Missing staging control')
    negative = data['incomplete']
    hashes(negative['before'], ('active', 'previous', 'home'))
    require(len(set(negative['before'].values())) == 3 and
            same(negative, dict(before=negative['before'], after=negative['before'], activation='refused',
                                discarded=True)), 'Changed disks or invalid activation')
    require(same(data['acceleration'], dict(desktop='ready', required='nvidia',
                                             renderer=trial.MODES, refused='acceleration')),
            'Software frames were accepted as acceleration')
    require(same(data['xorg'], dict(file=trial.XCONF, line=1, rejected='NekoInvalidDirective')),
            'No Xorg configuration error')
    hashes(data['screens'], ('first-update', *RECOVERIES))
    selections(data, SELECTED)


def selections(data, tags):
    selected = data['selections']
    require(set(selected) == set(tags) and set(data['documents']) == {'seed', *tags},
            'Missing selections or documents')
    home = data['documents']['seed']['home']
    require(re.fullmatch(trial.BOOT_ID, home), 'Invalid HOME UUID')
    before, after = [selected[k]['generation'] for k in ('first-base', 'first-update')]
    require(before != after and update.ID.fullmatch(before) and update.ID.fullmatch(after), 'Wrong generation ids')
    for tag in ('seed', *tags):
        count = 1 if tag in ('seed', 'first-base') else 2 if tag == 'first-update' else 3
        require(same(data['documents'][tag], dict(home=home, sha256=note_hashes(count))),
                'Wrong volume or changed document')
        if tag != 'seed':
            generation, snapshot = (after, kit.NEXT) if tag in UPDATED else (before, kit.BASE)
            require(same(selected[tag], dict(generation=generation, snapshot=snapshot, armed=tag != 'repeat',
                                             reason=RECOVERIES.get(tag))), 'Wrong selection after ' + tag)


def validate(data, *, video=False):
    required = ('schema sources platform images after kit kit_after result boots catalogs verified documents '
                'selections screens history').split()
    required.extend(['video'] if video else ['refused', 'incomplete', 'acceleration', 'xorg'])
    require(isinstance(data, dict) and type(data.get('schema')) is int
            and data['schema'] in (1, 2, 3, 4) and (data['schema'] == 4) is video,
            'Wrong driver report type. Use --video only for the media cycle')
    if data['schema'] == 2:
        require(PREVIOUS_GUARDS.get(data['sources'][trial.GUARD]) == data['sources']['tools/arch_driver_trial.py'],
                'Missing extended runtime checks')
    if data['schema'] >= 2:
        required.append('adapters')
        group = data['adapters']
        steps = ('seed', 'before', 'after') if video else ('seed', 'before', 'incomplete', 'after')
        expected = {key: ['1af4:1050=virtual'] for key in steps}
        require(vm.valid_digest(group['probe']) and same(group, dict(expected, probe=group['probe'])),
                'Changed or missing required graphics device')
    else:
        # Only the two historical trials predate the hardware binding.
        require(data['sources'][trial.GUARD] == '49685036b0be4f78fc78c3d7ec7a2b4787f82fefca766bfb0f492196281ef1b0'
                and data['sources']['tools/arch_driver_trial.py'] ==
                'c0c33e2a9f76ce71daad65496d9766242363b06b27211a43a15bee654625eff9', 'Missing adapter evidence')
    require(set(data) == set(required) and data['result'] == 'passed', 'Incomplete managed driver trial')
    config = data['platform']
    extra = {}
    if video:
        cpus = config.get('playback_cpus')
        require(type(cpus) is int and cpus in (2, 4), 'Unknown playback CPU count')
        extra['playback_cpus'] = cpus
    require(config['accelerator'] in ('kvm', 'tcg') and re.fullmatch(r'\d+\.\d+\.\d+[\w.+~-]*', config['qemu'])
            and same(config, dict(machine='q35', gpu='virtio-vga', physical=False, network='none',
                                  memory_mb=2048, vcpus=2, qemu=config['qemu'], accelerator=config['accelerator'], **extra)),
            'Not the offline virtio control')
    paths = ui.sources(data['sources'])
    require(paths != ui.PRE_SCENE, 'Missing the frame test')
    hashes(data['sources'], ui.window_inputs(data['sources'], VIDEO_SOURCES) if video else paths + INPUTS)
    hashes(data['images'], vm.IMAGE_NAMES)
    require(data['after'] == data['images'], 'Desktop template changed')
    releases(data, 603 if paths == ui.PRE_VIDEO else 609)
    if video:
        boots(data['boots'], VIDEO_BOOTS)
        hashes(data['screens'], ('first-update',))
        selections(data, media.TAGS)
        return dict(boots=len(VIDEO_BOOTS), desktop_checks=len(set(VIDEO_BOOTS) & set(RENDERED)),
                    recoveries=0, controls=0, documents=len(NOTES), archives=113, physical=False,
                    accelerated=False, video=media.validate(data))
    boots(data['boots'])
    controls(data)
    return dict(boots=len(BOOTS), desktop_checks=len(RENDERED), recoveries=len(RECOVERIES),
                controls=len(data['refused']), documents=len(NOTES), archives=113, physical=False, accelerated=False)
