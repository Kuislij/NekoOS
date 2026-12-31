"""Read-only replay of real PE tests from two isolated Wine builds."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_xaudio_test as experiment
import arch_xaudio_vm as sound
from arch_report import replay_bytes


class XAudioVM(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/xaudio-guest-2026-12-31.json').read_bytes()
        cls.data = json.loads(cls.raw)

    def test_reference_scopes(self):
        with patch.object(sound.vm, 'Guest', side_effect=AssertionError('unexpected boot')):
            summary = replay_bytes(self.raw, experiment.validate)
        self.assertEqual((summary['boots'], summary['probes']), (2, 8))
        self.assertFalse(summary['physical_audio'])
        self.assertFalse(self.data['windows_no_device'])
        for arch in ('x86', 'x64'):
            output, denied = 'output-' + arch, 'muted-' + arch
            control, patched = (self.data['runs'][key] for key in ('control', 'neko'))
            self.assertEqual(control[output], patched[output])
            self.assertEqual(patched[output], experiment.reference()[arch])
            self.assertEqual(control[denied]['exit'], 12)
            self.assertEqual(patched[denied]['exit'], 0)
            self.assertEqual(control[denied]['lines'][0], patched[denied]['lines'][0])
            self.assertEqual(patched[denied]['lines'][2], 'try=2 master=80070490 assigned=0')

    def test_detect_regression_or_missing_retry(self):
        for arch in ('x86', 'x64'):
            for mode in ('regression', 'skipped', 'capture', 'no-baseline', 'input', 'device', 'binary'):
                record = copy.deepcopy(self.data)
                runs = record['runs']
                key = 'muted-' + arch
                if mode == 'regression':
                    runs['neko'][key] = runs['control'][key]
                elif mode == 'skipped':
                    runs['neko'][key]['lines'].pop()
                elif mode == 'capture':
                    record['capture'] = 0
                elif mode == 'no-baseline':
                    runs.pop('control')
                elif mode == 'input':
                    runs['neko']['reserve']['sources'].append('microphone')
                elif mode == 'device':
                    runs['control']['output-' + arch]['lines'][2] = 'stream=00000000 queued=1 frames=4700'
                else:
                    runs['neko'][key]['sha256'] = '0' * 64
                with self.subTest(arch=arch, mode=mode), self.assertRaises(ValueError):
                    replay_bytes(json.dumps(record).encode(), experiment.validate)

    def test_media_after_explicit_boot_disk(self):
        base = ['qemu', '-drive', 'file=base,format=qcow2,if=virtio']
        with patch.object(sound.vm, 'qemu_command', return_value=base) as command:
            cmd = sound.command(Path('base'), Path('socket'), ('trust', 'packages', 'modules'), '1' * 32)
        self.assertTrue(command.call_args.kwargs['offline'])
        drives = [cmd[k+1] for k, opt in enumerate(cmd) if opt == '-drive']
        self.assertEqual(len(drives), 4)
        self.assertTrue(all('if=none' in value for value in drives))
        self.assertTrue(all('readonly=on' in value for value in drives[1:]))
        self.assertIn('virtio-blk-pci,drive=systemdisk,bootindex=1', cmd)
        self.assertIn('virtio-blk-pci,drive=medium2,serial=NEKOXAUDIO', cmd)
        self.assertEqual(len([s for s in cmd if s.startswith('hda-output,')]), 2)
        self.assertFalse(any('duplex' in s or 'pulse' in s for s in cmd))


if __name__ == '__main__':
    unittest.main()
