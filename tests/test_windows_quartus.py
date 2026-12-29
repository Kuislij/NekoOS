"""Repeatable checks for #56. No compiler license or board is needed here."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure_quartus as ref

REPORT = ref.ROOT / 'docs/validation/quartus-windows-2026-12-29.json'


class WindowsReference(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(REPORT.read_bytes())

    def test_native_results_are_scoped_to_the_cli(self):
        self.assertEqual(ref.verify(self.data), dict(compiled=['first', 'edit', 'spaces'], refused=['unicode']))
        self.assertEqual(self.data['cases'][-1]['exit_code'], 3)
        for key in ('gui', 'installer', 'hardware'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                ref.verify(dict(self.data, **{key: 'passed'}))
        with self.assertRaises(ValueError):
            ref.verify(dict(self.data, machine_name='private'))

    def test_tool_and_edited_source_identity(self):
        for key, wrong in [('machine', 'x86'), ('signer', 'Unknown'), ('sha256', 'x' * 64)]:
            data = deepcopy(self.data)
            data['tools']['quartus_fit'][key] = wrong
            with self.subTest(key=key), self.assertRaises(ValueError):
                ref.verify(data)
        first, edit, *_ = self.data['cases']
        edit['inputs'] = first['inputs']
        with self.assertRaises(ValueError):
            ref.verify(self.data)

    def test_missing_stage_stale_file_and_invalid_counter(self):
        first, edit, *_ = self.data['cases']
        initial = first['metrics']
        trial = edit['metrics']
        for field, invalid in [('clock_period_ps', 10000), ('unconstrained', 1), ('tns_ps', -1),
                               ('device', 'another'), ('sof_bytes', 0), ('peak_virtual_mb', {}),
                               ('sof_sha256', initial['sof_sha256']), ('slack_ps', {})]:
            edit['metrics'] = dict(trial, **{field: invalid})
            with self.subTest(field=field), self.assertRaises(ValueError):
                ref.verify(self.data)
        edit['metrics'] = trial
        trial['slack_ps'][ref.MODELS[0]]['Hold'] = -1
        with self.assertRaises(ValueError):
            ref.verify(self.data)

    def test_different_error_is_not_a_path_refusal(self):
        raw = b"ERROR: Can't create project: test. Specify a legal project name.\nError (23031): ..."
        self.assertEqual(ref.refusal('unicode', 3, raw), 'project-name-23031')
        for args in [('edit', 3, raw), ('unicode', 1, raw), ('unicode', 3, b'Error (23031): ...'),
                     ('spaces', 3, raw + b'Full Compilation was successful')]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                ref.refusal(*args)
        self.data['cases'][-1]['exit_code'] = 1
        with self.assertRaises(ValueError):
            ref.verify(self.data)


class Timing(unittest.TestCase):
    def test_all_corners_and_constraints_are_required(self):
        analysis = '; ref50 ; Base ; 20.000 ; 50.000 MHz ; example\n' + ''.join(
            f'; {name} ; 0 ; 0 ;\n' for name in ref.CONSTRAINTS)
        summary = ''.join(f"Type : {model} Model {kind} 'ref50'\nSlack : 0.187\nTNS : 0.000\n"
                          for model in ref.MODELS for kind in ref.CHECKS)
        self.assertEqual(ref.timing(summary, analysis)[ref.MODELS[0]]['Hold'], 187)
        for invalid in [summary.replace('0.187', '-0.001', 1), summary.replace('0.000', '-0.100', 1),
                        summary.replace('Setup', 'Hold', 1), summary[summary.index('Slack'):],
                        summary.replace('ref50', 'other', 1)]:
            with self.assertRaises(ValueError):
                ref.timing(invalid, analysis)
        for invalid in [analysis.replace('50.000', '25.000'), analysis.replace('0 ; 0', '0 ; 1', 1),
                        analysis[:analysis.rindex('\n;')], analysis + analysis]:
            with self.assertRaises(ValueError):
                ref.timing(summary, invalid)


@unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'), 'requires Icarus Verilog')
class Signal(unittest.TestCase):
    def test_counter_periods_and_wrong_divider(self):
        with tempfile.TemporaryDirectory() as work:
            for half in (25000, 12500):
                (Path(work) / 'neko_counter.v').write_bytes(ref.design(half)['neko_counter.v'])
                subprocess.run(['iverilog', '-g2012', '-Wall', '-s', 'counter_tb', '-o', 'counter.vvp',
                                'neko_counter.v', ref.SOURCE / 'counter_tb.v'], cwd=work, check=True, timeout=30)
                outcome = subprocess.run(['vvp', 'counter.vvp', f'+half={half}'], cwd=work, check=True,
                                         capture_output=True, text=True, timeout=30)
                self.assertIn(f'NEKO_COUNTER_PASS half={half} cycles={half*8} hz={25000000//half}', outcome.stdout)
            wrong = subprocess.run(['vvp', 'counter.vvp', '+half=25000'], cwd=work,
                                   capture_output=True, text=True, timeout=30)
            self.assertNotEqual(wrong.returncode, 0)
            self.assertIn('Wrong output at cycle 12500', wrong.stdout)


if __name__ == '__main__':
    unittest.main()
