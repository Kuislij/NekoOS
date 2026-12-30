"""Do not mistake synthetic adapter names, partial frames or a silent monitor for a working game."""
from array import array
import copy
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'docs/validation'
sys.path.insert(0, str(ROOT / 'tools'))
import arch_wind_guest as guest
import arch_wind_kit as kit
import arch_wind_report as report
import arch_wind_vm as vm
import windows_wind_report as ref


class Capabilities(unittest.TestCase):
    def test_driver_absence_stops_before_writing_prefix_or_spawning_wine(self):
        for device, why in ((None, 'no-vulkan'), ({'apiVersion': '1.3.315', 'deviceType': 'GPU'}, 'old-vulkan')):
            with self.subTest(reason=why), patch.object(guest, 'vulkan', return_value=device), \
                    patch.object(guest, 'make_case', side_effect=AssertionError), \
                    patch.object(guest, 'background', side_effect=AssertionError), \
                    patch.object(Path, 'open'), patch.object(guest.sp, 'Popen') as notify:
                self.assertEqual(guest.play('translated-x86-9', 1), dict(launched=False, status=why))
                self.assertEqual(notify.call_args.args[0][-4:], ['notice', 'translated-x86-9', '1', why])
                self.assertEqual(guest.status('wine', '9'), 'opengl')
                self.assertEqual(guest.status('wine', '11'), 'opengl')
                self.assertEqual(guest.status('wine', '12'), 'no-vulkan' if not device else 'vulkan')
        self.assertRaises(ValueError, guest.route, 'translated-x64-9/../../prefix')

    def test_no_override_leaks_into_the_control(self):
        with patch.dict(guest.os.environ, {'WINEPREFIX': 'user', 'DXVK_CONFIG': 'ignored', 'VK_DRIVER_FILES': '/tmp'}):
            for api in ('9', '11', '12'):
                a = guest.environment('wine', api, Path('log'))
                b = guest.environment('translated', api, Path('log'))
                self.assertNotEqual(a['WINEPREFIX'], b['WINEPREFIX'])
                self.assertEqual(a['WINEPREFIX'], '/home/neko/wind-qa/wine')
                self.assertNotIn('DXVK_CONFIG', a)
                self.assertNotIn('VK_DRIVER_FILES', b)
                self.assertNotIn('d3d', a['WINEDLLOVERRIDES'])
                self.assertEqual('DXVK_CONFIG' in b, api == '9')
                self.assertIn('d3d' + api, b['WINEDLLOVERRIDES'])

    def test_only_the_emulated_keyboard_types_and_switches(self):
        with patch.object(vm.controls, 'pointer'), patch.object(vm.controls, 'click'), \
                patch.object(vm.time, 'sleep') as sleep:
            events = []
            sleep.side_effect = events.append
            class Guest:
                qmp = type('Keys', (), {'key': staticmethod(events.append)})()
            vm.click_and_type(Guest(), [74, 118, 640, 360])
            self.assertEqual([x for x in events if type(x) is str], ['right', 'a', 'alt-shift', 'a', 'alt-shift'])
            self.assertGreaterEqual(sum(events[-4:-2]), 2.0)

    def test_lost_device_record(self):
        root = EVIDENCE / 'wind-dxvk-device-lost-2026-12-30'
        data = ref.decode(root.with_suffix('.json').read_bytes())
        self.assertEqual(data['output'], ref.sha(root.with_suffix('.png').read_bytes()))
        self.assertEqual(data['files']['d3d9.dll'], kit.LIBRARIES['x86/d3d9.dll'])
        manifest = ref.manifest(report.windows()['kit'].encode('ascii'))
        self.assertEqual(data['files']['Wind9.exe'], manifest['binaries']['x86']['Wind9.exe'])
        self.assertIn('VK_ERROR_DEVICE_LOST', ' '.join(data['events']))
        self.assertIn('2 compiler threads', ' '.join(data['events']))
        self.assertIs(data['physical'], False)
        self.assertIs(data['alternate_applied'], False)


