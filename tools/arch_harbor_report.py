"""Replay the five media trials without a guest, downloads or executable input from a log."""
import re

import arch_harbor_kit as kit
import arch_harbor_plan as plan
import arch_harbor_player as player
import arch_harbor_signals as signals
from arch_report import require, same, verify_blob
import arch_vm as vm
from arch_wind_report import digests
import windows_harbor_report as ref
import windows_tide_report as clock
from windows_wind_report import fixed, integer

SETTINGS = {'rate': 48000, 'quantum': 1024, 'min-quantum': 1024, 'force-quantum': 0}
OUTPUTS = [signals.SECONDARY, signals.PRIMARY]
AUDIO = dict(sinks=OUTPUTS, default=signals.PRIMARY, sources=[name+'.monitor' for name in OUTPUTS])
COMPONENTS = {phase: dict(qtdemux=phase != 'wine', avdec_h264=phase == 'codecs',
                          avdec_aac=phase == 'codecs', h264parse=True)
              for phase in ('wine', 'demux', 'codecs')}


def medium(data, hashes, binaries):
    kit.verify_plan(data['plan'])
    kit.build.validate(data['build'])
    inputs = {f: hashes['tools/'+f] for f in kit.OBSERVERS}
    fixed(data, dict(clip=ref.MOVIE, binaries=binaries, tide=clock.BINARIES, inputs=inputs),
          ('build', 'plan', 'size', 'checksums', 'sha256'), 'test programs, movie or observer')
    require(integer(data['size'], 87697885, 94*1024**2-1) and vm.valid_digest(data['sha256'])
            and vm.valid_digest(data['checksums']), 'Wrong media inventory')


def check_boot(entry, case, binaries):
    variant = plan.VARIANTS[case]
    extra = ('reserve', 'dedicated') if case == 'repeat' else ()
    fixed(entry, dict(case=case, variant=variant, shutdown=True, components=COMPONENTS,
                      settings=SETTINGS, settings_after=SETTINGS),
          ('before', 'installed', 'after', 'initialize', 'probes', 'bad', 'clock', 'plays', *extra),
          f'{case} boot order, codecs, audio settings or shutdown')
    require(vm.valid_digest(entry['before']) and vm.valid_digest(entry['installed'])
            and entry['before'] != entry['installed'] == entry['after'], 'Unexpected system changes')
    start = entry['initialize']
    fixed(start, dict(cpus=plan.PLATFORM['vcpus'], audio=AUDIO, clip=ref.MOVIE, parts=kit.PROFILES[variant]),
          ('boot', 'init_ms'), 'Wine modules, CPUs, movie or playback-only devices')
    require(re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', start['boot'])
            and integer(start['init_ms'], 1, 320000), 'Missing kernel boot or prefix initialization')
    expected = {phase+'/'+key for phase, keys in plan.PROBES[case].items() for key in keys}
    require(type(entry['probes']) is dict and set(entry['probes']) == expected
            and type(entry['plays']) is dict and set(entry['plays']) == set(plan.PLAYS[case]),
            'Missing decoder, program, restart, route or permission trial')
    probes = {k: player.probe(entry['probes'][k], binaries, k, variant) for k in sorted(expected)}
    probes['bad/x64-Harbor'] = player.probe(entry['bad'], binaries, 'bad/x64-Harbor', variant)
    metrics = dict(probes=probes, clock=clock.assess(entry['clock'], guest=True), plays={})
    plays = metrics['plays']
    for pair in plan.PLAYS[case]:
        stats = player.play(entry['plays'][pair], binaries, pair)
        if pair.endswith('/again'):
            old = plays[pair.split('/')[0]+'/run']['views']
            require(old['ready'] == stats['views']['ready'] and old['moved'] == stats['views']['game'],
                    'Missing save on relaunch or different first frame')
        plays[pair] = stats
    if case == 'repeat':
        fixed(entry['reserve'], dict(output=signals.PRIMARY, sources=[signals.PRIMARY+'.monitor']),
              ('card',), 'dedicated card reservation')
        require(entry['reserve']['card'] in ('0', '1'), 'Unknown virtual card')
        metrics['dedicated_ms'] = signals.dedicated(entry['dedicated'])
    return metrics


