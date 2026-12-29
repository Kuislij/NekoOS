"""Policy checks with synthetic copies derived from the first two Xfce sessions."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_preview_upgrade as trial
import arch_windows_preview as preview
import windows_preview_upgrade_report as policy


def frame(before, phase=None):
    after = deepcopy(before)
    events = []
    for case, arch, start, end in preview.LAUNCHES.get(phase, []):
        item = after['profiles'][arch]
        item['save'] = preview.save_digest(arch, end)
        events.append(dict(case=case, arch=arch, profile=item['profile'], save=item['save'],
                           before=start, after=end, active_lock=True, private_session=True,
                           binary=item['binary']))
    games = dict(events=events, saves=sorted(x['save'] for x in after['profiles'].values()),
                 shortcut=after['shortcut'], document=after['document'])
    return dict(before=before, after=after, games=games)


class Upgrade(unittest.TestCase):
    def setUp(self):
        old = policy.read(ROOT / 'docs/validation/preview-guest-2026-12-29.json')
        play = old['games']['play']
        initial = dict(document=play['document'], shortcut=play['shortcut'], handlers='a' * 64, folders='b' * 64,
                       package=policy.OLD, profiles={
                           e['arch']: dict(profile=e['profile'], save=e['save'], binary=e['binary'],
                                           permissions=['input-copy', 'private-data', 'private-window'],
                                           denied=['host-admin', 'host-clipboard', 'host-devices',
                                                   'host-displays', 'host-home', 'network']) for e in play['events']})
        changed = dict(initial, package=policy.NEW)
        broken = deepcopy(changed)
        broken['profiles']['x64']['save'] = preview.kit.digest(b'changed on candidate\n')
        resume = frame(changed, 'resume')
        newer = dict(resume['after'], package=policy.OLD)
        probes = dict(baseline=dict(baseline=frame(initial)),
                      interrupted=dict(before=frame(initial), busy=frame(initial, 'busy')),
                      damaged=dict(before=frame(initial), after=frame(broken)),
                      candidate=dict(before=frame(initial), after=frame(changed), resume=resume),
                      restored=dict(restored=frame(newer), again=frame(newer, 'again')))
        self.data = dict(reference=old['reference'], records={}, template={'system': 'c' * 64, 'data': 'd' * 64})
        for i, stage in enumerate(trial.STAGES):
            def stamp(name):
                return preview.kit.digest((name + stage).encode())
            item = dict(boot='bios' if not i else 'uefi', checks=policy.CHECKS[stage].copy(),
                        captures={key: stamp(key) for key in policy.CAPTURES[stage]},
                        observations=deepcopy(probes[stage]), files={key: stamp(key) for key in policy.PAIR},
                        parent=policy.parents(self.data, stage), allocated=dict(system=1024, data=2048),
                        shutdown='interrupted' if stage == 'interrupted' else 'clean')
            if not i:
                item['games'] = dict(play=play)
            self.data['records'][stage] = item
            item['decision'] = policy.decide(self.data, stage)
            self.assertEqual(item['decision'], policy.ACTIONS[i])

    def test_return_requires_the_earlier_system_and_latest_saves(self):
        items = self.data['records']
        before = items['baseline']['files']
        accepted = items['candidate']['files']
        self.assertEqual(policy.parents(self.data, 'restored'), dict(system=before['system'], data=accepted['data']))
        for key, wrong in [('system', accepted['system']), ('data', before['data'])]:
            changed = deepcopy(self.data)
            changed['records']['restored']['parent'][key] = wrong
            with self.assertRaises(RuntimeError):
                policy.decide(changed, 'restored')
        items['candidate']['decision'] = 'reject-save'
        with self.assertRaises(RuntimeError):
            policy.parents(self.data, 'restored')

    def test_changed_save_is_rejected_only_where_expected(self):
        items = self.data['records']
        a, b = [items[k]['observations'] for k in ('damaged', 'candidate')]
        a['after'], b['after'] = b['after'], a['after']
        for key in ('damaged', 'candidate'):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                policy.decide(self.data, key)

    def test_rights_receipt_interruption_and_play_sequence_are_required(self):
        for stage, path, value in [
            ('candidate', ('observations', 'after', 'after', 'profiles', 'x86', 'denied'), []),
            ('candidate', ('observations', 'after', 'before', 'handlers'), '0' * 64),
            ('candidate', ('observations', 'resume', 'games', 'events', 1, 'profile'), '0' * 64),
            ('candidate', ('observations', 'before', 'before', 'package'), policy.NEW),
            ('interrupted', ('shutdown',), 'clean'),
            ('interrupted', ('checks', 4), 'skipped'),
            ('interrupted', ('observations', 'busy', 'games', 'events', 0, 'active_lock'), False),
            ('restored', ('observations', 'again', 'before', 'profiles', 'x64', 'save'), preview.save_digest('x64', '1.2')),
            ('restored', ('observations', 'again', 'before', 'shortcut'), '0' * 64),
            ('restored', ('observations', 'again', 'games', 'events', 0, 'before'), '1.2'),
        ]:
            changed = deepcopy(self.data)
            node = changed['records'][stage]
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            with self.subTest(stage=stage, path=path), self.assertRaises(RuntimeError):
                policy.decide(changed, stage)

    def test_guest_script_syntax(self):
        for name in ('IMPORT_HOME', 'MOUNT_DATA', 'PREPARE', 'DENIALS', 'CONFIRM', 'APPROVE', 'FINISHED', 'BUSY', 'STOP_HOOK',
                     'INTERRUPT', 'DAMAGE', 'RESTORED'):
            with self.subTest(name=name):
                subprocess.run(['bash', '-n'], input=trial.vm.GUEST_HELPERS + preview.ENV + getattr(trial, name),
                               check=True, text=True, timeout=10)


if __name__ == '__main__':
    unittest.main()
