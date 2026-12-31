"""Negative controls for the same rendering scene across a removable QA package layer."""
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
import arch_render_test as test
import arch_render_kit as kit
import arch_render_report as report


def example():
    return dict(status='passed', api='opengl', bits=64, sdl=3004016, video='x11',
                renderer='llvmpipe (LLVM 22.1.8, 128 bits)', version='4.6 (Compatibility Profile) Mesa 26.2.3-arch1.1',
                mode='software', pci=None, driver=None, engine_ns=0, input='keyboard', vsync=0,
                first_us=145020, before=[448, 252], after=[576, 324], points=27, warmup=30,
                frame_ns=[5000000]*120, wall_ns=600000000, cpu_us=900000, cpu_percent=150.0,
                p50_ns=5000000, p95_ns=5000000, max_ns=5000000, **{'class': 'cpu'})


class RendererControls(unittest.TestCase):
    def test_signed_cache_names_take_no_shortcuts_on_failure(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            pkg = folder / 'packages'
            pkg.mkdir()
            filename = 'lib32-example-1:2.3-1-x86_64.pkg.tar.zst'
            archive = pkg / filename
            short = pkg / 'lib32-example'
            original = b'Arch archive bytes'
            stamp = sha256(original).hexdigest()
            archive.write_bytes(original)

            def cached():
                return kit.cached_archive(folder, short.name, filename)

            kit.stage(folder / 'ok', [], stamp, len(original), cached())
            self.assertEqual((folder / 'ok').read_bytes(), original)
            short.write_bytes(b'wrong')
            self.assertEqual(cached(), short)
            with self.assertRaises(RuntimeError):
                kit.stage(folder / 'must-fail', [], stamp, len(original), cached())
            self.assertFalse((folder / 'must-fail').exists())
            short.unlink()
            short.symlink_to(folder / 'missing')
            with self.assertRaises((ValueError, RuntimeError)):
                kit.stage(folder / 'bad-link', [], stamp, len(original), cached())
            for key, path in (('..', filename), (short.name, '../' + filename),
                              (short.name, 'other-' + filename)):
                with self.assertRaises(ValueError):
                    kit.cached_archive(folder, key, path)

    def test_external_monitor_does_not_read_a_nonexistent_qmp_surface(self):
        from unittest.mock import Mock
        guest = Mock(deadline=float('inf'))
        expected = ((1280, 800), 416, 274)
        with patch.object(test, 'frame', return_value=expected) as check:
            self.assertEqual(test.visible(guest, None, lambda: b'private-display'), expected)
            check.assert_called_once_with(b'private-display')
        guest.qmp.execute.assert_not_called()

    def test_replay_the_four_boot_rendering_record_and_its_screens(self):
        folder = ROOT / 'docs/validation'
        data = json.loads((folder / 'render-2026-12-30.json').read_bytes())
        self.assertEqual(report.validate(data), dict(result='passed', boots=4, software_scenes=10,
                         timed_frames=1200, presented_pixels=36, packages=64, restored=True,
                         physical=False, gpu_verified=False))
        screens = data['boots'][1]['screens']
        for name in ('opengl64', 'vulkan32', 'results'):
            png = (folder / f'render-{name}-2026-12-30.png').read_bytes()
            self.assertEqual(screens[name], sha256(png).hexdigest())
            self.assertEqual([int.from_bytes(png[i:i + 4], 'big') for i in (16, 20)], [1280, 800])
        for change in (lambda d: d['boots'].pop(), lambda d: d['boots'].reverse(),
                       lambda d: d['boots'][3].update(boot_id=d['boots'][0]['boot_id']),
                       lambda d: d['boots'][1]['scanout'].update(vulkan32=0),
                       lambda d: d['boots'][1]['screens'].update(vulkan32=screens['opengl64']),
                       lambda d: d['boots'][2].update(firmware='bios'),
                       lambda d: d['boots'][2].update(before=d['boots'][0]['before']),
                       lambda d: d['boots'][3].update(marker='0'*64),
                       lambda d: d['boots'][3].update(after=d['boots'][2]['after']),
                       lambda d: d['boots'][2]['measurement']['system']['packages'].pop('lib32-sdl3'),
                       lambda d: d['boots'][1]['measurement']['cases'][1].update(mode='observed'),
                       lambda d: d['kit']['plan']['packages']['lib32-sdl3'].update(version='other'),
                       lambda d: d.update(kit_after='f'*64), lambda d: d.update(preserved='f'*64),
                       lambda d: d['platform'].update(physical=True)):
            wrong = deepcopy(data)
            change(wrong)
            with self.assertRaises(ValueError):
                report.validate(wrong)

    def test_trial_boots_the_explicit_system_disk_before_the_read_only_kit(self):
        primary = ['-drive', 'file=/test,,dir/t.qcow2,format=qcow2,if=virtio']
        kit_path = Path('/test,dir/render.iso')
        cmd = test.attach_kit(primary, kit_path)
        self.assertEqual(primary[1], 'file=/test,,dir/t.qcow2,format=qcow2,if=virtio')
        self.assertEqual(cmd, ['-drive', 'file=/test,,dir/t.qcow2,format=qcow2,if=none,id=renderbase',
                               '-device', 'virtio-blk-pci,drive=renderbase,bootindex=1',
                               '-drive', 'if=none,id=library,readonly=on,format=raw,file=/test,,dir/render.iso',
                               '-device', 'virtio-blk-pci,drive=library,serial=NEKORENDER'])
        for invalid in (primary * 2, ['-drive', 'format=raw,if=virtio'], cmd):
            with self.assertRaises(ValueError):
                test.attach_kit(invalid, kit_path)

    def test_require_the_actual_complete_frame_sequence_and_external_input(self):
        row = example()
        report.check_case(row, 64, 'opengl', True)
        for change in (dict(status='unavailable'), dict(driver='nvidia'), dict(pci='10de:25a2'),
                       dict(mode='observed'), dict(renderer='GeForce'), dict(bits=32), dict(api='vulkan'),
                       dict(points=26), dict(warmup=29), dict(before=[576, 324]), dict(after=[448, 252]),
                       dict(input='synthetic'), dict(input='pointer'), dict(wall_ns=599999999),
                       dict(frame_ns=row['frame_ns'][:-1]), dict(frame_ns=[True]*120),
                       dict(cpu_percent=100.0), dict(cpu_us=1), dict(first_us=False), dict(p50_ns=True),
                       dict(p95_ns=1000000), dict(max_ns=6000000), dict(physical=True)):
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                report.check_case(dict(row, **change), 64, 'opengl', True)

    def test_negative_control_cannot_pass_by_relabelling_the_64_bit_program(self):
        system = dict(environment='kvm')
        rows = [dict(example(), input='synthetic'),
                dict(status='unavailable', reason='window', bits=64, api='vulkan')]
        for api in ('opengl', 'vulkan'):
            rows.append(dict(status='unavailable', reason='loader32', bits=32, api=api))
        d = dict(schema=1, interactive=False, physical_verified=False, system=system, cases=rows)
        self.assertEqual(report.check_measurement(d, system, False, False), 1)
        for change in (lambda r: r['cases'].pop(), lambda r: r.update(physical_verified=True),
                       lambda r: r['cases'][2].update(bits=64), lambda r: r['cases'][3].update(status='passed'),
                       lambda r: r['cases'].reverse(), lambda r: r['system'].update(environment='none')):
            wrong = deepcopy(d)
            change(wrong)
            with self.assertRaises(ValueError):
                report.check_measurement(wrong, system, False, False)

    def test_external_pixels_match_at_a_nonzero_offset(self):
        width, height = 800, 600
        raw = bytearray(width*height*3)
        origin = 124, 160

        def offset(x, y):
            return ((origin[1] + y)*width + origin[0] + x)*3
        start = offset(20, 232)
        for dy in range(8):
            i = start + width*3*dy
            raw[i:i+len(test.STRIPE)] = test.STRIPE
        for x, y, color in test.POINTS:
            i = offset(x*4+2, y*4+2)
            raw[i:i+3] = color
        header = b'P6\n800 600\n255\n'
        self.assertEqual(test.frame(header + raw), ((800, 600), *origin))
        i = offset(34*4+2, 39*4+2)
        raw[i] ^= 0xff
        self.assertIsNone(test.frame(header + raw))
        with self.assertRaises(ValueError):
            test.frame(header + raw[:-1])

    def test_kit_has_no_destination_arguments_and_never_uses_an_existing_directory(self):
        with tempfile.TemporaryDirectory() as name, patch.object(kit, 'compile_helper') as compiler:
            path = Path(name)
            item = path / 'render.iso'
            item.write_bytes(b'keep')
            with self.assertRaises(ValueError):
                kit.prepare(path, path)
            compiler.assert_not_called()
            self.assertEqual(item.read_bytes(), b'keep')
        with self.assertRaises(ValueError):
            kit.verify_plan(dict(repos={'multilib': kit.MULTILIB}))
        with self.assertRaises(ValueError):
            kit.resolve('../package|12|1|multilib|' + '0'*64 + '|../package-1.pkg.tar.zst|AAAA')
        with self.assertRaises(ValueError):
            test.isolated('not-a-guest')
        token = '0' * 32
        script = test.isolated(token)
        for marker in ('NekoRenderQA', '/dev/vda3', '/sys/class/net', token, 'systemd-detect-virt'):
            self.assertIn(marker, script)
