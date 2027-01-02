"""Rendering claims need a real scene, matching API, activity and inventory."""
from copy import deepcopy
import os
import json
import tempfile
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

LIB = Path(__file__).resolve().parents[1] / 'arch/airootfs/usr/local/lib/nekoos/graphics'
sys.path.insert(0, str(LIB))
import frames

SYSTEM = dict(environment='none', complete=True, helpers={'64': 'a' * 64, '32': 'b' * 64},
              cards=[dict(driver='i915', pci='8086:9a68', branch='intel'),
                     dict(driver='nvidia', pci='10de:25a2', branch='615')])
TIMES = list(range(1, 121))


def scene(**changes):
    values = dict(tag='scene1', bits=64, api='opengl', sdl=3004016, video='x11', name='Test',
                  version='4.6', kind='accelerated', pci='8086:9a68', driver='i915', active=209,
                  key='keyboard', vsync=0, first=3000, cpu=4, elapsed=sum(TIMES),
                  samples=','.join(map(str, TIMES)))
    values.update(changes)
    return '\t'.join(map(str, values.values())) + '\n'


class Frames(unittest.TestCase):
    def test_cpu_guidance_only_covers_the_modes_that_ran_in_software(self):
        import runpy
        with patch.object(sys, 'path', [str(LIB), *sys.path]):
            guidance = runpy.run_path(str(LIB / 'window.py'))['guidance']
        cpu = dict(status='passed', mode='software')
        virtual = dict(status='passed', mode='virtual')
        missing = dict(status='unavailable', reason='loader32')
        data = dict(system=dict(cards=[dict(branch='virtual')]), cases=[cpu]*4)
        self.assertIn('кадры рисует процессор', guidance(data))
        data['cases'] = [virtual, cpu, virtual, cpu]
        self.assertNotIn('кадры рисует процессор', guidance(data))
        self.assertIn('отчёте', guidance(data))
        data['cases'] = [cpu, cpu, missing, missing]
        self.assertIn('32 бит', guidance(data))
        data.update(system=SYSTEM, cases=[dict(status='passed', mode='observed'), cpu]*2)
        self.assertNotIn('Кадры рисует процессор', guidance(data))

    def read(self, system=SYSTEM, **kw):
        return frames.parse(scene(**kw), 0, 64, 'opengl', True, system)

    def prime_system(self):
        return dict(SYSTEM, nvidia_module='615.71.09',
                    packages={'nvidia-prime': '1.0-6', 'nvidia-utils': '615.71.09-1',
                              'lib32-nvidia-utils': '615.71.09-1'})

    def test_save_is_explicit_private_and_does_not_replace_files_or_links(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'frames.json'
            stamp = Path(temp) / 'stamp.json'
            stamp.write_text(json.dumps({'git_commit': 'b'*40, 'ignored': str(temp)}))
            frames.export_report(path, {'auto': SYSTEM}, stamp)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            result = json.loads(path.read_text())
            self.assertEqual(result['runs']['auto'], SYSTEM)
            self.assertEqual(result['build']['commit'], 'b'*40)
            self.assertNotIn(str(temp), path.read_text())
            self.assertIs(result['physical_verified'], False)
            original = path.read_bytes()
            link = path.with_name('link')
            link.symlink_to(path)
            for target in (path, link):
                with self.assertRaises(FileExistsError):
                    frames.export_report(target, {'auto': {}}, stamp)
            self.assertEqual(path.read_bytes(), original)
            partial = path.with_name('partial')
            with patch.object(os, 'fsync', side_effect=OSError('full')), self.assertRaises(OSError):
                frames.export_report(partial, {'auto': {}}, stamp)
            self.assertFalse(partial.exists())

    def test_requests_cannot_fall_back_to_the_default_scene(self):
        system = self.prime_system()
        for change, error in (({'environment': 'kvm'}, 'prime-guest'), ({'environment': 'wsl'}, 'prime-guest'),
                              ({'environment': 'unknown'}, 'prime-guest'), ({'cards': []}, 'prime-card'),
                              ({'complete': False}, 'prime-card'), ({'nvidia_module': '-'}, 'prime-driver'),
                              ({'nvidia_module': '470.11'}, 'prime-driver'),
                              ({'packages': {'nvidia-utils': '615.71.09-1'}}, 'prime-tool')):
            with self.subTest(change=change), patch.object(frames, 'context', return_value=dict(system, **change)), \
                    patch.object(frames, 'prime_environment') as wrapper, patch.object(frames, 'run_case') as action:
                result = frames.measure(prime=True)
                self.assertEqual([r['reason'] for r in result['cases']], [error] * 4)
                self.assertFalse(frames.successful(result))
                self.assertFalse(result['physical_verified'])
                wrapper.assert_not_called()
                action.assert_not_called()
        for error in (None, OSError(), subprocess.TimeoutExpired('prime-run', 5)):
            with patch.object(frames, 'context', return_value=system), \
                    patch.object(frames, 'prime_environment', return_value=None, side_effect=error), \
                    patch.object(frames, 'run_case') as action:
                self.assertEqual(frames.measure(prime=True)['cases'][0]['reason'], 'prime-tool')
                action.assert_not_called()

    def test_prime_launch_is_scoped_and_uses_matching_32_bit_libraries(self):
        system = self.prime_system()
        with patch.dict(os.environ, {'DRI_PRIME': '1', '__GLX_VENDOR_LIBRARY_NAME': 'test', 'DISPLAY': ':0'}):
            default = frames.scene_environment()
            offload = frames.scene_environment(frames.OFFLOAD)
            self.assertNotIn('DRI_PRIME', default)
            self.assertNotIn('__GLX_VENDOR_LIBRARY_NAME', default)
            self.assertEqual(offload['DISPLAY'], ':0')
            self.assertEqual(offload['__GLX_VENDOR_LIBRARY_NAME'], 'nvidia')
            self.assertEqual(os.environ['__GLX_VENDOR_LIBRARY_NAME'], 'test')
            with self.assertRaises(ValueError):
                frames.scene_environment(dict(frames.OFFLOAD, LD_PRELOAD='bad'))
        with patch.object(Path, 'is_file', return_value=True), patch.object(subprocess, 'Popen') as launch:
            system['packages']['lib32-nvidia-utils'] = '610.0-1'
            result = frames.run_case(32, 'opengl', False, system, selectors=frames.OFFLOAD)
            self.assertEqual(result['reason'], 'prime-abi')
            launch.assert_not_called()

    def test_only_documented_wrapper_selectors_are_imported(self):
        with patch.object(frames, 'PRIME') as path, patch.object(subprocess, 'run') as execute:
            path.is_file.return_value = True
            path.is_symlink.return_value = False
            path.stat.return_value.st_uid, path.stat.return_value.st_mode = 0, 0o755
            reply = execute.return_value
            reply.stdout = b'LD_PRELOAD=bad\0' + b''.join(
                f'{k}={v}\0'.encode() for k, v in frames.OFFLOAD.items())
            reply.returncode = 0
            self.assertEqual(frames.prime_environment(), frames.OFFLOAD)
            self.assertEqual(execute.call_args.kwargs['env'], {'PATH': '/usr/bin', 'LC_ALL': 'C'})
            reply.stdout = reply.stdout.replace(b'NVIDIA_only', b'other')
            self.assertIsNone(frames.prime_environment())
            path.stat.return_value.st_mode = 0o777
            execute.reset_mock()
            self.assertIsNone(frames.prime_environment())
            execute.assert_not_called()

    def test_working_frames_do_not_imply_nvidia(self):
        intel = self.read()
        cpu = self.read(name='llvmpipe')
        nv = self.read(pci='10de:25a2', driver='nvidia-drm')
        for case in (intel, cpu):
            report = dict(cases=[nv, nv, nv, case])
            self.assertTrue(frames.successful(report))
            self.assertFalse(frames.successful(dict(report, requested='nvidia-prime')))
        self.assertTrue(frames.successful(dict(cases=[nv]*4, requested='nvidia-prime')))
        self.assertFalse(frames.successful(dict(cases=[], requested='nvidia-prime')))

    def test_nvml_is_separate_from_drm_time_and_requires_a_matching_stack(self):
        def read(system, sm='7', bits=64, **changes):
            fields = dict(tag='scene2', driver='nvidia', pci='10de:25a2', active=0, bits=bits)
            raw = scene(**{**fields, **changes}).rstrip('\n') + '\t' + sm + '\n'
            return frames.parse(raw, 0, bits, 'opengl', True, system)

        system = self.prime_system()
        for bits in (32, 64):
            case = read(system, bits=bits)
            self.assertEqual((case['mode'], case['nvml_sm_percent'], case['engine_ns']), ('observed', 7, 0))
            self.assertEqual(read(dict(system, environment='wsl'), bits=bits)['mode'], 'virtual')
            self.assertEqual(read(system, name='llvmpipe', bits=bits)['mode'], 'software')
            self.assertEqual(read(dict(system, nvidia_module='-'), bits=bits)['mode'], 'unknown')
            self.assertEqual(read(dict(system, cards=system['cards'] * 2), bits=bits)['mode'], 'unknown')
        system['packages'].pop('lib32-nvidia-utils')
        self.assertEqual(read(system, bits=32)['mode'], 'unknown')
        self.assertEqual(read(system)['mode'], 'observed')
        for change in (dict(sm='0'), dict(sm='-1'), dict(sm='101'), dict(sm='1\t2'),
                       dict(active=9), dict(driver='i915'), dict(pci='8086:9a68'), dict(kind='unknown')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                read(system, **change)
        with self.assertRaises(ValueError):
            frames.parse('scene2\t64\topengl\n', 0, 64, 'opengl', False, system)

    def test_xe_render_clock_both_abis_and_apis(self):
        system = dict(SYSTEM, cards=[dict(driver='xe', pci='8086:56a0', branch='intel')])

        def read(sys=system, bits=64, api='opengl', ticks='17\t20\t1', **changes):
            fields = dict(tag='scene3', driver='xe', pci='8086:56a0', active=0, bits=bits,
                          api=api, kind='accelerated' if api == 'opengl' else 'discrete')
            raw = scene(**{**fields, **changes}).rstrip('\n') + '\t' + ticks + '\n'
            return frames.parse(raw, 0, bits, api, True, sys)

        for bits, api in frames.CASES:
            row = read(bits=bits, api=api)
            self.assertEqual(row['mode'], 'observed')
            self.assertEqual(row['drm_cycles'], dict(engine='rcs', busy=17, total=20, capacity=1))
            self.assertEqual(row['engine_ns'], 0)
            self.assertNotIn('nvml_sm_percent', row)
            self.assertFalse(frames.on_nvidia(row))
        self.assertEqual(read(ticks='35\t20\t2')['mode'], 'observed')
        self.assertEqual(read(api='vulkan', kind='integrated')['mode'], 'observed')
        self.assertEqual(read(name='llvmpipe')['mode'], 'software')
        self.assertEqual(read(dict(system, environment='kvm'))['mode'], 'virtual')
        for change in (dict(complete=False), dict(environment='unknown'), dict(cards=system['cards'] * 2),
                       dict(cards=[dict(driver='i915', pci='8086:56a0', branch='intel')])):
            self.assertEqual(read(dict(system, **change))['mode'], 'unknown')
        for fields in (dict(driver='i915'), dict(pci='10de:25a2'), dict(pci='-'),
                       dict(active=1), dict(kind='cpu'), dict(tag='scene2'), dict(tag='scene1')):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                read(**fields)
        for ticks in ('0\t5\t1', '7\t0\t1', '5\t10\t0', '21\t10\t2', '1\t1\t4294967296', '1\t-1\t1',
                      '1\t1\t1\t7', '1\t3', '4 ns\t9\t1', '18446744073709551616\t9\t1'):
            with self.subTest(ticks=ticks), self.assertRaises(ValueError):
                read(ticks=ticks)
        for fields in (dict(engine_ns=3), dict(nvml_sm_percent=9), dict(drm_cycles={}),
                       dict(drm_cycles=dict(row['drm_cycles'], engine='ccs')),
                       dict(drm_cycles=dict(row['drm_cycles'], busy=True))):
            self.assertFalse(frames.counter(system, dict(row, **fields)))

    def test_graphics_time_and_renderer_are_correlated(self):
        row = self.read()
        self.assertEqual(row['mode'], 'observed')
        self.assertEqual([row[k] for k in ('p50_ns', 'p95_ns', 'max_ns')], [60, 114, 120])
        self.assertEqual(row['cpu_percent'], 55.1)
        self.assertEqual(self.read(pci='10de:25a2', driver='nvidia-drm')['mode'], 'observed')
        vk = frames.parse(scene(api='vulkan', kind='discrete', driver='nvidia', key='pointer',
                                pci='10de:25a2', bits=32), 0, 32, 'vulkan', True, SYSTEM)
        self.assertEqual(vk['mode'], 'observed')
        self.assertEqual(self.read(name='GPU-1234567890-abcd-ef1234 Sample 0000:01:00.0')['renderer'], 'Sample')

    def test_no_physical_claim_for_virtual_software_or_missing_counters(self):
        for env in ('kvm', 'oracle', 'wsl', 'docker', 'unknown'):
            self.assertNotEqual(self.read(dict(SYSTEM, environment=env))['mode'], 'observed')
        for change in (dict(driver='nvidia'), dict(pci='10de:25a2'), dict(pci='1234:1111'),
                       dict(active=0, driver='-'), dict(kind='unknown')):
            self.assertEqual(self.read(**change)['mode'], 'unknown')
        for change in (dict(complete=False), dict(cards=SYSTEM['cards'] * 2), dict(cards=[])):
            self.assertEqual(self.read(dict(SYSTEM, **change))['mode'], 'unknown')
        for name in ('llvmpipe', 'SwiftShader', 'lavapipe', 'Software Rasterizer'):
            self.assertEqual(self.read(name=name)['mode'], 'software')
        self.assertEqual(self.read(kind='cpu')['mode'], 'software')
        self.assertEqual(self.read(dict(SYSTEM, cards=[dict(SYSTEM['cards'][0], branch='virtual')]))['mode'],
                         'virtual')

    def test_corrupted_renderer_samples_cannot_count_as_success(self):
        for change in (dict(key='synthetic'), dict(name=''), dict(name='test\nrow'), dict(tag='error1'),
                       dict(api='vulkan'), dict(bits=32), dict(version='a\x00b'), dict(driver='-'),
                       dict(pci='-'), dict(active=0), dict(active=-1), dict(first=0), dict(kind='discrete'),
                       dict(checked=True), dict(elapsed=111), dict(samples='0,' * 119 + '1'),
                       dict(samples='999999' * 4000), dict(samples='0,1'), dict(cpu='nan'), dict(cpu='1.5')):
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                self.read(**change)
        with self.assertRaises(ValueError):
            frames.parse(scene(), 1, 64, 'opengl', True, SYSTEM)
        with self.assertRaises(ValueError):
            frames.parse(scene(), 0, 64, 'opengl', False, SYSTEM)
        self.assertEqual(frames.parse(scene(key='synthetic'), 0, 64, 'opengl', False, SYSTEM)['input'], 'synthetic')

    def test_missing_32bit_libraries_are_explicit_and_never_rerouted(self):
        with patch.object(Path, 'is_file', return_value=False), patch.object(subprocess, 'Popen') as launch:
            for api in ('opengl', 'vulkan'):
                self.assertEqual(frames.run_case(32, api, False, SYSTEM)['reason'], 'loader32')
            launch.assert_not_called()
        with patch.object(Path, 'is_file', return_value=True), patch.object(subprocess, 'Popen') as launch:
            self.assertEqual(frames.run_case(32, 'opengl', False, dict(SYSTEM, helpers={}))['reason'], 'probe32')
            launch.assert_not_called()
        for code in ('sdl-library', 'sdl-symbols', 'renderer', 'window'):
            self.assertEqual(frames.parse('error1\t32\tvulkan\t' + code + '\n', 1, 32, 'vulkan', True,
                                          SYSTEM)['status'], 'unavailable')
        self.assertEqual(frames.parse('error1\t32\tvulkan\tpixels\n', 1, 32, 'vulkan', True,
                                      SYSTEM)['status'], 'failed')

    def test_cancel_stops_all_future_windows_and_reaps_the_active_child(self):
        signal = threading.Event()
        signal.set()
        with patch.object(frames, 'context', return_value=SYSTEM), patch.object(frames, 'run_case') as action:
            rows = frames.measure(True, signal)['cases']
            self.assertEqual([r['status'] for r in rows], ['cancelled'] * 4)
            action.assert_not_called()
        with patch.object(subprocess, 'Popen') as launch:
            child = launch.return_value.__enter__.return_value
            child.poll.return_value = None
            self.assertEqual(frames.run_case(64, 'vulkan', True, SYSTEM, signal)['status'], 'cancelled')
            child.kill.assert_called_once()
            child.wait.assert_called_once()
            child.communicate.assert_not_called()
        with patch.object(frames, 'context', return_value=SYSTEM), patch.object(frames, 'run_case') as action:
            action.return_value = frames.outcome(64, 'opengl', 'cancelled')
            rows = frames.measure(True)['cases']
            self.assertEqual([r['status'] for r in rows], ['cancelled'] * 4)
            action.assert_called_once()

    def test_changed_driver_discards_previous_results(self):
        changed = deepcopy(SYSTEM)
        changed['cards'][0]['driver'] = 'xe'
        with patch.object(frames, 'context', side_effect=[SYSTEM, changed]), patch.object(frames, 'run_case') as run:
            run.return_value = self.read()
            result = frames.measure()
        self.assertEqual([r['reason'] for r in result['cases']], ['changed'] * 4)
        self.assertIs(result['physical_verified'], False)
        self.assertNotIn('frame_ns', str(result))


class FocusedWindow(unittest.TestCase):
    def setUp(self):
        self.hardware = dict(deepcopy(SYSTEM), nvidia_module='615.71.09',
                             packages={'nvidia-utils': '615.71.09-1', 'lib32-nvidia-utils': '615.71.09-1',
                                       'nvidia-prime': '1.0-6'})

    def test_command_is_available_only_with_a_single_compatible_card_and_matching_wrapper(self):
        with patch.object(frames, 'prime_environment', return_value=frames.OFFLOAD) as ask:
            self.assertEqual(frames.game_prime(self.hardware), '')
            self.assertEqual(frames.PRIME_COMMAND, 'prime-run %command%')
            self.assertEqual(frames.game_prime(dict(self.hardware, environment='kvm')), 'prime-guest')
            self.assertEqual(frames.game_prime(dict(self.hardware, cards=SYSTEM['cards'][:1])), 'prime-card')
            self.assertEqual(frames.game_prime(dict(self.hardware, cards=SYSTEM['cards'] * 2)), 'prime-many')
            self.assertEqual(frames.game_prime(dict(self.hardware, nvidia_module='older')), 'prime-driver')
            missing = self.hardware['packages'].copy()
            del missing['lib32-nvidia-utils']
            self.assertEqual(frames.game_prime(dict(self.hardware, packages=missing)), 'prime-abi')
            ask.assert_called_once_with()
            ask.return_value = None
            self.assertEqual(frames.game_prime(self.hardware), 'prime-tool')

    def test_request_presentation_and_activity_are_separate(self):
        data = b'WINDOW1 steam nvidia 0 42 none - - 0\n'
        row = frames.window_result(data, 0, True, self.hardware)
        self.assertIn('показ', frames.window_description(row))
        self.assertEqual(row['activity'], {'source': 'none'})
        self.assertEqual(row['updates'], 42)
        self.assertEqual(row['presentations'], 0)
        data = b'WINDOW1 steam nvidia 55 42 drm-ns 8086:9a68 i915 8400\n'
        row = frames.window_result(data, 0, True, self.hardware)
        self.assertIn('другой карте', frames.window_description(row))
        self.assertTrue(frames.window_warning(row))
        self.assertFalse(frames.window_warning(dict(row, request='unset')))
        self.assertTrue(frames.window_warning(dict(status='unavailable')))
        self.assertEqual(row['activity']['driver'], 'i915')
        self.assertEqual(row['presentations'], 55)
        self.assertTrue(row['local'])
        for changes in (dict(environment='kvm'), dict(environment='wsl'), dict(complete=False),
                        dict(cards=SYSTEM['cards'] * 2), dict(cards=SYSTEM['cards'][1:]),
                        dict(cards=[dict(SYSTEM['cards'][0], driver='xe')])):
            row = frames.window_result(data, 0, True, dict(self.hardware, **changes))
            self.assertEqual(row['activity'], {'source': 'uncertain'})
            self.assertNotIn('8086:', str(row))

    def test_reject_wrong_app_and_untrusted_output(self):
        self.assertEqual(frames.window_result(b'UNAVAILABLE appid\n', 1, True, {}),
                         {'status': 'unavailable', 'reason': 'appid'})
        for value in ('0', '0620', '4294967296', ' ', '', '1;', '-7', '1\n', 620):
            with self.subTest(value=value), self.assertRaises(ValueError):
                frames.observe_window(value)
        sample = b'WINDOW1 window unset 130 40 nvml-sm 10de:25a2 nvidia 65\n'
        self.assertEqual(frames.window_result(sample, 0, False, self.hardware)['activity']['value'], 65)
        for value in (sample.replace(b'window', b'steam'), sample + b'private', sample * 2,
                      sample.replace(b'65', b'0'), sample.replace(b'65', b'105'),
                      sample.replace(b'40', b'-1'), sample.replace(b'10de:', b'8086:'),
                      sample.replace(b'nvml-sm', b'xe-cycles'), sample.replace(b'nvidia', b'my-name'),
                      sample.replace(b'nvml-sm', b'none'), b'UNAVAILABLE appid\n'):
            with self.subTest(invalid=value), self.assertRaises(ValueError):
                frames.window_result(value, 0, False, self.hardware)
        cancelled = threading.Event()
        cancelled.set()
        with patch.object(subprocess, 'Popen', side_effect=AssertionError):
            self.assertEqual(frames.observe_window('620', cancelled)['reason'], 'cancelled')
