"""Exercise the same local movie before, during and after a managed GPU update."""
from contextlib import nullcontext
import uuid

import arch_graphics_test as ui
from arch_report import require, same
import arch_video_desktop_report as desktop
import arch_vm as vm
import arch_wsl_report as wsl

TAGS = ('first-base', 'first-update', 'manual', 'repeat')
SOURCES = (*desktop.SOURCES, 'tools/arch_driver_video.py', 'tools/arch_report.py', 'tools/arch_wsl_report.py')


class Playback:
    """One boot of the disposable driver VM, without microphone, network or host audio."""
    def __init__(self):
        self.token = uuid.uuid4().hex

    def devices(self, work):
        return vm.audio_device('none') + ['-smbios', 'type=1,product=NekoVideoQA,version=' + self.token]

    def connect(self, work):
        return nullcontext()

    def collect(self, guest):
        pass

    def capture(self, manager, guest, tag):
        import arch_video_desktop

        data = manager.report
        require(tag in TAGS and tag not in data['video'] and data['boots'][-1]['tag'] == tag,
                'Unexpected video boot')
        inputs = data['sources']
        probe = data['adapters']['probe']
        manifest = '\n'.join([f'{inputs[ui.OVERLAY + path]}  {path}' for path in ui.GUEST]
                             + [f'{probe}  {ui.PROGRAM}probe'])
        record = arch_video_desktop.observe_session(
            guest, data['boots'][-1]['firmware'], manager.previews, self.token, manifest,
            create=tag == 'first-base', extended=tag != 'repeat', prefix='arch-update-video-' + tag)
        require(record['system']['boot'] == data['boots'][-1]['boot'], 'Wrong video session')
        return record


def validate(data):
    """Tie the observations to four identified boots on the same managed HOME."""
    sessions = data['video']
    require(isinstance(sessions, dict) and set(sessions) == set(TAGS)
            and data['sources'][desktop.FILES['firefox.html']] != desktop.LEGACY_PAGE,
            'Missing video session or unsupported page')
    probes = wsl.reviewed_helpers(data['sources'])
    require(data['adapters']['probe'] == probes['64']
            and all(profile['probe32'] == probes['32'] for profile in data['kit']['profiles'].values()),
            'Wrong installed graphics probes')
    boots = {r['tag']: r for r in data['boots']}
    first = sessions[TAGS[0]]
    checks = {}
    seen = set()
    for tag in TAGS:
        item, entry = sessions[tag], boots[tag]
        extended = tag != 'repeat'
        cpus = data['platform']['playback_cpus']
        stamp = data['selections'][tag]['snapshot']
        # The signed update also changes Firefox and WirePlumber. Only take
        # their versions from the pinned transaction validated by releases().
        packages = data['kit']['profiles'][stamp]['packages']
        versions = {key: packages.get(key, version) for key, version in desktop.SYSTEM.items()}
        desktop.boot(item, entry['firmware'], cpus, extended=extended, versions=versions)
        expected = dict(first['system'], boot=entry['boot'], versions=versions)
        require(entry['shutdown'] is True and same(item['system'], expected),
                'Changed video, boot, audio output, player or file association')
        require((item['before'] != first['before']) == (tag == 'first-update'),
                'Wrong system configuration after switching generation')
        if extended:
            checks[tag] = desktop.playback(item, cpus, 'paused')
            require(item['graphics']['high10']['sha256'] == first['graphics']['high10']['sha256'],
                    'High 10 source changed')
            # An identical stream of wall-clock observations cannot establish another run.
            for observation in (item['graphics'], item['firefox']):
                trace = observation['monitor']
                key = tuple(tuple(row) for row in trace['pulses'])
                require(key not in seen, 'Repeated playback observation')
                seen.add(key)
    return dict(thunar=len(sessions), sessions=checks, host_audio=False, hardware_decode=False)
