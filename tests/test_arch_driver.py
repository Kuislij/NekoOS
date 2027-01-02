"""Controls for the signed dual-ABI GPU profile and the boot gate."""
import base64
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/graphics'))
import arch_driver_kit as kit
import arch_driver_guard as guard
import arch_driver_install as installer
import arch_driver_report as report
import arch_render_kit as render


class RecoveryEvidence(unittest.TestCase):
    evidence = ROOT / 'docs/validation/driver-update-2026-12-30.json'

    def test_two_different_failures_keep_the_third_document(self):
        trial = json.loads(self.evidence.read_bytes())
        self.assertEqual(report.validate(trial), dict(boots=20, desktop_checks=12, recoveries=2,
                                                     controls=5, documents=3, archives=113,
                                                     physical=False, accelerated=False))
        for label, digest in trial['screens'].items():
            name = 'update' if label == 'first-update' else label
            image = self.evidence.with_name(f'driver-{name}-2026-12-30.png')
            self.assertEqual(sha256(image.read_bytes()).hexdigest(), digest)

    def test_independent_repeat_after_mpv_with_the_video_test_template(self):
        trial = json.loads(self.evidence.with_name('driver-video-2026-12-30.json').read_bytes())
        first = json.loads(self.evidence.read_bytes())
        desktop = json.loads(self.evidence.with_name('video-desktop-2026-12-30.json').read_bytes())
        self.assertEqual(report.validate(trial), report.validate(first))
        self.assertEqual(trial['images'], desktop['template'])
        self.assertEqual(trial['kit']['plans'], first['kit']['plans'])
        self.assertTrue({row['boot'] for row in trial['boots']}.isdisjoint(row['boot'] for row in first['boots']))
        for stage in ('before', 'after'):
            self.assertEqual(first['verified'][stage]['installed'], 603)
            self.assertEqual(trial['verified'][stage]['installed'], 609)
        for label, digest in trial['screens'].items():
            path = self.evidence.with_name(f'driver-video-{label}-2026-12-30.png')
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)

    def test_device_group_is_bound_to_the_guard_through_both_recoveries(self):
        path = self.evidence.with_name('driver-group-2026-12-30.json')
        data = json.loads(path.read_bytes())
        result = report.validate(data)
        self.assertEqual((result['boots'], result['controls'], result['recoveries']), (20, 6, 2))
        records = [json.loads(p.read_bytes()) for p in (self.evidence,
                   self.evidence.with_name('driver-video-2026-12-30.json'))] + [data]
        self.assertEqual(len({boot['boot'] for r in records for boot in r['boots']}), 60)
        self.assertTrue(all(r['kit']['plans'] == data['kit']['plans'] for r in records))
        self.assertEqual(data['adapters']['seed'], ['1af4:1050=virtual'])
        self.assertEqual(data['refused'][-1], 'adapters')
        self.assertFalse(result['physical'])
        self.assertFalse(result['accelerated'])
        for label, digest in data['screens'].items():
            image = path.with_name(f'driver-group-{label}-2026-12-30.png')
            self.assertEqual(sha256(image.read_bytes()).hexdigest(), digest)
        medium = data['kit']['profiles'][kit.NEXT]
        for field in ('before', 'after', 'seed', 'incomplete'):
            changed = deepcopy(data)
            changed['adapters'][field] = ['10de:25a2=615']
            with self.subTest(field=field), self.assertRaises(ValueError):
                report.validate(changed)
        for modify in (
                lambda d: d['refused'].pop(),
                lambda d: d['adapters'].update(probe='f' * 64),
                lambda d: d['verified']['after']['graphics'].update(profile=sha256(kit.encode(medium)).hexdigest()),
                lambda d: d['sources'].update({'arch/airootfs/usr/local/lib/nekoos/graphics/diagnostics.py': '0' * 64}),
                lambda d: d.update(schema=True)):
            changed = deepcopy(data)
            modify(changed)
            with self.assertRaises(ValueError):
                report.validate(changed)
        old = deepcopy(data)
        old['schema'] = 1
        del old['adapters']
        old['refused'].pop()
        with self.assertRaises(ValueError):
            report.validate(old)

    def test_signed_hybrid_stack_and_independent_fifth_recovery_run(self):
        path = self.evidence.with_name('driver-hybrid-2027-01-02.json')
        data = json.loads(path.read_bytes())
        self.assertEqual(report.validate(data), dict(boots=20, desktop_checks=12, recoveries=2,
                                                    controls=10, documents=3, archives=113,
                                                    physical=False, accelerated=False))
        earlier = [self.evidence.with_name(f'driver-{tag}-2026-12-30.json')
                   for tag in ('update', 'video', 'group', 'outputs')]
        series = [json.loads(p.read_bytes()) for p in earlier] + [data]
        self.assertEqual(len({boot['boot'] for r in series for boot in r['boots']}), 100)
        self.assertEqual(data['refused'][4:8], ['nvml32', 'intel-dri64', 'intel-gallium32', 'prime-layer'])
        for profile in data['kit']['profiles'].values():
            self.assertEqual(len(profile['files']), 43)
        for label, digest in data['screens'].items():
            image = path.with_name(f'driver-hybrid-{label}-2027-01-02.png')
            self.assertEqual(sha256(image.read_bytes()).hexdigest(), digest)
        for modify in (
                lambda d: d['refused'].pop(4),
                lambda d: d.update(schema=2),
                lambda d: d['kit']['profiles'][kit.NEXT]['files'].pop('usr/lib/dri/libdril_dri.so'),
                lambda d: d['kit']['profiles'].update(series[-2]['kit']['profiles'])):
            changed = deepcopy(data)
            modify(changed)
            with self.assertRaises(ValueError):
                report.validate(changed)

    def test_incomplete_or_exaggerated_results_fail_replay(self):
        trial = json.loads(self.evidence.read_bytes())
        fake = '0' * 64
        mutations = (
            ('catalogs', 'after', 'approval', fake),
            ('kit', 'plans', kit.NEXT, 'packages', 'lib32-nvidia-utils', 'version', 'old'),
            ('kit', 'profiles', kit.BASE, 'files', 'usr/lib/firmware/nvidia/615.71.09/gsp_ga10x.bin', fake),
            ('kit_after', fake),
            ('verified', 'before', 'checked', 35),
            ('verified', 'after', 'facts', 'PACKAGES', fake),
            ('verified', 'after', 'graphics', 'initrd', trial['verified']['before']['graphics']['initrd']),
            ('history', 'sequence', 1),
            ('boots', 1, 'boot', trial['boots'][0]['boot']),
            ('boots', 2, 'tag', 'init-verify'),
            ('boots', 11, 'renderer', 'nvidia'),
            ('boots', 18, 'kernel', trial['boots'][11]['kernel']),
            ('refused', trial['refused'][:-1]),
            ('incomplete', 'after', 'home', fake),
            ('incomplete', 'activation', 'accepted'),
            ('acceleration', 'required', 'frames'),
            ('platform', 'physical', True),
            ('xorg', 'rejected', 'timeout'),
            ('selections', 'acceleration-recovered', 'reason', 'desktop_not_ready'),
            ('selections', 'repeat', 'armed', True),
            ('documents', 'xorg-recovered', 'home', trial['boots'][0]['boot']),
            ('documents', 'repeat', 'sha256', 2, fake),
        )
        for *fields, value in mutations:
            with self.subTest(path=fields):
                copy = deepcopy(trial)
                item = copy
                for part in fields[:-1]:
                    item = item[part]
                if isinstance(item, dict):
                    self.assertIn(fields[-1], item)
                item[fields[-1]] = value
                with self.assertRaises(ValueError):
                    report.validate(copy)


