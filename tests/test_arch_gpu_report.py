"""Replay a Live GPU export as untrusted data and check the matching build and USB control."""
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_gpu_report as review
import arch_live_gpu as gpu

VALIDATION = ROOT / 'docs/validation'


class Export(unittest.TestCase):
    def setUp(self):
        self.live = json.loads(review.REFERENCE.read_bytes())
        baseline = self.live['gpu_profile']['automatic']['system']
        self.stamp = self.live['build_info']['modes']['uefi-usb']
        self.ref = dict(stamp=self.stamp, system=baseline)
        self.data = dict(schema=1, kind='neko-gpu', physical_verified=False, build=self.stamp.copy(),
                         runs=self.live['gpu_profile']['interactive'])

    def test_refuses_a_mixed_build_or_wrong_statistics(self):
        result = review.compare(self.data, self.ref)
        self.assertEqual(result['prime_observed'], 0)
        self.assertFalse(result['physical_verified'])
        for keys, change in (
                (('physical_verified',), True),
                (('build', 'commit'), '9' * 40),
                (('runs', 'auto', 'system', 'helpers', '32'), '0' * 64),
                (('runs', 'nvidia-prime', 'interactive'), False),
                (('runs', 'nvidia-prime', 'cases', 1, 'reason'), 'window'),
                (('runs', 'auto', 'cases', 0, 'input'), 'synthetic'),
                (('runs', 'auto', 'cases', 1, 'points'), 0),
                (('runs', 'auto', 'cases', 1, 'first_us'), False),
                (('runs', 'auto', 'cases', 2, 'p95_ns'), 500),
                (('runs', 'auto', 'cases', 2, 'mode'), 'observed'),
                (('runs', 'auto', 'cases', 3, 'frame_ns', 34), 0)):
            data = copy.deepcopy(self.data)
            node = data
            for key in keys[:-1]:
                node = node[key]
            node[keys[-1]] = change
            with self.subTest(keys=keys), self.assertRaises((ValueError, RuntimeError)):
                review.compare(data, self.ref)

    def test_selects_an_exact_reviewed_build_and_requires_its_display_data(self):
        controls = [('live-gpu-usb-2026-12-30.json', None),
                    ('live-gpu-outputs-usb-2026-12-30.json', 'Виртуальный экран → virtio_gpu 1af4:1050'),
                    ('live-gpu-xe-usb-2027-01-02.json', 'Виртуальный экран → virtio_gpu 1af4:1050')]
        for name, output in controls:
            raw = (VALIDATION / name).read_bytes()
            parsed = review.stream_export(io.BytesIO(raw), None)
            self.assertEqual(parsed['output'], output)
            self.assertEqual((parsed['auto_observed'], parsed['prime_observed']), (0, 0))
            self.assertEqual(len(parsed['problems']), 8)
            self.assertIn('виртуальной среде', parsed['summary'])
            self.assertFalse(parsed['physical_verified'])
        record = json.loads(raw)
        with self.assertRaises(ValueError):
            review.compare(record, self.ref)
        for key in ['auto', 'nvidia-prime']:
            del record['runs'][key]['system']['outputs']
        with self.assertRaises(ValueError):
            review.compare(record, None)
        record['build']['commit'] = '../../unknown'
        with self.assertRaises(ValueError):
            review.compare(record, None)

    def test_xe_release_matches_both_binaries_and_rejects_mixing_builds(self):
        new = json.loads((VALIDATION / 'live-gpu-xe-usb-2027-01-02.json').read_bytes())
        old = json.loads((VALIDATION / 'live-gpu-outputs-usb-2026-12-30.json').read_bytes())
        self.assertEqual(new['build']['commit'], 'f59d4ec10f3b32b0c8ee88eb816d79709b5bd42a')
        self.assertEqual(new['runs']['auto']['system']['helpers'], review.XE_HELPERS)
        for actual, other in ((old, new), (new, old)):
            with self.assertRaises(ValueError):
                review.compare(dict(actual, build=other['build']), None)
            for bits in ('32', '64'):
                mixed = copy.deepcopy(actual)
                for key in ('auto', 'nvidia-prime'):
                    mixed['runs'][key]['system']['helpers'][bits] = other['runs'][key]['system']['helpers'][bits]
                with self.subTest(bits=bits), self.assertRaises(ValueError):
                    review.compare(mixed, None)

    def simulated_hybrid(self):
        auto, prime = (self.data['runs'][key] for key in ('auto', 'nvidia-prime'))
        system = copy.deepcopy(auto['system'])
        system.update(environment='none', nvidia_module=gpu.kit.COMMON,
                      cards=[dict(pci='8086:9a68', driver='i915', module='i915', branch='intel'),
                             dict(pci='10de:25a2', driver='nvidia', module='nvidia', branch='615')])
        system['outputs'] = dict(complete=True, ports=[
            dict(pci='8086:9a68', driver='i915', kind='panel', state='active')])
        self.ref['system']['outputs'] = gpu.scenes.VIRTIO_OUTPUTS
        auto['system'] = prime['system'] = system
        prime['cases'] = copy.deepcopy(auto['cases'])
        for run, vendor, driver, kind, pci in ((auto, 'Intel', 'i915', 'integrated', '8086:9a68'),
                                               (prime, 'NVIDIA', 'nvidia', 'discrete', '10de:25a2')):
            for row in run['cases']:
                row.update(renderer=vendor + ' test', version='test', pci=pci, driver=driver, mode='observed')
                row['class'] = 'accelerated' if row['api'] == 'opengl' else kind
                if run is prime:
                    row['nvml_sm_percent'] = 7
                else:
                    row['engine_ns'] = 35440
        return auto, prime

    def test_simulated_intel_and_nvidia_need_corresponding_process_activity(self):
        self.simulated_hybrid()
        result = review.compare(self.data, self.ref)
        self.assertEqual(result['problems'], [])
        self.assertEqual(result['auto_observed'], 4)
        self.assertIn('Повторите автовыбор', result['summary'])
        self.assertEqual(result['output'], 'Встроенный экран → Intel 8086:9a68')
        for value in (dict(driver='nvidia'), dict(pci='10de:25a2'), dict(kind='panel-1'), dict(serial='private')):
            wrong = copy.deepcopy(self.data)
            wrong['runs']['auto']['system']['outputs']['ports'][0].update(value)
            with self.assertRaises((ValueError, RuntimeError)):
                review.compare(wrong, self.ref)
        self.assertEqual(result['prime_observed'], 4)
        self.assertEqual(result['runs']['auto']['vulkan32']['evidence'], 'DRM')
        self.assertEqual(result['runs']['nvidia-prime']['opengl64']['evidence'], 'NVML')
        self.assertFalse(result['physical_verified'])
        for field, value in (('nvml_sm_percent', 101), ('pci', '8086:9a68'),
                             ('driver', 'i915'), ('engine_ns', 2000), ('renderer', 'llvmpipe')):
            bad = copy.deepcopy(self.data)
            bad['runs']['nvidia-prime']['cases'][1][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                review.compare(bad, self.ref)

    def return_data(self):
        auto, prime = self.simulated_hybrid()
        last = copy.deepcopy(auto)
        # Reorder the artificial times without changing their summary statistics.
        for row in last['cases']:
            row['frame_ns'].reverse()
        self.ref['return_supported'] = True
        self.data.update(schema=2)
        self.data['runs']['return'] = last
        return auto, prime, last

    def test_verified_three_run_export_needs_its_own_image_and_fresh_timing(self):
        raw = (VALIDATION / 'live-gpu-return-usb-2027-01-02.json').read_bytes()
        record = json.loads(raw)
        self.assertEqual(record['schema'], 2)
        parsed = review.stream_export(io.BytesIO(raw), None)
        self.assertEqual(parsed['commit'], '1679c210d54513e311891c0a7a8869fe3aa78fcc')
        self.assertFalse(parsed['physical_verified'])
        self.assertEqual((parsed['auto_observed'], parsed['prime_observed'],
                          parsed['return_observed'], parsed['matched_auto']), (0, 0, 0, 0))
        self.assertIn('после PRIME 0/4', parsed['summary'])
        self.assertEqual(set(parsed['runs']), {'auto', 'nvidia-prime', 'return'})
        self.assertEqual(len(parsed['problems']), 12)
        self.assertEqual(parsed['output'], 'Виртуальный экран → virtio_gpu 1af4:1050')
        for other in review.REFERENCES[:-1]:
            with self.assertRaises(ValueError):
                review.compare(record, review.reference(other))
        for index in range(4):
            altered = json.loads(raw)
            altered['runs']['return']['cases'][index] = altered['runs']['auto']['cases'][index]
            with self.assertRaisesRegex(ValueError, 'Повторён прежний замер'):
                review.compare(altered, None)

    def test_return_is_checked_per_api_against_initial_selection(self):
        auto, prime, last = self.return_data()
        # Automatic Vulkan can select NVIDIA even without a PRIME request.
        auto['cases'][1] = copy.deepcopy(prime['cases'][1])
        last['cases'][1] = copy.deepcopy(prime['cases'][1])
        last['cases'][1]['frame_ns'].reverse()
        result = review.compare(self.data, self.ref)
        self.assertEqual((result['return_observed'], result['matched_auto']), (4, 4))
        self.assertEqual(result['summary'], review.frames.comparison_summary(self.data['runs']))
        self.assertFalse(result['physical_verified'])
        self.assertEqual(result['problems'], [])
        last['cases'][2] = copy.deepcopy(prime['cases'][2])
        last['cases'][2]['frame_ns'].reverse()
        result = review.compare(self.data, self.ref)
        self.assertEqual((result['return_observed'], result['matched_auto']), (4, 3))
        self.assertEqual(result['problems'], [dict(run='return', bits=32, api='opengl', reason='not-restored')])
        self.assertIn('После PRIME · OpenGL 32', result['summary'])
        self.assertIn('другая карта', result['summary'])
        self.assertEqual(result['summary'], review.frames.comparison_summary(self.data['runs']))

    def test_return_rejects_reuse_mixed_screens_and_old_images(self):
        self.return_data()
        with self.assertRaises(ValueError):
            review.compare(self.data, dict(self.ref, return_supported=False))
        for modify in (
                lambda d: d.update(schema=1),
                lambda d: d.update(schema=True),
                lambda d: d['runs'].pop('return'),
                lambda d: d['runs']['return'].update(requested='nvidia-prime'),
                lambda d: d['runs']['return']['cases'].__setitem__(1, d['runs']['auto']['cases'][1]),
                lambda d: d['runs']['return']['system']['outputs'].update(ports=[]),
                lambda d: d['runs']['return']['cases'][0].update(p95_ns=1)):
            data = copy.deepcopy(self.data)
            modify(data)
            with self.subTest(line=modify.__code__.co_firstlineno), self.assertRaises(ValueError):
                review.compare(data, self.ref)

    def test_return_keeps_original_failures_and_a_new_prime_uses_latest_automatic(self):
        cpu = copy.deepcopy(self.data['runs']['auto']['cases'][2])
        auto, prime, last = self.return_data()
        auto['cases'][2] = cpu
        series = {}
        for item in (auto, prime, last):
            series = review.frames.collect_runs(series, item)
        self.assertIs(series['auto'], auto)
        self.assertIs(series['return'], last)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'report.json'
            review.frames.export_report(file, series, Path(tmp) / 'missing')
            payload = json.loads(file.read_bytes())
            self.assertEqual(payload['schema'], 2)
            self.assertEqual(payload['runs'], series)
        value = review.compare(self.data, self.ref)
        self.assertEqual((value['auto_observed'], value['return_observed'], value['matched_auto']), (3, 4, 3))
        self.assertIn('Автовыбор · OpenGL 32', value['summary'])
        self.assertIn('CPU', value['summary'])
        self.assertEqual(value['summary'], review.frames.comparison_summary(series))
        fresh = review.frames.collect_runs(series, prime)
        self.assertEqual(list(fresh), ['auto', 'nvidia-prime'])
        self.assertIs(fresh['auto'], last)
        self.assertEqual(review.frames.collect_runs(series, auto), {'auto': auto})

    def test_return_requires_same_context_and_order(self):
        auto, prime = self.simulated_hybrid()
        collect = review.frames.collect_runs
        series = collect(collect({}, prime), auto)
        self.assertEqual(list(series), ['nvidia-prime', 'auto'])
        self.assertEqual(collect(series, auto), {'auto': auto})
        pair = collect(series, prime)
        self.assertEqual(list(pair), ['auto', 'nvidia-prime'])
        other = copy.deepcopy(auto)
        other['system']['outputs']['ports'] = []
        self.assertEqual(collect(pair, other), {'auto': other})
        self.assertEqual(collect(pair, None), {})
        other['cases'][1] = review.frames.outcome(64, 'vulkan', 'changed')
        self.assertEqual(collect(pair, other), {})

    def test_full_prime_does_not_hide_automatic_32_bit_cpu_fallback(self):
        cpu = copy.deepcopy(self.data['runs']['auto']['cases'][2])
        auto, prime = self.simulated_hybrid()
        auto['cases'][2] = cpu
        value = review.compare(self.data, self.ref)
        self.assertEqual((value['auto_observed'], value['prime_observed']), (3, 4))
        self.assertEqual(value['problems'], [dict(run='auto', bits=32, api='opengl', reason='software')])
        self.assertIn('OpenGL 32', value['summary'])
        self.assertIn('CPU', value['summary'])
        self.assertIn('библиотеки', value['summary'])
        prime['cases'][1] = copy.deepcopy(auto['cases'][1])
        value = review.compare(self.data, self.ref)
        self.assertEqual(value['prime_observed'], 3)
        self.assertEqual(value['problems'][1], dict(run='nvidia-prime', bits=64, api='vulkan', reason='other-gpu'))
        self.assertFalse(value['physical_verified'])
        self.data['summary'] = 'fake'
        with self.assertRaises(ValueError):
            review.compare(self.data, self.ref)

    def test_unavailable_missing_counter_and_failed_input_give_distinct_actions(self):
        auto, prime = self.simulated_hybrid()
        for reason, words in (('loader32', 'загрузчик'), ('probe32', 'модуль теста'),
                              ('input-timeout', 'пробел'), ('vk-device', 'драйвер Vulkan'),
                              ('sdl-library', 'SDL3'), ('pixels', 'кадра'), ('cancelled', 'отменена')):
            with self.subTest(reason=reason):
                prime['cases'][3] = review.frames.outcome(32, 'vulkan', reason)
                result = review.compare(self.data, self.ref)
                self.assertIn('PRIME · Vulkan 32', result['summary'])
                self.assertIn(words, result['summary'])
                self.assertEqual(result['prime_observed'], 3)
        auto['cases'][0].update(mode='unknown', engine_ns=0, driver=None)
        value = review.compare(self.data, self.ref)
        self.assertEqual(value['problems'][0]['reason'], 'unknown')
        self.assertIn('счётчику', value['summary'])
        self.assertNotIn('CPU', value['summary'])

    def test_wrong_abi_must_not_suggest_an_unrelated_package(self):
        for bits, reason in ((64, 'loader32'), (32, 'probe64'), (64, 'probe32')):
            row = review.frames.outcome(bits, 'opengl', reason)
            with self.subTest(bits=bits, reason=reason), self.assertRaisesRegex(ValueError, 'разрядностью'):
                review.scene(row, bits, 'opengl', self.ref['system'])

    def test_xe_cycles_require_both_new_helpers_and_one_source_of_telemetry(self):
        auto, _ = self.simulated_hybrid()
        system = auto['system']
        system['cards'][0].update(pci='8086:56a0', driver='xe', module='xe')
        system['outputs']['ports'][0].update(pci='8086:56a0', driver='xe')
        for row in auto['cases']:
            row.update(pci='8086:56a0', driver='xe', engine_ns=0,
                       drm_cycles=dict(engine='rcs', busy=13, total=20, capacity=1))
            if row['api'] == 'vulkan':
                row['class'] = 'discrete'
        old = system['helpers'].copy()
        with self.assertRaises(ValueError):
            review.compare(self.data, self.ref)
        for bits in ('32', '64'):
            system['helpers'] = self.ref['system']['helpers'] = {**review.XE_HELPERS, bits: old[bits]}
            with self.assertRaises(ValueError):
                review.compare(self.data, self.ref)
        system['helpers'] = self.ref['system']['helpers'] = review.XE_HELPERS.copy()
        result = review.compare(self.data, self.ref)
        self.assertEqual(result['auto_observed'], 4)
        self.assertEqual(result['prime_observed'], 4)
        self.assertFalse(result['physical_verified'])
        self.assertTrue(all(v['evidence'] == 'DRM Xe' for v in result['runs']['auto'].values()))
        for wrong in (dict(engine_ns=5), dict(nvml_sm_percent=4), dict(drm_cycles={}),
                      dict(drm_cycles=dict(auto['cases'][0]['drm_cycles'], total=12)),
                      dict(drm_cycles=dict(auto['cases'][0]['drm_cycles'], busy=True)),
                      dict(drm_cycles=dict(auto['cases'][0]['drm_cycles'], pid='x'))):
            data = copy.deepcopy(self.data)
            data['runs']['auto']['cases'][0].update(wrong)
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                review.compare(data, self.ref)

    def test_incomplete_display_does_not_imply_a_working_screen(self):
        auto, prime = self.simulated_hybrid()
        auto['system']['outputs'] = dict(complete=False, ports=[])
        result = review.compare(self.data, self.ref)
        self.assertIn('не определено', result['summary'])
        self.assertFalse(result['physical_verified'])
        auto['system']['outputs'] = dict(complete=True, ports=[])
        self.assertIn('Активный выход', review.compare(self.data, self.ref)['summary'])

    def test_inventory_and_screens_match_the_same_live_build(self):
        table = (VALIDATION / 'live-gpu-packages-2026-12-30.tsv').read_text(encoding='utf-8')
        header, *rows = [line.split('\t') for line in table.splitlines()]
        self.assertEqual(header, ['name', 'version', 'repo', 'pkgbase', 'licenses', 'url', 'sha256'])
        self.assertEqual(len({r[0] for r in rows}), 633)
        for name, version, repo, source, license_names, url, digest in rows:
            self.assertIn(repo, ('core', 'extra', 'multilib'))
            self.assertTrue(source and license_names and url)
            self.assertTrue(gpu.vm.valid_digest(digest))
        lock = ''.join(f'{r[0]} {r[1]}\n' for r in rows).encode()
        self.assertEqual(hashlib.sha256(lock).hexdigest(), gpu.PACKAGES)
        profile = self.live['gpu_profile']
        for name, digest in [('menu', profile['fallback']['uefi']['menu']), ('compare', profile['screens']['prime'])]:
            path = VALIDATION / f'live-gpu-{name}-2026-12-30.png'
            self.assertEqual(gpu.vm.sha256_file(path), digest)

    def test_recovered_fat32_export_matches_home_and_clipboard(self):
        ref = review.reference(review.REFERENCE)
        path = VALIDATION / 'live-gpu-usb-2026-12-30.json'
        result = review.replay(path, lambda v: review.compare(v, ref), None, False)
        trial = self.live['gpu_profile']
        self.assertEqual(result['report_sha256'], trial['usb']['frames.json'])
        self.assertEqual(trial['usb']['frames.json'], trial['export_sha256'])
        self.assertEqual(trial['usb']['before.txt'], gpu.SENTINEL_SHA)
        self.assertFalse(result['physical_verified'])
        self.assertEqual(result['prime_observed'], 0)
        screen = VALIDATION / 'live-gpu-save-2026-12-30.png'
        self.assertEqual(gpu.vm.sha256_file(screen), trial['screens']['save-usb'])

    def test_unmounted_usb_stream_reuses_all_file_checks(self):
        path = VALIDATION / 'live-gpu-usb-2026-12-30.json'
        raw = path.read_bytes()
        ref = review.reference(review.REFERENCE)
        self.assertEqual(review.stream_export(io.BytesIO(raw), ref),
                         review.replay(path, lambda v: review.compare(v, ref), None, False))
        changed = json.loads(raw)
        changed['runs']['auto']['cases'][0]['p95_ns'] = 1
        for bad in (b'', raw[:-4], b'{"a":1,"a":2}', raw + b' ' * 262144,
                    b'\xff', raw + raw, json.dumps(changed).encode()):
            with self.subTest(length=len(bad)), self.assertRaises((ValueError, RuntimeError)):
                review.stream_export(io.BytesIO(bad), ref)
        source = io.BytesIO(b'x' * 300000)
        with self.assertRaises(ValueError):
            review.stream_export(source, ref)
        self.assertEqual(source.tell(), 256 * 1024 + 1)

    def test_report_reader_rejects_duplicate_fields(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'bad.json'
            path.write_text('{"schema":1,"schema":1}')
            with self.assertRaisesRegex(ValueError, 'Повторяющееся поле'):
                review.replay(path, lambda v: review.compare(v, self.ref), None, False)