class Stereo(unittest.TestCase):
    def test_actual_sample_values(self):
        wave = array('h', [0]) * (48000*2)
        for channel in (0, 1):
            for i in range(5760):
                wave[2*(9600+19200*channel+i)+channel] = round(6000*math.sin(2*math.pi*(channel+1)*440*i/48000))
        details = guest.signals(wave)
        self.assertLess(report.sound(details), 1)
        for key, value in (('cycles', 0), ('cycles', 52), ('opposite', 500), ('peak', 0),
                           ('end', 39600), ('end', 32000)):
            bad = copy.deepcopy(details)
            bad['channels'][1][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                report.sound(bad)
        self.assertRaises(ValueError, report.sound, dict(details, monitor='microphone'))
        self.assertRaises(ValueError, report.sound, dict(details, channels=details['channels'][::-1]))
        self.assertRaises(ValueError, guest.signals, array('h', [0]) * 96000)


    def test_bad_output_in_first_pair_still_fails(self):
        raw = ref.decode((EVIDENCE / 'wind-stereo-first-2026-12-30.json').read_bytes())
        self.assertIs(raw['accepted'], False)
        self.assertEqual(raw['commit'], 'eecb0ab059c398dbf1c93efb7347930d00a56cfa')
        self.assertEqual([(t['order'], t['key']) for t in raw['runs']],
                         [(order, key) for order in report.ORDERS for key in report.cases(order)])
        failures = []
        for record in raw['runs']:
            try:
                error = report.sound(record['sound'])
            except ValueError as exc:
                self.assertEqual(str(exc), record['status'])
                self.assertIsNone(record['lag_ms'])
                failures.append(record['key'])
            else:
                self.assertEqual(record['status'], 'ok')
                self.assertEqual(record['lag_ms'], round(error, 2))
        self.assertEqual(len(failures), 6)

    def test_same_fullscreen_picture_must_be_confirmed_by_both_screen_buffers(self):
        images, views = {}, {}
        for name in report.PREVIEWS:
            target = 'full' if name.endswith(('-full', '-back')) else name
            images[name] = ref.sha((target + '.png').encode())
            if name.startswith('translated-'):
                key, stage = name.rsplit('-', 1)
                views.setdefault(key, {})[stage] = dict(screen=dict(sha256=ref.sha(target.encode())))
        runs = [dict(key=k, launches=[dict(views=v)]) for k, v in views.items()]
        report.screenshots(images, runs)
        self.assertRaises(ValueError, report.screenshots, dict(images, thunar=images['no-vulkan']), runs)
        views['translated-x64-12']['back']['screen']['sha256'] = 'a' * 64
        self.assertRaises(ValueError, report.screenshots, images, runs)


class WindDesktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = ref.decode((EVIDENCE / 'wind-guest-2026-12-30.json').read_bytes())

    def test_orders_audio_focus_first_frame_and_memory(self):
        result = report.validate(self.data)
        self.assertEqual((result['launches'], result['frames'], result['screen_frames']), (48, 144, 144))
        self.assertEqual((result['intervals'], result['pixels'], result['alt_tab']), (5760, 79200, 24))
        self.assertEqual((result['stereo'], result['restored'], result['stopped_without_vulkan']), (24, 24, 2))
        self.assertFalse(result['physical'])
        self.assertEqual(result['renderer'], 'llvmpipe')
        self.assertEqual(result['max_buffer_error'], 0)
        self.assertEqual(result['max_screen_error'], 0)
        self.assertGreater(result['intervals_over_100ms'], 0)
        pairs = list(report.measurements(self.data))
        self.assertEqual(len(pairs), 24)
        self.assertEqual(sum(pair['over_100ms'] for pair in pairs), result['intervals_over_100ms'])
        self.assertTrue(all(0 < pair['median_us'] <= pair['p95_us'] <= pair['max_us'] for pair in pairs))

    def test_png_matches_all_display_bytes_for_each_scene(self):
        captures = {row['key']: row['launches'][0]['views'] for row in self.data['boots'][0]['runs']}
        for name, sha in self.data['png'].items():
            png = (EVIDENCE / f'wind-{name}-2026-12-30.png').read_bytes()
            self.assertEqual(ref.sha(png), sha)
            raw = zlib.decompress(png[41:])
            self.assertEqual(len(raw), 3841*800)
            self.assertEqual(set(raw[::3841]), {0})
            if name.startswith('translated-'):
                key, stage = name.rsplit('-', 1)
                view = captures[key][stage]
                rgb = b''.join(raw[i+1:i+3841] for i in range(0, len(raw), 3841))
                self.assertEqual(report.colors.sample(b'P6\n1280 800\n255\n'+rgb, view['area']), view['screen'])

    def test_unrelated_gpu_wrong_architecture_or_incomplete_capture_is_rejected(self):
        run = ('boots', 0, 'runs', 0, 'launches', 0)
        entered = run+('views', 'window')
        control = ('boots', 0, 'control')
        for path, value in [
            (('platform', 'physical'), True), (('platform', 'network'), 'nat'), (('platform', 'host_audio'), True),
            (('platform', 'vcpus'), 4), (('windows',), 'a'*64), (('after', 'system-template.img'), 'a'*64),
            (('kit', 'plan', 'packages', 'wine', 'version'), '11.17'),
            (('kit', 'modules', 'x86/d3d9.dll'), 'a'*64), (('kit_after',), 'a'*64),
            (('boots', 0, 'guest', 'opengl', 'mode'), 'accelerated'),
            (('boots', 0, 'guest', 'vulkan', 'deviceType'), 'PHYSICAL_DEVICE_TYPE_DISCRETE_GPU'),
            (('boots', 0, 'order'), 'translated-first'), (('boots', 0, 'runs', 0, 'key'), 'wine-x64-9'),
            (control+('acknowledged',), False), (control+('launched',), True),
            (control+('after', 'wine', 'user.reg'), 'a'*64), (control+('after', 'save'), 'a'*64),
            (run+('launch', 'files', 'Wind9.exe'), 'a'*64), (run+('switched',), 'NekoWind'),
            (run+('exit', 'save'), 'b'*64), (run+('exit', 'time_ms'), 1),
            (run+('exit', 'implementation', 'loader'), ['d3d9.dll:native']),
            (run+('exit', 'frames', 'window', 'patches'), ''), (entered+('memory_kib', 'Pss'), 0),
            (entered+('area', 0), 0), (entered+('modules',), ['Wind9.exe']),
            (entered+('screen', 'patches'), self.data['boots'][0]['runs'][0]['launches'][0]
             ['views']['input']['screen']['patches'])
        ]:
            changed = copy.deepcopy(self.data)
            root = changed
            for field in path[:-1]:
                root = root[field]
            root[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                report.validate(changed)