def checked(data):
    fixed(data, dict(schema=1, suite='harbor-guest', windows=plan.REFERENCE, result='observed'),
          ('platform', 'sources', 'kit', 'kit_after', 'images', 'after', 'boots', 'png'), 'guest report')
    fixed(data['platform'], plan.PLATFORM, ('qemu',), 'QEMU platform')
    required = {plan.WINDOWS: plan.REFERENCE, plan.BUILD: plan.BUILD_SHA, clock.SOURCE: clock.SOURCE_SHA,
                clock.REFERENCE: clock.REFERENCE_SHA, kit.build.PATCH: kit.build.PATCH_SHA,
                kit.build.CLOCK: kit.build.CLOCK_SHA}
    require(re.fullmatch(r'\d+\.\d+\.\d+', data['platform']['qemu'])
            and digests(data['sources'], plan.SOURCES)
            and all(data['sources'][f] == h for f, h in required.items())
            and digests(data['images'], vm.IMAGE_NAMES) and same(data['after'], data['images'])
            and data['images']['boot-mode.txt'] == ref.sha(b'grub\n') and data['images']['packages.lock'] == plan.BASE,
            'Invalid source, machine, disk or package inventory')
    binaries = plan.references()
    medium(data['kit'], data['sources'], binaries)
    require(data['kit_after'] == data['kit']['sha256'] and digests(data['png'], plan.PREVIEWS)
            and type(data['boots']) is list and len(data['boots']) == len(plan.BOOTS), 'Missing boots or screens')
    boots = {case: check_boot(row, case, binaries) for case, row in zip(plan.BOOTS, data['boots'], strict=True)}
    require(len({row['initialize']['boot'] for row in data['boots']}) == len(boots), 'Reused Wine guest')
    return boots


def sources(data, commit):
    for path in plan.SOURCES:
        verify_blob(commit, path, data['sources'][path])


def summarize(boots):
    failures, clocks, output = [], {}, {}
    for case, boot in boots.items():
        fixed_clock = plan.VARIANTS[case] == 'neko'
        clocks[case] = [trial['max_lead_ms'] for trial in boot['clock'].values()]
        for key, trial in boot['clock'].items():
            if fixed_clock:
                failures.extend(f'{case}/{key}/{f}' for f in trial['failures'])
            elif 'ahead' not in trial['failures']:
                failures.append(f'{case}/{key}/clock-not-reproduced')
        for pair, trial in boot['plays'].items():
            if 'signals' not in trial or pair.endswith('/again'):
                continue
            key = case+'/'+pair
            output[key] = trial['signals']['offsets_ms']
            if fixed_clock:
                failures.extend(f'{key}/{f}' for f in trial['signals']['failures'])
    playable = [trial for case in ('neko', 'repeat') for pair, trial in boots[case]['plays'].items()
                if not pair.endswith('/silent')]
    continuous = [trial for trial in playable if not trial['pauses']]
    return dict(mode='guest', boots=len(boots), controlled_launches=len(playable),
                restored=sum(bool(r['pauses']) for r in playable),
                negatives=sum(v != 'decoded' for b in boots.values() for v in b['probes'].values())+1,
                clock_leads_ms=clocks, offsets_ms=output, dedicated=len(boots['repeat']['dedicated_ms']),
                max_decoded_ms=max(r['decoded_ms'] for r in playable),
                skipped=sum(r['skipped'] for r in continuous), longest_us=max(r['longest_us'] for r in continuous),
                failures=failures, physical_output=False, proton=False)


def validate(data):
    return summarize(checked(data))
