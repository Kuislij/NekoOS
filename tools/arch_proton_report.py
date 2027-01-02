"""Verify the bounded evidence for a disposable UMU-Proton trial, independent of Steam."""
import arch_graphics_test as ui
import arch_personal as personal
import arch_proton_kit as kit
import arch_proton_screen as view
from arch_report import require, same
import arch_runtime_report as runtime
import arch_steam_test as steam
import arch_virgl as vg
import arch_virgl_game as game
import arch_vm as vm

ORIGINAL = 'neko-umu-proton-1'
SCHEMA = 'neko-umu-proton-2'
GPU = 'nvidia'
ORDER = ('default', 'opengl', 'rollback')
SOURCES = tuple(sorted(set((*runtime.SOURCES, 'tools/arch_proton_kit.py', 'tools/arch_proton_guest.py',
                           'tools/arch_proton_screen.py', 'tools/arch_proton_report.py'))))
PROFILE = dict(runtime.PROFILE, runtime='steamrt4', proton=kit.PROTON, launcher='umu-1.4.4',
               game='OpenTTD 16.0 win64', gameid='umu-0')


def process(phase):
    wined3d = phase == 'opengl'
    folder = 'files/lib/wine/' + ('' if wined3d else 'dxvk/') + 'x86_64-windows/'
    hashes = {name: kit.RUNNER[folder + name] for name in ('d3d11.dll', 'dxgi.dll')}
    item = dict(dll=hashes, libraries=['libvulkan_lvp.so'], nodes=[], steamrt=4, isolated_mount=True, win64=True)
    if wined3d:
        item['libraries'][:0] = ['libGLX_mesa.so.0.0.0', 'libgallium-26.2.3-arch1.1.so']
        item['nodes'] = ['/dev/dri/card1']
        item['gl'] = dict(renderer='virgl (D3D12 (NVIDIA GeForce RTX 3050 Laptop GPU))',
                          version='4.2 (Core Profile) Mesa 26.2.3-arch1.1')
    return item


def check_sound(audio):
    count = audio['samples']
    require(type(count) is int and 48000 < count <= 48000 * 231 and
            same(audio, dict(rate=48000, channels=2, source='game-output', music=False, samples=count,
                             peak=audio['peak'], audible=audio['audible'])), 'Wrong game sound stream')
    for values, low, high in ((audio['peak'], 100, 32768), (audio['audible'], 50, count)):
        require(type(values) is list and len(values) == 2 and
                all(type(n) is int and low <= n <= high for n in values), 'Missing game audio on a channel')


def check_guest(guest, phase, schema=SCHEMA):
    require(set(guest) == {'phase', 'step', 'libraries', 'boot', 'before', 'game', 'files'}
            and guest['step'] == 'done' and guest['phase'] == phase and vm.valid_digest(guest['boot'])
            and same(guest['libraries'], steam.LIBS), 'Incomplete Proton session')
    play = guest['game']
    fields = {'window_ms', 'audio', 'process', 'code', 'switched'}
    if schema == SCHEMA:
        fields.add('observer')
        trial = play.get('observer')
        require(type(trial) is dict, 'No game window observation')
        sample = steam.virtual_window(trial.get('sample'), 'window', 'unset')
        require(same(trial, dict(sample=sample, xres_owner=True, steam_request='refused')),
                'Not confirmed by the game process')
    require(set(play) == fields
            and play['switched'] is True and same(play['code'], 0)
            and type(play['window_ms']) is int and 0 < play['window_ms'] <= 131000, 'Window or exit missing')
    require(same(play['process'], process(phase)), 'Unexpected graphics path on ' + phase)
    check_sound(play['audio'])
    slots = [view.SLOTS[k] for k in ORDER[:ORDER.index(phase) + 1]]
    require(set(guest['files']) == set(slots)
            and same(guest['before'], {slot: guest['files'][slot] for slot in slots[:-1]}),
            'Changed, lost or overwritten game slot')
    for item in guest['files'].values():
        game.verify_save(item)
    require(len({item['sha256'] for item in guest['files'].values()}) == len(slots), 'Reused game save')


def validate(data):
    require(set(data) == {'schema', 'profile', 'inputs', 'template', 'inventory', 'result', 'host', 'sources',
                          'boots', 'document_unchanged', 'template_unchanged'}
            and data['schema'] in (ORIGINAL, SCHEMA) and same(data['profile'], PROFILE) and same(data['inputs'], kit.expected())
            and vm.valid_digest(data['template']) and data['inventory'] == personal.GAMES_PACKAGES
            and data['result'] == 'passed' and data['document_unchanged'] is data['template_unchanged'] is True
            and type(data['boots']) is list and len(data['boots']) == len(ORDER), 'Unexpected Proton test')
    ui.digests(data['sources'], SOURCES)
    require(set(ui.WINDOW_INPUTS).issubset(data['sources']) == (data['schema'] == SCHEMA),
            'Wrong probe generation for this report')
    vg.verify_host(data['host'])
    previous = {}
    seen = set()
    date = None
    for row, phase in zip(data['boots'], ORDER, strict=True):
        require(set(row) == {'gpu', 'selectors', 'guest', 'frames', 'exit_code', 'poweroff'}
                and row['gpu'] == GPU and same(row['selectors'], vg.selection(GPU))
                and row['poweroff'] is True and same(row['exit_code'], 0), 'Wrong host adapter or shutdown')
        guest = row['guest']
        check_guest(guest, phase, data['schema'])
        view.verify(row['frames'], phase)
        require(guest['boot'] not in seen and same(previous, guest['before']), 'Missing reboot or previous save')
        if date is not None:
            require(row['frames']['restored']['parts']['date'] == date, 'Did not reopen the latest saved date')
        seen.add(guest['boot'])
        previous = guest['files']
        date = row['frames']['saved']['parts']['date']
    result = dict(result='passed', game=PROFILE['game'], proton=kit.PROTON, runtime=kit.VERSION,
                boots=len(seen), saves=len(previous), restored=len(seen)-1, rollback=True,
                frames=sum(len(row['frames']) for row in data['boots']), stereo=len(seen), alt_tab=len(seen),
                paths=['DXVK llvmpipe', 'WineD3D VirGL', 'DXVK llvmpipe'], steam_library=False, physical_linux=False)
    if data['schema'] == SCHEMA:
        result.update(window_samples=len(seen), mismatched_appids_refused=len(seen))
    return result
