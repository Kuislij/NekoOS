"""Replay observations from real virtual keyboards and tablets without booting a guest."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_input as probe
import arch_input_guest as guest

REPORTS = ROOT / 'docs/validation'


class InputEvidence(unittest.TestCase):
    def test_virtual_editor_report_cannot_carry_clipboard_data_or_an_offload_claim(self):
        prefix = ('В этом окружении нельзя подтвердить физическую видеокарту. '
                  'Параметров NVIDIA PRIME в процессе нет. ')
        update = prefix + 'Окно обновлялось. Подтверждений показа кадра от X11 нет.'
        shown = prefix + 'X11 подтвердил показы кадров за 2 с — 9.'
        self.assertEqual(guest.observer_summary(update), dict(physical=False, request='unset', signal='updates'))
        self.assertEqual(guest.observer_summary(shown), dict(physical=False, request='unset', signal='present', count=9))
        for value in (None, '', update + ' private', 'AppID процесса совпал. ' + update, prefix,
                      shown.replace('9.', '0.'), shown.replace('9.', '100001.'), shown.replace('нет.', 'есть.')):
            with self.assertRaises(RuntimeError):
                guest.observer_summary(value)

    def test_editor_focus_and_private_fields_are_checked_twice(self):
        row = dict(status='sampled', scope='window', request='unset', local=False, updates=5,
                   presentations=0, activity=dict(source='none'))

        def observe(data, last='42'):
            with mock.patch.object(guest, 'windows', return_value={'mousepad': '42'}), \
                    mock.patch.object(guest, 'x', side_effect=['1001', '42', '1001', last]), \
                    mock.patch.object(guest.Path, 'resolve', return_value=Path('/usr/bin/mousepad')), \
                    mock.patch.object(guest, 'command', return_value=json.dumps(data)):
                return guest.observe('gpu-editor')

        self.assertEqual(observe(row)['updates'], 5)
        for change in (dict(local=True), dict(pid=5), dict(updates=True), dict(scope='steam')):
            with self.assertRaises(RuntimeError):
                observe(dict(row, **change))
        with self.assertRaises(RuntimeError):
            observe(row, '43')

    def test_monitor_reads_the_marker_and_rejects_occluded_or_out_of_range_cells(self):
        def read(frame, caps=True, dark=46):
            def color(x, y):
                if x in (8.5, 76.5):
                    return (44, 230 if caps else 20, 180)
                bit = int((x - 14.5) / 8)
                return (251 if frame & (1 << bit) else dark, 90, 100)
            return guest.movie_frame(color)

        for i in range(240):
            self.assertEqual(read(i), i)
        for args in [(25, False), (240,), (255,), (18, True, 130)]:
            with self.subTest(case=args), self.assertRaises(RuntimeError):
                read(*args)

    @classmethod
    def setUpClass(cls):
        cls.installed = json.loads((REPORTS / 'desktop-input-2026-12-29.json').read_bytes())
        cls.live = json.loads((REPORTS / 'virtualbox-input-2026-12-29.json').read_bytes())

    def test_same_utf8_document_from_both_hypervisors(self):
        for report in (self.installed, self.live):
            self.assertEqual(report['result'], 'passed')
            self.assertIs(report['physical'], False)
            self.assertEqual(report['host_scaling'], 'not-tested')
            self.assertEqual(report['fullscreen'], 'not-tested')
        self.assertIs(self.live['unregistered'], True)
        self.assertEqual(self.live['network'], 'offline-then-nat-https-200')
        self.assertEqual(self.installed['network'], 'offline')
        self.assertEqual(self.installed['boots'], ['bios', 'uefi'])
        self.assertEqual(set(self.installed['profiles']), {'plain', 'managed'})
        probe.verify_points(self.live['points'], live=True)
        for points in self.installed['profiles'].values():
            probe.verify_points(points)
            self.assertEqual(points['reopened']['sha256'], self.live['points']['saved']['sha256'])
        self.assertNotIn('reopened', self.live['points'])

    def test_virtualbox_software_display_cannot_claim_physical_gpu_or_allow_changes(self):
        state = dict(complete=True, live=True, firmware='bios', secure_boot='na', default_route=False,
                     mode='diagnostic', physical_nvidia_tested=False, can_install=False, options=[],
                     reasons=['live', 'virtual', 'offline'],
                     cards=[dict(pci='15ad:0405', family='vmware', branch='virtual',
                                 driver='vmwgfx', module='vmwgfx')],
                     gl=dict(mode='software', matched=False, pci=None, renderer='llvmpipe'))
        self.assertEqual(guest.virtual_graphics(state)['driver'], 'vmwgfx')
        for change in (dict(can_install=0), dict(physical_nvidia_tested=True), dict(default_route=True),
                       dict(live=False), dict(options=['nvidia']), dict(cards=[dict(state['cards'][0], driver='-')]),
                       dict(gl=dict(state['gl'], mode='accelerated')), dict(gl=dict(state['gl'], pci='10de:25a2'))):
            with self.assertRaises(RuntimeError):
                guest.virtual_graphics(dict(state, **change))

    def test_frame_observer_refuses_a_substitute_device_keyboard_or_missing_samples(self):
        from test_arch_render import example

        card = dict(pci='15ad:0405', driver='vmwgfx', branch='virtual')
        good = dict(example(), input='pointer')
        rows = [good, dict(status='unavailable', bits=64, api='vulkan', reason='window')]
        rows.extend(dict(status='unavailable', bits=32, api=api, reason='loader32')
                    for api in ('opengl', 'vulkan'))
        data = dict(schema=1, physical_verified=False, interactive=True, cases=rows, system=dict(cards=[card]))
        self.assertIs(guest.software_frames(data), data)
        for change in (dict(input='keyboard'), dict(input='synthetic'), dict(mode='observed'),
                       dict(driver='nvidia'), dict(before=[576, 324]), dict(points=18),
                       dict(p95_ns=1), dict(first_us=True), dict(wall_ns=1), dict(cpu_percent=10.0),
                       dict(frame_ns=[True] * 120), dict(frame_ns=good['frame_ns'][:-1])):
            wrong = deepcopy(data)
            wrong['cases'][0].update(change)
            with self.subTest(field=next(iter(change))), self.assertRaises(RuntimeError):
                guest.software_frames(wrong)
        for change in (dict(schema=True), dict(interactive=False), dict(physical_verified=True),
                       dict(system=dict(cards=[dict(card, pci='10de:25a2')])),
                       dict(cases=[good, *rows[1:3], rows[2]]), dict(cases=[good, good, *rows[2:]])):
            with self.assertRaises(RuntimeError):
                guest.software_frames(dict(data, **change))

    def test_virtualbox_live_gpu_requires_both_abis_and_a_real_prime_refusal(self):
        from test_arch_render import example
        import arch_live_gpu as gpu
        card = dict(pci='15ad:0405', driver='vmwgfx', branch='virtual')
        system = dict(cards=[card], packages=gpu.versions(), environment='oracle', complete=True,
                      helpers={'32': '1' * 64, '64': '2' * 64}, nvidia_module='-')
        rows = [dict(example(), api=api, bits=bits, input='pointer' if api == 'opengl' else 'keyboard')
                for bits, api in guest.FRAME_CASES]
        auto = dict(schema=1, physical_verified=False, interactive=True, cases=rows, system=system)
        refused = [dict(status='unavailable', reason='prime-guest', bits=bits, api=api)
                   for bits, api in guest.FRAME_CASES]
        data = {'auto': auto, 'nvidia-prime': dict(auto, requested='nvidia-prime', cases=refused)}
        self.assertIs(guest.software_pair(data), data)
        for key, index, change in [('auto', 2, dict(bits=64)), ('auto', 3, dict(mode='observed')),
                                   ('auto', 0, dict(nvml_sm_percent=70)), ('auto', 1, dict(input='pointer')),
                                   ('nvidia-prime', 3, dict(reason='prime-card'))]:
            wrong = deepcopy(data)
            wrong[key]['cases'][index].update(change)
            with self.subTest(key=key, index=index), self.assertRaises(RuntimeError):
                guest.software_pair(wrong)

        repeat = deepcopy(auto)
        for row in repeat['cases']:
            row['frame_ns'][:2] = [4900000, 5100000]
            row['max_ns'] = 5100000
        data['return'] = repeat
        self.assertIs(guest.software_pair(data), data)
        for change in (lambda d: d.update(system=dict(system, environment='none')),
                       lambda d: d.update(requested='nvidia-prime'),
                       lambda d: d['cases'].__setitem__(0, auto['cases'][0]),
                       lambda d: d['cases'][2].update(input='keyboard'),
                       lambda d: d['cases'][3].update(mode='observed')):
            wrong = deepcopy(data)
            change(wrong['return'])
            with self.assertRaises(RuntimeError):
                guest.software_pair(wrong)

    def test_visible_action_can_be_inside_the_shadowed_window(self):
        def sample(x, y):
            return (37, 125, 219) if 7 <= x < 116 and 29 <= y < 63 else (233, 233, 233)
        self.assertEqual(guest.primary_button(sample, 800, 33), [713, 78])
        for empty in ((37, 125, 219), (215, 215, 215)):
            with self.assertRaises(RuntimeError):
                guest.primary_button(lambda x, y: empty, 800, 33)

    def test_virtualbox_live_gpu_return_keeps_both_runs_and_exports_all_three(self):
        import arch_gpu_report as review
        import arch_live_gpu as gpu
        iso = REPORTS / 'live-gpu-return-2027-01-02.json'
        ref = review.reference(iso)
        data = json.loads((REPORTS / 'virtualbox-gpu-return-2027-01-02.json').read_bytes())
        self.assertEqual((data['result'], data['unregistered'], data['physical']), ('passed', True, False))
        self.assertEqual((data['commit'], data['iso']), (ref['stamp']['commit'], json.loads(iso.read_bytes())['iso_sha256']))
        probe.verify_points(data['points'], live=True)
        comparison, repeat = data['comparison'], data['afterPrime']
        runs = guest.software_pair(comparison['runs'])
        self.assertEqual(comparison['export']['build'], ref['stamp'])
        self.assertEqual(comparison['export']['sha256'], gpu.export_digest(ref['stamp'], runs))
        result = review.compare(dict(schema=2, kind='neko-gpu', physical_verified=False, build=ref['stamp'],
                                     runs=runs), ref)
        self.assertEqual(result['environment'], 'oracle')
        for field in ('auto_observed', 'prime_observed', 'return_observed', 'matched_auto'):
            self.assertEqual(result[field], 0)
        self.assertEqual(repeat['table']['page'], 'comparison')
        for bits, api in guest.FRAME_CASES:
            scene = repeat['scenes'][api + str(bits)]['scene']
            self.assertEqual((scene['bits'], scene['api'], scene['colors']), (bits, api, 5))
            self.assertEqual(scene['screen'], [800, 600])
        self.assertEqual(data['saveTarget']['target'], comparison['dialog']['button'])
        screen = REPORTS / 'virtualbox-gpu-return-2027-01-02.png'
        self.assertEqual(sha256(screen.read_bytes()).hexdigest(), repeat['screenshot'])

    def test_virtualbox_live_gpu_uses_the_same_iso_and_saves_from_the_small_display(self):
        import arch_gpu_report as review
        import arch_live_gpu as gpu
        iso = json.loads(review.REFERENCE.read_bytes())
        ref = review.reference(review.REFERENCE)
        data = json.loads((REPORTS / 'virtualbox-live-gpu-2026-12-30.json').read_bytes())
        self.assertEqual((data['result'], data['phase']), ('passed', 'done'))
        self.assertIs(data['physical'], False)
        self.assertIs(data['unregistered'], True)
        self.assertEqual(data['commit'], ref['stamp']['commit'])
        self.assertEqual(data['iso'], iso['iso_sha256'])
        probe.verify_points(data['points'], live=True)
        for key in ('graphics', 'build'):
            self.assertEqual(data[key]['note'], data['points']['saved']['sha256'])
        self.assertTrue(data['build']['window']['copied'])
        self.assertEqual(data['build']['window']['stamp'], ref['stamp']['sha256'])
        trial = data['comparison']
        runs = guest.software_pair(trial['runs'])
        self.assertEqual(runs['auto']['system']['environment'], 'oracle')
        pointer = data['saveTarget']
        self.assertEqual(pointer['target'], trial['dialog']['button'])
        self.assertTrue(all(abs(p-t) <= 3 for p, t in zip(pointer['pointer'], pointer['target'], strict=True)))
        self.assertEqual(trial['export']['build'], ref['stamp'])
        self.assertEqual(trial['export']['sha256'], gpu.export_digest(ref['stamp'], runs))
        result = review.compare(dict(schema=1, kind='neko-gpu', physical_verified=False, build=ref['stamp'],
                                     runs=runs), ref)
        self.assertEqual(result['prime_observed'], 0)
        views = []
        for bits, api in guest.FRAME_CASES:
            entry = trial['scenes'][api + str(bits)]
            scene = entry['scene']
            self.assertEqual((scene['bits'], scene['api'], scene['colors']), (bits, api, 5))
            self.assertEqual(scene['window'][2:], [448, 252])
            views.append(scene)
        for key, page in (('table', 'results'), ('comparison', 'comparison'), ('dialog', 'save')):
            self.assertEqual(trial[key]['page'], page)
            views.append(trial[key])
        for item in views:
            self.assertEqual(item['screen'], [800, 600])
            x, y, w, h = item['window']
            self.assertTrue(0 <= x < x+w <= 800 and 0 <= y < y+h <= 600)
        for name, field in (('compare', 'screenshot'), ('save', 'save')):
            screen = REPORTS / f'virtualbox-live-gpu-{name}-2026-12-30.png'
            self.assertEqual(sha256(screen.read_bytes()).hexdigest(), trial[field])

    def test_virtualbox_clicked_live_frame_and_copied_all_four_results(self):
        data = json.loads((REPORTS / 'virtualbox-frames-2026-12-30.json').read_bytes())
        direct = json.loads((REPORTS / 'live-frames-2026-12-30.json').read_bytes())
        control = json.loads((REPORTS / 'render-2026-12-30.json').read_bytes())
        self.assertEqual((data['result'], data['phase']), ('passed', 'done'))
        self.assertIs(data['physical'], False)
        self.assertIs(data['unregistered'], True)
        self.assertEqual(data['network'], 'offline-then-nat-https-200')
        self.assertEqual(data['commit'], '618245e767998135fe911146691e466a21eb228e')
        self.assertEqual(data['iso'], direct['iso_sha256'])
        self.assertEqual(data['iso'], 'dae72e04975e743fe8aa1ff0b9be9da1379c770eed4aaa277b8db2777a279d6a')
        probe.verify_points(data['points'], live=True)
        for key in ('graphics', 'build'):
            self.assertEqual(data[key]['note'], data['points']['saved']['sha256'])
        stamp = data['build']['window']
        self.assertIs(stamp['copied'], True)
        self.assertEqual(len(direct['build_info']['modes']), 4)
        for mode in direct['build_info']['modes'].values():
            self.assertEqual((mode['commit'], mode['sha256']), (data['commit'], stamp['stamp']))
        frames = data['frames']
        self.assertEqual(frames['scene']['colors'], 5)
        self.assertEqual(frames['scene']['window'][2:], [448, 252])
        self.assertEqual(frames['table']['page'], 'results')
        for view in (frames['scene'], frames['table'], stamp):
            self.assertEqual(view['screen'], [800, 600])
            x, y, w, h = view['window']
            self.assertTrue(0 <= x < x+w <= 800 and 0 <= y < y+h <= 600)
        system = guest.software_frames(frames['result'])['system']
        self.assertEqual(system['environment'], 'oracle')
        self.assertEqual(system['helpers'], {'64': control['probe']})
        self.assertEqual(system['packages'], control['boots'][0]['measurement']['system']['packages'])
        for name, digest in (('-scene', frames['screenshot']), ('', frames['results']),
                             ('-build', data['build']['screenshot']), ('-graphics', data['graphics']['screenshot'])):
            png = (REPORTS / f'virtualbox-frames{name}-2026-12-30.png').read_bytes()
            self.assertEqual(sha256(png).hexdigest(), digest)
            self.assertEqual([int.from_bytes(png[i:i + 4], 'big') for i in (16, 20)], [800, 600])

    def test_virtualbox_plays_the_clip_and_switches_to_fullscreen_from_the_keyboard(self):
        data = json.loads((REPORTS / 'virtualbox-video-2026-12-30.json').read_bytes())
        direct = json.loads((REPORTS / 'live-video-2026-12-30.json').read_bytes())
        cpu = json.loads((REPORTS / 'video-cpu-2026-12-30.json').read_bytes())
        self.assertEqual((data['result'], data['phase']), ('passed', 'done'))
        self.assertIs(data['physical'], False)
        self.assertIs(data['unregistered'], True)
        self.assertEqual(data['network'], 'offline-then-nat-https-200')
        self.assertEqual(data['commit'], '898bfc34acf99fa04f11175f7b15d6fbb3dab986')
        self.assertEqual(data['iso'], direct['iso_sha256'])
        self.assertEqual(data['iso'], '22f2a90c7b4d0af0d9c36f4e5943388595183f6c13db6a2d7127b3d7d517b919')
        probe.verify_points(data['points'], live=True)
        for key in ('graphics', 'build'):
            self.assertEqual(data[key]['note'], data['points']['saved']['sha256'])
        stamp = data['build']['window']
        self.assertIs(stamp['copied'], True)
        self.assertEqual(len(direct['build_info']['modes']), 4)
        for mode in direct['build_info']['modes'].values():
            self.assertEqual((mode['commit'], mode['sha256']), (data['commit'], stamp['stamp']))
        guest.software_frames(data['frames']['result'])
        check = data['video']
        playback = guest.software_video(check['playback'])
        self.assertEqual(playback['sha256'], cpu['measurements']['software']['h264']['sha256'])
        self.assertEqual(check['host_audio'], 'default')
        self.assertEqual(check['guest_audio']['driver'], 'snd_intel8x0')
        self.assertIs(check['guest_audio']['muted'], True)
        self.assertEqual(data['profile'][-2:], ['--audio-controller', 'ac97'])
        numbers = [check[key]['frame'] for key in ('start', 'window', 'paused', 'full', 'resumed')]
        a, b, hold, full, c = numbers
        self.assertTrue(0 <= a < b <= hold == full < c < 240)
        self.assertEqual(check['resumed']['sinks'], ['RUNNING'])
        start, end = [next(iter(check[key]['pointers'].values()))['hw_ptr'] for key in ('window', 'resumed')]
        self.assertTrue(0 < start < end)
        self.assertEqual(check['page']['page'], 'video')
        self.assertEqual(check['summary']['page'], 'video-results')
        self.assertEqual(data['video_probe'], {'first': check['start'], 'quiet': check['guest_audio']})
        for view in (check['start'], check['window'], check['paused'], check['full'], check['resumed']):
            self.assertEqual(view['colors'], 5)
            self.assertEqual(view['screen'], [800, 600])
            x, y, w, h = view['window']
            self.assertTrue(0 <= x < x+w <= 800 and 0 <= y < y+h <= 600)
        self.assertEqual(check['full']['window'], [0, 0, 800, 600])
        self.assertNotEqual(check['window']['window'], check['full']['window'])
        self.assertEqual(set(check['shots']), {'video', 'video-paused', 'video-fullscreen', 'video-result'})
        for name, digest in check['shots'].items():
            png = (REPORTS / f'virtualbox-{name}-2026-12-30.png').read_bytes()
            self.assertEqual(sha256(png).hexdigest(), digest)
            self.assertEqual([int.from_bytes(png[i:i + 4], 'big') for i in (16, 20)], [800, 600])

    def test_virtualbox_hda_stall_is_retained_and_only_the_controller_changes(self):
        failed = json.loads((REPORTS / 'virtualbox-video-hda-2026-12-30.json').read_bytes())
        worked = json.loads((REPORTS / 'virtualbox-video-2026-12-30.json').read_bytes())
        for key in ('commit', 'iso', 'driver', 'observer', 'windows', 'guest_additions', 'virtualbox', 'input'):
            self.assertEqual(failed[key], worked[key])
        self.assertEqual(failed['profile'][-2:], ['--audio-controller', 'hda'])
        self.assertEqual(failed['profile'][:-1] + ['ac97'], worked['profile'])
        self.assertEqual((failed['result'], failed['phase']), ('incomplete', 'video'))
        self.assertIs(failed['unregistered'], True)
        evidence = failed['video_probe']
        self.assertEqual(evidence['quiet']['driver'], 'snd_hda_intel')
        self.assertIs(evidence['quiet']['muted'], True)
        self.assertGreaterEqual(evidence['elapsed_ms'], 12000)
        self.assertEqual(evidence['first'], evidence['last'])
        self.assertEqual(evidence['first']['sinks'], ['RUNNING'])
        playback, = evidence['first']['pointers'].values()
        self.assertEqual(playback['hw_ptr'], 0)
        self.assertGreater(playback['appl_ptr'], 0)

    def test_virtualbox_live_graphics_with_saved_document_and_two_screen_sizes(self):
        data = json.loads((REPORTS / 'virtualbox-graphics-2026-12-30.json').read_bytes())
        self.assertEqual((data['result'], data['phase']), ('passed', 'done'))
        self.assertEqual(data['commit'], 'b3cfd0268e1b09ef80f1c6b79b47aef79f71811e')
        self.assertEqual(data['iso'], '749a11abea24bcf5b39ab034b6c1725be052940915d957a0444fd5d83fd500f5')
        self.assertIs(data['unregistered'], True)
        self.assertIs(data['physical'], False)
        self.assertEqual(data['network'], 'offline-then-nat-https-200')
        for field in ('fullscreen', 'host_scaling'):
            self.assertEqual(data[field], 'not-tested')
        probe.verify_points(data['points'], live=True)
        graphics = data['graphics']
        self.assertEqual(graphics['note'], data['points']['saved']['sha256'])
        self.assertEqual(graphics['note'], self.live['points']['saved']['sha256'])
        adapter = graphics['adapter']
        self.assertEqual((adapter['pci'], adapter['driver'], adapter['gl']),
                         ('15ad:0405', 'vmwgfx', 'software'))
        self.assertIn('llvmpipe', adapter['renderer'])
        self.assertCountEqual(adapter['reasons'], ('live', 'virtual', 'offline'))
        self.assertIs(adapter['physical_nvidia_tested'], False)
        self.assertIs(adapter['can_install'], False)
        for key, suffix, size in (('overview', '', [1280, 800]), ('small', '-small', [800, 600]),
                                  ('drivers', '-drivers', [800, 600])):
            page = graphics[key]
            self.assertEqual(page['page'], 'drivers' if key == 'drivers' else 'overview')
            self.assertEqual(page['screen'], size)
            x, y, w, h = page['window']
            self.assertTrue(0 <= x < x + w <= size[0] and 0 <= y < y + h <= size[1])
            png = (REPORTS / f'virtualbox-graphics{suffix}-2026-12-30.png').read_bytes()
            self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
            self.assertEqual([int.from_bytes(png[i:i + 4], 'big') for i in (16, 20)], size)
            if key == 'small':
                self.assertEqual(sha256(png).hexdigest(), graphics['screenshot'])

    def test_active_graphics_page_must_fit_the_small_screen(self):
        for rect, fits in (([23, 58, 690, 512], True), ([23, 58, 690, 545], False), ([-5, 58, 690, 512], False)):
            with mock.patch.object(guest, 'x', side_effect=['42', 'Графика NekoOS — Драйверы']), \
                    mock.patch.object(guest, 'display', return_value=[800, 600]), \
                    mock.patch.object(guest, 'rectangle', return_value=rect):
                if fits:
                    self.assertEqual(guest.graphics_window()['page'], 'drivers')
                else:
                    with self.assertRaises(RuntimeError):
                        guest.graphics_window()

    def test_virtual_movie_requires_both_the_player_and_a_complete_observation(self):
        data = dict(schema=2, profile='h264', requested='auto', status='played', physical_verified=False,
                    hardware_encoding_tested=False, encoder='libx264', size=[1280, 720], seconds=8, frames=240,
                    player=dict(decoders=['no'], audio='aac', codec='h264', vo='x11', ao='pipewire',
                                fullscreen=True, paused=True, end='eof', movie_ms=7933, sound_ms=7620,
                                frame_drops=0, decoder_drops=0, sync_samples=200))
        self.assertIs(guest.software_video(data), data)
        for field, value in (('vo', 'null'), ('ao', 'null'), ('fullscreen', False),
                             ('paused', False), ('decoders', ['nvdec']), ('end', 'quit'),
                             ('frame_drops', None), ('sound_ms', 2000), ('sync_samples', 0)):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                guest.software_video(dict(data, player=dict(data['player'], **{field: value})))
        for change in (dict(physical_verified=True), dict(encoder='h264_nvenc'), dict(requested='no')):
            with self.assertRaises(RuntimeError):
                guest.software_video(dict(data, **change))

    def test_build_panel_needs_the_expected_title_and_a_clean_stamp_that_fits(self):
        data = dict(git_commit='a' * 40, source_dirty=False, live_persistence=False)
        stamp = json.dumps(data).encode()
        title = 'О сборке NekoOS · ' + 'a' * 10
        for caption, left, ok in ((title, 10, True), (title, 302, False), (title + 'b', 10, False)):
            with mock.patch.object(guest, 'x', side_effect=['42', caption]), \
                    mock.patch.object(guest, 'display', return_value=[800, 600]), \
                    mock.patch.object(guest, 'rectangle', return_value=[left, 22, 510, 398]):
                if ok:
                    self.assertEqual(guest.build_window(stamp)['stamp'], sha256(stamp).hexdigest())
                else:
                    with self.assertRaises(RuntimeError):
                        guest.build_window(stamp)
        for change in (dict(git_commit='z' * 40), dict(live_persistence=0), dict(source_dirty=True)):
            with self.assertRaises(RuntimeError):
                guest.build_window(json.dumps(dict(data, **change)).encode())

    def test_virtualbox_copied_the_same_stamp_as_the_four_direct_boots(self):
        data = json.loads((REPORTS / 'virtualbox-build-2026-12-30.json').read_bytes())
        direct = json.loads((REPORTS / 'live-build-info-2026-12-30.json').read_bytes())
        self.assertEqual((data['result'], data['phase']), ('passed', 'done'))
        self.assertIs(data['unregistered'], True)
        self.assertIs(data['physical'], False)
        self.assertEqual(data['network'], 'offline-then-nat-https-200')
        self.assertEqual(data['iso'], direct['iso_sha256'])
        probe.verify_points(data['points'], live=True)
        build = data['build']['window']
        self.assertIs(build['copied'], True)
        self.assertEqual(build['commit'], data['commit'])
        self.assertEqual(build['screen'], [800, 600])
        x, y, w, h = build['window']
        self.assertTrue(0 <= x < x + w <= 800 and 0 <= y < y + h <= 600)
        for mode in direct['build_info']['modes'].values():
            self.assertEqual((mode['commit'], mode['sha256']), (build['commit'], build['stamp']))
        for page, suffix in (('build', ''), ('graphics', '-graphics')):
            self.assertEqual(data[page]['note'], data['points']['saved']['sha256'])
            png = (REPORTS / f'virtualbox-build{suffix}-2026-12-30.png').read_bytes()
            self.assertEqual(sha256(png).hexdigest(), data[page]['screenshot'])
            self.assertEqual([int.from_bytes(png[i:i + 4], 'big') for i in (16, 20)], [800, 600])

    def test_virtualbox_live_input_with_the_audio_profile_and_optional_serial_log(self):
        baseline = None
        for suffix, serial in (('', False), ('-serial', True)):
            report = json.loads((REPORTS / f'virtualbox-audio{suffix}-2026-12-29.json').read_bytes())
            self.assertEqual(report['result'], 'passed')
            self.assertEqual(report['phase'], 'done')
            self.assertIs(report['serial_diagnostics'], serial)
            self.assertIs(report['physical'], False)
            self.assertIs(report['unregistered'], True)
            self.assertEqual(report['network'], 'offline-then-nat-https-200')
            self.assertLess(0, report['additions_ms'])
            self.assertLess(report['additions_ms'], report['ready_ms'])
            self.assertEqual(report['points']['saved']['sha256'], self.live['points']['saved']['sha256'])
            probe.verify_points(report['points'], live=True)
            for setting, value in (('audio-enabled', 'on'), ('audio-in', 'off'),
                                   ('audio-out', 'on'), ('audio-controller', 'hda')):
                profile = report['profile']
                self.assertEqual(profile[profile.index('--' + setting) + 1], value)
            build = tuple(report[k] for k in ('iso', 'commit', 'observer', 'driver', 'profile'))
            if baseline:
                self.assertEqual(build, baseline)
            baseline = build

    def test_drag_scroll_focus_and_resize_are_required(self):
        for key, name, wrong in (
                ('initial', 'layout', 'us'), ('moved', 'pointer', [100, 100]),
                ('dragged', 'windows', {'thunar': [0, 0, 600, 410]}),
                ('second', 'pointer', [42, 42]), ('second', 'marks', {'q': 7, 'w': 7}),
                ('first', 'sha256', '0' * 64), ('saved', 'sha256', '1' * 64), ('saved', 'mixed', 1),
                ('thunar', 'active', 'mousepad'), ('returned', 'active', 'thunar'),
                ('small', 'screen', [1280, 800]), ('expanded', 'screen', [800, 600])):
            points = deepcopy(self.live['points'])
            points[key][name] = wrong
            with self.subTest(key=key, field=name), self.assertRaises(RuntimeError):
                probe.verify_points(points, live=True)

    def test_the_frame_must_remain_reachable_after_the_monitor_shrinks(self):
        for app in ('mousepad', 'thunar'):
            for box in ([-8, 10, 680, 510], [0, -2, 680, 510], [320, 149, 680, 510], [0, 0, 0, 0]):
                points = deepcopy(self.installed['profiles']['managed'])
                points['small']['windows'][app] = box
                with self.subTest(app=app, box=box), self.assertRaises(RuntimeError):
                    probe.verify_points(points)

    def test_same_boot_or_changed_text_is_not_persistence(self):
        sample = self.installed['profiles']['plain']
        for field, value in (('boot', sample['initial']['boot']), ('boot', 'other'),
                             ('mixed', False), ('sha256', sample['second']['sha256'])):
            points = deepcopy(sample)
            points['reopened'][field] = value
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                probe.verify_points(points)

    def test_cannot_send_out_of_bounds_pointer_events(self):
        qmp = mock.Mock()
        for x, y in ((-1, 0), (0, -1), (800, 400), (300, 600)):
            with self.assertRaises(RuntimeError):
                probe.pointer(qmp, [800, 600], x, y)
        qmp.move.assert_not_called()
        probe.pointer(qmp, [800, 600], 799, 599)
        qmp.move.assert_called_once_with(32767, 32767)

    def test_wait_for_a_delayed_focus_change_without_resending_the_chord(self):
        guest = mock.Mock()
        with mock.patch.object(probe, 'read', side_effect=[dict(active='mousepad'), dict(active='thunar')]), \
                mock.patch.object(probe.time, 'sleep'), \
                mock.patch.object(probe.time, 'monotonic', side_effect=[100, 100.5, 102]):
            result = probe.switch_focus(guest, 'thunar')
        self.assertEqual(result['focus_samples'], ['mousepad', 'thunar'])
        self.assertEqual(result['host_observation_ms'], 2000)
        guest.qmp.key.assert_called_once_with('alt-tab')

    def test_stuck_focus_is_still_a_failure(self):
        guest = mock.Mock()
        with mock.patch.object(probe, 'read', return_value=dict(active='mousepad')), \
                mock.patch.object(probe.time, 'sleep'), \
                mock.patch.object(probe.time, 'monotonic', side_effect=[100, 100.5, 104]):
            with self.assertRaisesRegex(RuntimeError, 'expected thunar'):
                probe.switch_focus(guest, 'thunar')
        guest.qmp.key.assert_called_once_with('alt-tab')

    @unittest.skipUnless(shutil.which('pwsh'), 'Requires PowerShell')
    def test_live_launcher_and_test_share_the_same_virtual_devices(self):
        script = ROOT / 'tests/Test-NekoLive.ps1'
        result = subprocess.run(['pwsh', '-NoProfile', '-File', str(script)], check=True,
                                capture_output=True, timeout=30, text=True)
        self.assertIn('NEKO_LIVE_SETTINGS_PASSED', result.stdout)