class GraphicsRequirements(unittest.TestCase):
    def test_driver_control_does_not_confuse_all_four_renderers_with_nvidia(self):
        trial = json.loads((ROOT / 'docs/validation/render-2026-12-30.json').read_bytes())['boots'][2]
        data = trial['measurement']
        data['system']['outputs'] = dict(complete=True, ports=[
            dict(pci='1af4:1050', driver='virtio_gpu', kind='virtual', state='active')])
        profile = dict(kernel=data['system']['kernel'], version=kit.COMMON,
                       probe32=data['system']['helpers']['32'], inputs={'probe': data['system']['helpers']['64']},
                       adapters=['1af4:1050=virtual'])
        self.assertEqual(guard.check_renderers(profile, data, 'frames'), ','.join(['software']*4))
        with self.assertRaisesRegex(guard.Rejected, 'display'):
            guard.check_renderers(profile, dict(data, system=dict(data['system'], outputs=None)), 'frames')
        with self.assertRaisesRegex(guard.Rejected, 'acceleration'):
            guard.check_renderers(profile, data, 'nvidia')
        # A synthetic contract tests matching logic only. No display is involved.
        fixture = deepcopy(data)
        fixture['system'].update(environment='none', nvidia_module=kit.COMMON,
                                 cards=[dict(pci='10de:25a2', driver='nvidia', branch='615')])
        fixture['system']['outputs'] = dict(complete=True, ports=[
            dict(pci='10de:25a2', driver='nvidia', kind='dp', state='active')])
        profile['packages'] = {'nvidia-utils': kit.COMMON + '-1', 'lib32-nvidia-utils': kit.COMMON + '-1'}
        fixture['system']['packages'].update(profile['packages'])
        profile['adapters'] = ['10de:25a2=615']
        for row in fixture['cases']:
            row.update(pci='10de:25a2', renderer='GPU', mode='observed', engine_ns=1, driver='nvidia-drm')
            row['class'] = 'discrete' if row['api'] == 'vulkan' else 'accelerated'
        guard.check_renderers(profile, fixture, 'nvidia')
        for change in (lambda d: d['cases'][3].update(engine_ns=0),
                       lambda d: d['cases'][0].update(engine_ns=True),
                       lambda d: d['cases'][0].update(renderer='llvmpipe'),
                       lambda d: d['cases'][2].update(pci='8086:9a68'),
                       lambda d: d['cases'][1].update(mode='software'),
                       lambda d: d['cases'][0].update(status='unavailable'),
                       lambda d: d['cases'][0].update(points=0),
                       lambda d: d['system'].update(nvidia_module='other'),
                       lambda d: d['system'].update(environment='kvm'),
                       lambda d: d['system']['cards'].append(d['system']['cards'][0]),
                       lambda d: d['system']['helpers'].pop('64'),
                       lambda d: d['system']['helpers'].pop('32')):
            wrong = deepcopy(fixture)
            change(wrong)
            with self.assertRaises(guard.Rejected):
                guard.check_renderers(profile, wrong, 'nvidia')

    def test_even_a_successful_renderer_cannot_drop_the_second_board(self):
        igpu, rtx = '8086:9a68=intel', '10de:25a2=615'
        profile = dict(adapters=sorted([igpu, rtx, rtx]))
        guard.require_group(profile, [rtx, igpu, rtx])
        for rows in ([rtx, rtx], [igpu, rtx], [igpu, rtx, '10de:2684=615'],
                     [igpu, rtx, '10de:1b80=580'], [igpu, rtx, rtx, rtx]):
            with self.subTest(rows=rows), self.assertRaisesRegex(guard.Rejected, '^adapters$'):
                guard.require_group(profile, rows)
        for group in ([], [igpu, '1af4:1050=virtual'], [rtx, '10de:1b80=580'],
                      ['10de:ffff=unknown'], ['10de:25a2=intel']):
            with self.subTest(group=group), self.assertRaisesRegex(guard.Rejected, '^adapters$'):
                guard.require_group(dict(adapters=sorted(group)), group)

    @staticmethod
    def hybrid():
        trial = json.loads((ROOT / 'docs/validation/render-2026-12-30.json').read_bytes())['boots'][2]
        data = trial['measurement']
        data['requested'] = 'nvidia-prime'
        system = data['system']
        packages = {'nvidia-prime': '1.0-6', 'nvidia-utils': kit.COMMON + '-1', 'lib32-nvidia-utils': kit.COMMON + '-1'}
        system['packages'].update(packages)
        panel = dict(pci='8086:9a68', driver='i915', kind='panel', state='active')
        system.update(environment='none', nvidia_module=kit.COMMON, outputs=dict(complete=True, ports=[panel]),
                      cards=[dict(pci='8086:9a68', driver='i915', branch='intel'),
                             dict(pci='10de:25a2', driver='nvidia', branch='615')])
        profile = dict(kernel=system['kernel'], version=kit.COMMON, packages=packages,
                       probe32=system['helpers']['32'], inputs={'probe': system['helpers']['64']},
                       adapters=['10de:25a2=615', '8086:9a68=intel'])
        for row in data['cases']:
            row.update(pci='10de:25a2', renderer='GPU', mode='observed', engine_ns=0, driver='nvidia', nvml_sm_percent=7)
            row['class'] = 'discrete' if row['api'] == 'vulkan' else 'accelerated'
        auto = deepcopy(data)
        del auto['requested']
        for row in auto['cases']:
            row.update(pci='8086:9a68', renderer='Intel', engine_ns=860, driver='i915')
            row['class'] = 'integrated' if row['api'] == 'vulkan' else 'accelerated'
            del row['nvml_sm_percent']
        return profile, auto, data

    def test_hybrid_boot_checks_the_panel_and_offloaded_process_in_both_abis(self):
        profile, _, data = self.hybrid()
        self.assertFalse(guard.offload(profile, 'frames'))
        self.assertFalse(guard.offload(dict(adapters=['10de:25a2=615']), 'nvidia'))
        guard.check_renderers(profile, data, 'nvidia')
        for value in (0, 101, True, 0.1, '1', None):
            wrong = deepcopy(data)
            wrong['cases'][3]['nvml_sm_percent'] = value
            with self.subTest(value=value), self.assertRaises(guard.Rejected):
                guard.check_renderers(profile, wrong, 'nvidia')
        for change in (lambda d: d.pop('requested'),
                       lambda d: d['system']['packages'].pop('lib32-nvidia-utils'),
                       lambda d: d['system']['packages'].update({'nvidia-prime': 'other'}),
                       lambda d: d['cases'][0].update(engine_ns=14),
                       lambda d: d['cases'][0].update(engine_ns=False),
                       lambda d: d['cases'][0].pop('nvml_sm_percent'),
                       lambda d: d['cases'][1].update(driver='nvidia-drm'),
                       lambda d: d['cases'][2].update(renderer='Software Rasterizer'),
                       lambda d: d['system'].pop('outputs'),
                       lambda d: d['system']['outputs'].update(complete=False),
                       lambda d: d['system']['outputs']['ports'][0].update(driver='xe'),
                       lambda d: d['system']['outputs']['ports'][0].update(state='off'),
                       lambda d: d['system']['outputs']['ports'][0].update(kind='hdmi'),
                       lambda d: d['system']['outputs']['ports'][0].update(pci='10de:25a2', driver='nvidia')):
            wrong = deepcopy(data)
            change(wrong)
            with self.assertRaises(guard.Rejected):
                guard.check_renderers(profile, wrong, 'nvidia')

    def test_hybrid_checks_ordinary_apps_before_and_after_prime(self):
        profile, auto, prime = self.hybrid()
        # The app can independently select NVIDIA for one Vulkan ABI.
        auto['cases'][1] = deepcopy(prime['cases'][1])
        with patch.object(guard.os, 'geteuid', return_value=1000), patch.object(guard.os, 'uname') as host, \
                patch.object(guard.sp, 'run') as command, patch('builtins.print') as output:
            host.return_value.release = profile['kernel']

            def provide(*records):
                command.reset_mock()
                output.reset_mock()
                command.side_effect = [guard.sp.CompletedProcess([], 0, json.dumps(d).encode()) for d in records]

            provide(auto, prime, auto)
            guard.desktop(profile, 'nvidia')
            normal = [str(guard.LAUNCHER), '--render']
            self.assertEqual([x.args[0] for x in command.call_args_list], [normal, normal + ['--prime'], normal])
            times = [x.kwargs['timeout'] for x in command.call_args_list]
            self.assertTrue(190 >= times[0] >= times[1] >= times[2] > 0)
            output.assert_called_with('NEKO_DRIVER_DESKTOP', profile['kernel'], 'nvidia', flush=True)
            for index in (0, 2):
                for change in (
                        lambda a: a.update(requested='nvidia-prime'),
                        lambda a: a.update(physical_verified=True),
                        lambda a: a['cases'][2].update(renderer='llvmpipe'),
                        lambda a: a['cases'][3].update(engine_ns=0),
                        lambda a: a['cases'][0].update(mode='unknown'),
                        lambda a: a['cases'][1].update(nvml_sm_percent=0),
                        lambda a: a['system']['outputs']['ports'][0].update(state='off'),
                        lambda a: a['system']['packages'].update(mesa='changed'),
                        lambda a: a['cases'][3].update({'class': 'discrete'})):
                    records = [deepcopy(auto), prime, deepcopy(auto)]
                    change(records[index])
                    provide(*records)
                    with self.subTest(index=index, change=change), self.assertRaises(guard.Rejected):
                        guard.desktop(profile, 'nvidia')
                    self.assertNotIn('NEKO_DRIVER_DESKTOP', [x.args[0] for x in output.call_args_list])
            changed = deepcopy(auto)
            changed['cases'][2] = deepcopy(prime['cases'][2])
            provide(auto, prime, changed)
            with self.assertRaisesRegex(guard.Rejected, 'offload-return'):
                guard.desktop(profile, 'nvidia')
            provide(auto, prime, auto)
            with patch.object(guard.time, 'monotonic', side_effect=[0, 1, 120, 191]):
                with self.assertRaisesRegex(guard.Rejected, 'frames'):
                    guard.desktop(profile, 'nvidia')
            self.assertEqual(command.call_count, 2)
            provide(auto)
            guard.desktop(profile, 'frames')
            self.assertEqual(command.call_count, 1)

    def test_inspection_requires_an_unprivileged_complete_read(self):
        required = '1af4:1050=virtual'
        profile = dict(adapters=[required])
        with patch.object(guard.pwd, 'getpwnam') as user, patch.object(guard.sp, 'run') as command:
            user.return_value.pw_uid, user.return_value.pw_gid = 1000, 1000
            process = command.return_value
            process.returncode, process.stderr, process.stdout = 0, '', required + '\n'
            guard.inspect_group(profile)
            kwargs = command.call_args.kwargs
            self.assertEqual((kwargs['user'], kwargs['group'], kwargs['extra_groups']), (1000, 1000, []))
            self.assertNotIn('DISPLAY', kwargs['env'])
            self.assertEqual(command.call_args.args[0][-1], '--driver-group')
            for code, error, output in [(1, '', required), (0, 'warning', required), (0, '', ''),
                                        (0, '', required + ',' + required), (0, '', '10de:25a2=615')]:
                process.returncode, process.stderr, process.stdout = code, error, output
                with self.subTest(output=output), self.assertRaisesRegex(guard.Rejected, '^adapters$'):
                    guard.inspect_group(profile)
            user.return_value.pw_uid = 0
            with self.assertRaisesRegex(guard.Rejected, '^privilege$'):
                guard.inspect_group(profile)

    def test_mixed_and_missing_files_are_rejected_by_category(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            for path, problem in (('usr/lib/modules/7/nvidia.ko.zst', 'module'),
                                  ('usr/lib/modules/7/vmlinuz', 'kernel'),
                                  ('usr/lib32/libGLX.so.0', 'library32'),
                                  ('usr/lib/firmware/nvidia/gsp.bin', 'firmware')):
                profile = dict(files={path: sha256(b'matched').hexdigest()})
                file = root / path
                file.parent.mkdir(parents=True, exist_ok=True)
                with self.assertRaisesRegex(guard.Rejected, problem):
                    guard.inspect_files(profile, root)
                file.write_bytes(b'wrong')
                with self.assertRaisesRegex(guard.Rejected, problem):
                    guard.inspect_files(profile, root)
                file.write_bytes(b'matched')
                if problem == 'library32':
                    with self.assertRaisesRegex(guard.Rejected, problem):
                        guard.inspect_files(profile, root)
                else:
                    guard.inspect_files(profile, root)
            with self.assertRaisesRegex(guard.Rejected, 'path'):
                guard.inspect_files({'files': {'usr/../outside': '0'*64}}, root)

    def test_both_abis_resolve_the_same_signed_libraries(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            icd = root / 'usr/share/vulkan/icd.d/nvidia_icd.json'
            icd.parent.mkdir(parents=True)
            icd.write_text(json.dumps({'ICD': {'library_path': 'libGLX_nvidia.so.0'}}))
            for folder in ('usr/lib', 'usr/lib32'):
                directory = root / folder
                (directory / 'dri').mkdir(parents=True)
                for lib, abi in (('libGLX_nvidia', '0'), ('libEGL_nvidia', '0'), ('libnvidia-ml', '1')):
                    target = lib + '.so.' + kit.COMMON
                    (directory / target).touch()
                    (directory / (lib + '.so.' + abi)).symlink_to(target)
                (directory / 'dri/libdril_dri.so').touch()
                (directory / 'dri/iris_dri.so').symlink_to('libdril_dri.so')
            guard.library_links(kit.COMMON, root)
            for path in ('usr/lib32/libnvidia-ml.so.1', 'usr/lib/dri/iris_dri.so'):
                link = root / path
                target = link.readlink()
                link.unlink()
                link.symlink_to('old.so')
                with self.assertRaisesRegex(guard.Rejected, 'library-link'):
                    guard.library_links(kit.COMMON, root)
                link.unlink()
                link.symlink_to(target)

    def test_initramfs_must_contain_all_early_and_late_files_and_one_kernel(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            files = {'usr/lib/modules/K/' + str(i) + '.ko.zst': sha256(bytes([i])).hexdigest() for i in range(6)}
            files.update({'usr/lib/firmware/fw-' + str(i): sha256(bytes([i])).hexdigest() for i in range(6, 11)})
            profile = dict(kernel='K', files=files)
            for i, key in enumerate(files):
                path = root / key
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(bytes([i]))
            guard.verify_tree(profile, root)
            path.write_bytes(b'incorrect')
            with self.assertRaisesRegex(guard.Rejected, 'initramfs-file'):
                guard.verify_tree(profile, root)
            path.write_bytes(bytes([10]))
            (root / 'usr/lib/modules/old').mkdir()
            with self.assertRaisesRegex(guard.Rejected, 'initramfs-kernel'):
                guard.verify_tree(profile, root)

    def test_a_host_path_cannot_be_passed_as_a_system_or_library_disk(self):
        with self.assertRaisesRegex(RuntimeError, 'token'):
            installer.isolated('invalid', 'a'*64)
        with self.assertRaisesRegex(RuntimeError, 'Unknown test release'):
            installer.main('a'*32, 'f'*64, '../other', 'c'*64, 'e'*64)


class DriverKits(unittest.TestCase):
    def test_require_the_four_modules_both_abis_and_integrated_graphics_per_kernel(self):
        for stamp in (kit.BASE, kit.NEXT):
            kernel = kit.PROFILES[stamp]['kernel']
            files = kit.tracked(kernel)
            self.assertEqual(len(files['nvidia-open']), 4)
            self.assertEqual(len([s for s in files['nvidia-utils'] if '/firmware/' in s]), 4)
            self.assertTrue(all('/' + kernel + '/' in s for s in files['linux'] + files['nvidia-open']))
            self.assertTrue(any('/i915.ko.' in s for s in files['linux']))
            for name in ('nvidia-utils', 'mesa', 'vulkan-intel', 'libglvnd', 'vulkan-icd-loader'):
                paths = ['usr/lib32/' + p.removeprefix('usr/lib/') for p in files[name]
                         if p.startswith('usr/lib/') and '/firmware/' not in p]
                self.assertEqual(files['lib32-' + name], paths)
            with self.assertRaises(ValueError):
                kit.validate(dict(snapshot=stamp, packages={}, repos={}), stamp)

    def test_updated_kit_covers_the_intel_stack_nvml_and_optimus(self):
        for stamp in (kit.BASE, kit.NEXT):
            files = kit.update_files(stamp)
            self.assertEqual(len(set(sum(files.values(), []))), 43)
            for lib, bits in (('lib', '64'), ('lib32', '32')):
                names = {p for rows in files.values() for p in rows if p.startswith('usr/' + lib + '/')}
                categories = {guard.category(p) for p in names}
                for problem in ('intel-dri', 'intel-gallium', 'nvml'):
                    self.assertIn(problem + bits, categories)
                self.assertIn(f'usr/{lib}/libnvidia-ml.so.{kit.COMMON}', names)
            self.assertIn('usr/share/vulkan/implicit_layer.d/nvidia_layers.json', files['nvidia-utils'])
        old = json.loads((ROOT / 'docs/validation/driver-outputs-2026-12-30.json').read_bytes())
        report.check_kit(old['kit'], 2)
        with self.assertRaises(ValueError):
            report.check_kit(old['kit'])
        old['schema'] = 3
        with self.assertRaises(ValueError):
            report.validate(old)

    def test_signed_tree_rejects_missing_or_ambiguous_checksums(self):
        raw = b'./usr/lib/libGLX.so.0.0.0 time=123 size=42 sha256digest=' + b'c'*64 + b'\n'
        name = 'usr/lib/libGLX.so.0.0.0'
        self.assertEqual(kit.file_digests(raw, [name]), {name: 'c'*64})
        for bad in (raw[:-3], raw + raw, raw.replace(b'/lib/', b'/lib32/'),
                    raw.replace(b'sha256digest=', b'other='), raw.replace(b'./usr/', b'/usr/')):
            with self.assertRaises(ValueError):
                kit.file_digests(bad, [name])

    def test_large_driver_takes_a_separate_bound_and_the_frame_kit_stays_small(self):
        signature = base64.b64encode(b'a'*128).decode('ascii')
        line = f'nvidia-utils|329970574|615.71.09-1|extra|{"e"*64}|nvidia-utils-1.pkg.tar.zst|{signature}'
        table = render.package_rows(line, 512 * 1024**2)
        self.assertEqual(table['nvidia-utils'][0]['download'], 329970574)
        with self.assertRaises(ValueError):
            render.resolve(line)
        for bad in (line + '\n' + line, line.replace('extra', 'unverified'), line.replace('329970574', '536870912'),
                    line.replace('nvidia-utils-1.', '../nvidia-utils-1.'), line.replace(signature, 'AAAA')):
            with self.assertRaises(ValueError):
                render.package_rows(bad, 512 * 1024**2)

    def test_existing_medium_is_preserved(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            image = path / 'drivers.iso'
            image.write_bytes(b'keep')
            with self.assertRaises(ValueError):
                kit.prepare(path, path)
            self.assertEqual(image.read_bytes(), b'keep')
