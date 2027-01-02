"""The Venus window trial is opt-in. Saved reports are just data, never renderer launch requests."""
from copy import deepcopy
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from arch_report import replay_bytes
import arch_venus_build as build
import arch_venus_window as trial
import arch_venus_window_report as report

EVIDENCE = ROOT / 'docs/validation'


class PrivateRenderer(unittest.TestCase):
    def test_locked_sources(self):
        for name, digest in build.PINS.items():
            self.assertEqual(sha256((ROOT / build.FIXTURES / name).read_bytes()).hexdigest(), digest)
        inputs = json.loads((ROOT / build.FIXTURES / build.LOCK).read_bytes())
        self.assertEqual(sum(r['bytes'] for r in inputs), build.BUILD['size'])
        self.assertEqual(len(set(Path(r['path']).name for r in inputs)), build.BUILD['files'])
        for row in inputs:
            self.assertRegex(row['path'], r'^pool/(main|universe)/[\w+.-]+/[\w+.-]+/[\w+.-]+$')
            self.assertNotIn('..', row['path'])
            self.assertRegex(row['sha256'], '^[a-f0-9]{64}$')

    def test_builder_never_opens_graphics_or_network(self):
        cmd = build.command(Path('/test/inputs'), Path('/test/output'))
        for flag in ('--unshare-all', '--clearenv', '--new-session', '--die-with-parent'):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index('/test/inputs')-1], '--ro-bind')
        self.assertEqual(cmd[cmd.index('/test/output')-1], '--bind')
        self.assertEqual(cmd.count('--bind'), 1)
        for flag in ('--share-net', '/dev/dxg', '/dev/kvm', '--dev-bind', '/home', '/mnt', '/root'):
            self.assertNotIn(flag, cmd)

    def test_unknown_renderer_is_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'server'
            path.write_bytes(b'wrong')
            path.chmod(0o700)
            with self.assertRaises(ValueError):
                build.verify(path)
            alias = path.with_suffix('.alias')
            alias.symlink_to(path)
            with self.assertRaises(RuntimeError):
                build.verify(alias)

    def test_only_the_temporary_server_receives_staging(self):
        with tempfile.TemporaryDirectory() as name, patch.object(trial.vm, 'acceleration',
                return_value=['-accel', 'kvm', '-cpu', 'host']):
            base = Path(name).resolve()
            work = base / 'build/arch/qa/vm'
            work.mkdir(parents=True)
            system = base / 'out/arch/images/system-template.img'
            system.parent.mkdir(parents=True)
            disk, sk = work / 'test.qcow2', work / 'q.sock'
            for path in (system, disk):
                path.write_bytes(b'QA')
            screen = SimpleNamespace(client=lambda: ['--setenv', 'DISPLAY', ':99'])
            for i, mode in enumerate(report.MODES['window']):
                with patch.object(trial.vg, 'ROOT', base), patch.object(build, 'verify') as checked:
                    args = list(map(str, trial.command(screen, mode, disk, system, sk, f'{i:032x}',
                                    None, observer=base / 'qa', tracer=base / 'strace')))
                checked.assert_called_once_with(work.parent / 'virgl_render_server')
                self.assertEqual(args[args.index('-nic')+1], 'none')
                self.assertEqual(args[args.index(str(system))-1], '--ro-bind')
                pos = args.index(str(trial.upstream.SERVER))
                self.assertEqual(args[pos-2:pos], ['--ro-bind', str(work.parent / 'virgl_render_server')])
                self.assertEqual('NEKO_VKR_STAGING' in args, mode != 'disabled')
                self.assertIn('--clearenv', args)
                self.assertIn('--unshare-all', args)
                self.assertIn('llvmpipe', args)
                if mode != 'disabled':
                    self.assertEqual(args[args.index('NEKO_VKR_STAGING')+1], mode)
            with self.assertRaises(ValueError):
                report.backend('default')

    def test_only_server_metrics_are_accepted(self):
        sample = (b'NEKO stage selective gpu=10de:25a2 submits=314 up=420000 down=320000 '
                  b'skip=100000 up_ns=730000 down_ns=11000')
        self.assertEqual(trial.totals(sample), [])
        [info] = trial.totals(b'virgl_render_server[45]: vkr: ' + sample + b'\n')
        report.transport(info, 'nvidia', 'selective', False)
        for change in (dict(gpu='8086:9a68'), dict(up_ns=True), dict(skip=0), dict(submits=0)):
            with self.assertRaises(ValueError):
                report.transport(dict(info, **change), 'nvidia', 'selective', False)


class WindowReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = {kind: (EVIDENCE / f'venus-{kind}-2027-01-02.json').read_bytes() for kind in report.MODES}
        cls.data = {kind: json.loads(raw) for kind, raw in cls.raw.items()}

    def test_replay_does_not_run_tools(self):
        with patch.object(trial.vg.sp, 'Popen', side_effect=AssertionError('unexpected process')):
            for kind, raw in self.raw.items():
                summary = replay_bytes(raw, partial(report.validate, kind=kind))
                self.assertFalse(summary['physical_linux'])
                self.assertEqual(summary['environment'], 'kvm-wsl2')
                self.assertEqual(summary['boots'], 3 if kind == 'window' else 1)
                self.assertEqual(summary['fresh_frames'], 960 if kind == 'window' else 600)
                self.assertEqual(len(summary['results']), 8 if kind == 'window' else 2)

    def test_evidence_tracks_only_the_quiet_renderer_not_the_desktop(self):
        changes = (
            lambda d: d['profile'].update(physical_linux=True),
            lambda d: d['boots'][0]['runs'][0].update(allocation_failures=0),
            lambda d: d['boots'][0].update(kit=None),
            lambda d: d['boots'][1].update(boot_id=d['boots'][0]['boot_id']),
            lambda d: d['boots'][1].update(exit_code=False),
            lambda d: d['boots'][1]['selectors'].update(GALLIUM_DRIVER='d3d12'),
            lambda d: d['boots'][1]['tools'].update(server='0'*64),
            lambda d: d['kit']['build'].update(sha256='0'*64),
            lambda d: d['kit'].update(helper='0'*64),
            lambda d: d['kit']['plan']['packages'].pop('lib32-vulkan-virtio'),
            lambda d: d['boots'][2]['runs'].pop(),
            lambda d: d['boots'][2]['runs'][0]['activity'][0].update(submit=1),
            lambda d: d['boots'][2]['runs'][0]['activity'][1].update(submit=0),
            lambda d: d['boots'][2]['runs'][0]['activity'][1].update(hardware_queue=301),
            lambda d: d['boots'][2]['runs'][2]['activity'][2].update(hardware_queue=1),
            lambda d: d['boots'][2]['runs'][0]['transport'].update(mode='roundtrip'),
            lambda d: d['boots'][2]['runs'][0]['process'].update(render='/dev/dri/card0'),
            lambda d: d['boots'][2]['runs'][1]['process'].update(uid=0),
            lambda d: d['boots'][2]['runs'][1]['process'].update(owner='WM_PID'),
            lambda d: d['boots'][2]['runs'][1]['process'].update(libraries=['/usr/lib/libvulkan_lvp.so']),
            lambda d: d['boots'][2]['runs'][1]['env'].update(MESA_VK_DEVICE_SELECT='10de:25a2!'),
            lambda d: d['boots'][2]['runs'][0].update(output=d['boots'][1]['runs'][0]['output']),
            lambda d: d['boots'][2]['runs'][1].update(output=d['boots'][2]['runs'][1]['output'].replace(
                    '\tkeyboard\t', '\tpointer\t')),
        )
        for i, change in enumerate(changes):
            data = deepcopy(self.data['window'])
            change(data)
            with self.subTest(case=i), self.assertRaises(ValueError):
                report.validate(data, 'window')

    def test_no_credit_for_static_window_or_screen_with_only_the_clock_changing(self):
        for mode in ('same', 'empty', 'tiny', 'replay'):
            data = deepcopy(self.data['cube'])
            frames = data['boots'][0]['runs'][0]['display']
            if mode == 'same':
                frames[1]['grid'] = frames[0]['grid']
            elif mode == 'empty':
                frames[1]['grid'] = '0'*5600
            elif mode == 'tiny':
                frames[1]['grid'] = 'f'*16 + frames[0]['grid'][16:]
            else:
                frames[2]['sha256'] = frames[1]['sha256']
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                report.validate(data, 'cube')

    def capture(self, name, capture):
        raw = (EVIDENCE / name).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), capture['sha256'])
        # windows_wind_pixels.png writes a single unfiltered RGB8 data chunk.
        self.assertEqual(struct.unpack('>II', raw[16:24]), (1280, 800))
        self.assertEqual(raw[37:41], b'IDAT')
        rows = zlib.decompress(raw[41:-16])
        self.assertEqual(len(rows), 3841*800)
        self.assertEqual(set(rows[::3841]), {0})
        return b''.join(rows[i+1:i+3841] for i in range(0, len(rows), 3841))

    def test_interactive_scene_has_all_nine_points_in_the_active_window(self):
        item, = (r for r in self.data['window']['boots'][-1]['runs'] if r['target'] == 'nvidia' and r['bits'] == 64)
        raw = self.capture('venus-window-2027-01-02.png', item['display'])
        ppm = b'P6\n1280 800\n255\n' + raw
        area, x, y = trial.render.frame(ppm)
        self.assertEqual((area, x, y), ((1280, 800), item['process']['x'], item['process']['y']))
        self.assertIsNone(trial.render.frame(ppm.replace(trial.render.STRIPE, b'\0'*len(trial.render.STRIPE))))

    def test_capture_is_from_the_measured_window(self):
        for target in report.TARGETS:
            item, = (r for r in self.data['cube']['boots'][0]['runs'] if r['target'] == target)
            capture = item['display'][0]
            rgb = self.capture(f'venus-cube-{target}-2027-01-02.png', capture)
            self.assertEqual(report.cube_grid(rgb, item['process']['x'], item['process']['y']), capture['grid'])
