"""Independent event and registry namespace tests."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_collisions as col
import windows_pair_report as report
import arch_windows_pair as experiment

REFERENCE = ROOT / 'docs/validation/collisions-windows-2026-12-29.json'


class Windows(unittest.TestCase):
    def setUp(self):
        self.ref = json.loads(REFERENCE.read_bytes())

    def test_second_run_uses_the_second_windows_reference(self):
        windows = REFERENCE.with_name('collisions-next-windows-2026-12-29.json')
        guest = REFERENCE.with_name('collisions-next-guest-2026-12-29.json')
        self.assertNotEqual(report.read(windows)['documents'], report.read(REFERENCE)['documents'])
        self.assertEqual(report.replay_collisions(windows, guest), dict(observations=10, invocations=9, boots=1))
        with self.assertRaises(ValueError):
            report.replay_collisions(REFERENCE, guest)

    def test_guest_observations_require_real_calls_and_both_negative_controls(self):
        guest = REFERENCE.with_name('collisions-guest-2026-12-29.json')
        self.assertEqual(report.replay_collisions(REFERENCE, guest), dict(observations=10, invocations=9, boots=1))
        record = report.read(guest)
        with tempfile.TemporaryDirectory() as name:
            trial = Path(name) / 'record.json'
            for label, change in (
                ('separation', lambda e: e.update(same_names=False)),
                ('separation', lambda e: e.update(gauge_scale=125)),
                ('separation', lambda e: e.update(events_released=False)),
                ('independent', lambda e: e['rows'][0]['image'].update(sha256=col.APPROVED['Desk.exe'])),
                ('independent', lambda e: e['rows'][0]['inherited'].append(3)),
                ('independent', lambda e: e['rows'][-1]['calls'].pop('SetEvent')),
                ('shared-event', lambda e: e['rows'][-1].update(exit=0)),
                ('shared-key', lambda e: e['rows'][-1]['calls'].update(RegSetValueExW=1)),
                ('editor', lambda e: e['rows'].pop(1)),
                ('step', lambda e: e.update(index=2)),
            ):
                data = copy.deepcopy(record)
                item = next(e for e in data['events']['collisions'] if e.get('group', e['label']) == label)
                change(item)
                trial.write_text(json.dumps(data))
                with self.subTest(case=label), self.assertRaises(ValueError):
                    report.replay_collisions(REFERENCE, trial)

    def test_new_windows_documents_must_match_their_own_events_and_the_pinned_environment(self):
        for collisions in (True, False):
            provider = col if collisions else col.pair
            ref = REFERENCE if collisions else REFERENCE.with_name('pair-windows-2026-12-29.json')
            sample = report.read(ref)
            numbers = [126645, 1556632211]
            sample.update(documents=numbers, steps=provider.expected(numbers))
            with self.subTest(collisions=collisions), tempfile.TemporaryDirectory() as name, \
                    mock.patch.object(provider, 'fixture', return_value=(sample['fixture'], {})):
                root = Path(name)
                (root / 'x64/kit').mkdir(parents=True)
                record = root / 'reference.json'
                record.write_text(json.dumps(sample))
                self.assertEqual(experiment.prepare(ROOT, root, collisions=collisions), ({}, numbers))
                for altered in (dict(sample, documents=[11, 12]), dict(sample, windows='10.0.0'),
                                dict(sample, extra=True)):
                    record.write_text(json.dumps(altered))
                    with self.assertRaises(ValueError):
                        experiment.prepare(ROOT, root, collisions=collisions)

    def test_controls_prove_detection_before_a_shared_signal_or_write(self):
        self.assertEqual(col.check_reference(self.ref, ROOT), self.ref['documents'])
        for index, wrong in ((1, 0), (2, 74), (3, 66), (8, 0), (9, False)):
            data = copy.deepcopy(self.ref)
            data['steps'][index]['exit'] = wrong
            with self.subTest(index=index), self.assertRaises(ValueError):
                col.check_reference(data, ROOT)

    def test_same_name_in_windows_was_only_the_negative_control(self):
        self.ref['independent'] = 'same-names'
        with self.assertRaises(ValueError):
            col.check_reference(self.ref, ROOT)

    def test_reject_crossed_sources_and_unreviewed_bytes(self):
        data = copy.deepcopy(self.ref)
        data['fixture']['sources']['gauge/gauge.c'] = 'a' * 64
        with self.assertRaises(ValueError):
            col.check_reference(data, ROOT)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'manifest.json').write_text(json.dumps(self.ref['fixture']))
            (path / 'x64/kit').mkdir(parents=True)
            for program in col.APPROVED:
                (path / 'x64/kit' / program).write_bytes(b'changed')
            with self.assertRaises(ValueError):
                col.fixture(path, ROOT)


if __name__ == '__main__':
    unittest.main()
