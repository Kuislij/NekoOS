"""Shared protocol for the five offline #87 trials and their read-only replay."""
import windows_harbor_report as ref
import windows_tide_report as clock
import arch_harbor_build as build
import arch_vm as vm
from arch_report import require

WINDOWS = 'docs/validation/harbor-windows-2026-12-30.json'
REFERENCE = 'e93ff2da0edd22219f952f5e1991a02555cd1d6a7723e1bc4fe2712300b1ede0'
BUILD = 'docs/validation/harbor-clock-build-2026-12-30.json'
BUILD_SHA = '6264ef6924c36d9b4081c8e2a91110e7834a75dc3b6899430b428d7a158e6326'
BASE = 'f534ab0320643eb1310e8745f5be0d6ef570c80032705152d0860c4e086a24b4'
DAMAGED = 'e05f0aee51b0982316afde7d00f613b83610a64fbda642559c7b65e7a23c3e0d'
SOURCES = tuple(dict.fromkeys((*ref.SOURCES, WINDOWS, BUILD, build.PATCH, build.CLOCK, clock.SOURCE,
                               clock.REFERENCE, 'docs/windows-audio-clock.md', 'tools/Test-WindowsTide.ps1',
                               'os', 'scripts/arch.sh', *('tools/' + name + '.py' for name in (
                                   'arch_harbor_build', 'arch_harbor_kit', 'arch_harbor_guest',
                                   'arch_harbor_audio', 'arch_harbor_vm', 'arch_harbor_plan',
                                   'arch_harbor_report', 'arch_harbor_player', 'arch_harbor_signals', 'windows_tide_report',
                                   'arch_vm', 'arch_update', 'arch_wind_kit', 'arch_wind_vm',
                                   'arch_wind_report', 'windows_wind_pixels', 'arch_video_desktop_guest',
                                   'arch_render_kit', 'arch_render_test', 'arch_graphics_audit',
                                   'arch_graphics_test', 'arch_input', 'arch_snapshot')))))
PLATFORM = dict(machine='q35', gpu='virtio-vga', physical=False, network='none', memory_mb=2048, vcpus=2,
                display=[1280, 800], accelerator='kvm', audio=['hda-output', 'hda-output'], host_audio=False)
BOOTS = ('stock', 'neko', 'control', 'reader', 'repeat')
VARIANTS = {name: ('neko' if name == 'repeat' else name) for name in BOOTS}
PAIR = ('x64-Harbor', 'x86-Beacon')
OTHER = ('x86-Harbor', 'x64-Beacon')
PROBES = {'stock': dict(wine=PAIR, demux=PAIR, codecs=PAIR+OTHER),
          'control': dict(codecs=PAIR+OTHER),
          'reader': dict(codecs=PAIR),
          'neko': dict(demux=PAIR, codecs=PAIR),
          'repeat': dict(demux=OTHER, codecs=OTHER)}
PLAYS = {
    'stock': (), 'control': (),
    'neko': (*(key+'/'+mode for key in PAIR for mode in ('run', 'again')), 'x86-Beacon/switch'),
    'reader': ('x64-Harbor/run', 'x86-Beacon/switch'),
    'repeat': (*(key+'/'+mode for key in OTHER for mode in ('run', 'again')),
               'x86-Harbor/silent', 'x64-Harbor/private'),
}
PREVIEWS = ('run-ready', 'run-moved', 'again-ready', 'again-full', 'again-moved')


def references():
    raw = ref.read(vm.ROOT / WINDOWS, 1024**2)
    require(ref.sha(raw) == REFERENCE, 'Wrong Windows Media Foundation reference')
    data = ref.decode(raw)
    ref.validate(data)
    clock.windows(ref.read(vm.ROOT / clock.REFERENCE))
    raw = ref.read(vm.ROOT / BUILD)
    require(ref.sha(raw) == BUILD_SHA, 'Wrong Wine build record')
    build.validate(ref.decode(raw))
    return ref.manifest(data['kit'].encode('ascii'))['binaries']


def hashes():
    return {f: vm.sha256_file(vm.ROOT / f) for f in SOURCES}
