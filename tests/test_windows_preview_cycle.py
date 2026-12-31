"""Synthetic mutations of previously verified records. No packages or guests."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_preview_local as samples
import arch_windows_preview as preview
import windows_preview_report as report


class PreviewPanelWait(unittest.TestCase):
    def test_title_changes_once_between_observations(self):
        # The panel may finish between two calls to wmctrl in a single poll.
        # Alternate the title only on the last poll and keep every later observation stable.
        function = 'wait_panel()' + preview.ENV.split('wait_panel()', 1)[1].split('open_panel()', 1)[0]
        script = function + r"""
panel='Программы Windows'
sleep() { :; }
tail() { :; }
focus_title() { test "$1" = "$panel — включено"; }
wmctrl() {
    local state='проверка'
    if (( attempts >= 6 )); then
        if test -f observed; then state="$status"; fi
        : > observed
    fi
    printf '0x123 0 nekoos %s — %s\n' "$panel" "$state"
}
wait_panel включено
"""
        for label, expected in (('включено', 0), ('ошибка проверки', 1), ('отключено', 1)):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as work:
                result = subprocess.run(['bash', '-euo', 'pipefail', '-c', f'status="{label}"\n' + script],
                                        cwd=work, capture_output=True, timeout=4)
                self.assertEqual(result.returncode, expected, result.stderr)


class PreviewCycle(unittest.TestCase):
    def setUp(self):
        self.pilot = report.read(ROOT / 'docs/validation/preview-guest-2026-12-29.json')

    def test_require_the_second_cycle_even_without_programs(self):
        data = self.pilot
        del data['games'], data['reference']
        data['schema'] = 2
        data['checks'] = ['desktop-bios', 'media', 'denials', 'low-space', 'cancel', 'confirm', 'install',
                          'associate', 'profiles', 'desktop-uefi', 'reopen', 'user-choice', 'remove',
                          'user-restored', 'reinstall', 'second-remove', 'services']
        keep = ('cancel', 'confirm', 'install', 'reopen')
        data['captures'] = {name: data['captures'][name] for name in keep}
        data['captures']['reinstall'] = '0' * 64
        self.assertEqual(report.summary(data)['checked'], 17)
        for label in ('low-space', 'reinstall', 'second-remove', 'services'):
            incomplete = deepcopy(data)
            incomplete['checks'].remove(label)
            with self.subTest(missing=label), self.assertRaises(RuntimeError):
                report.summary(incomplete)
        with self.assertRaises(RuntimeError):
            report.summary(dict(data, schema=True))

    def test_require_the_same_profiles_and_the_new_progress(self):
        data = self.pilot
        data['schema'] = 2
        games = data['games']
        again = deepcopy(games['resume'])
        again['events'] = again['events'][1:]
        for item, case, start, end in zip(again['events'], ('again', 'archive-again'),
                                          ('2.2', '2.3'), ('2.1', '2.2'), strict=True):
            slot = f"Lantern 1.0\n{preview.game.SEASONS[item['arch']]}\n{end.replace('.', ' ')}\n"
            item.update(case=case, before=start, after=end, save=preview.kit.digest(slot.encode()))
        again['saves'] = sorted(item['save'] for item in again['events'])
        games.update(again=again, final=dict(again, events=[]))
        preview.verify_games(data)
        for path, replacement in (
            (('again', 'events', 0, 'active_lock'), 1),
            (('again', 'events', 1, 'profile'), '0' * 64),
            (('again', 'events', 0, 'before'), '1.0'),
            (('final', 'saves'), games['resume']['saves']),
            (('final', 'shortcut'), '0' * 64),
        ):
            changed = deepcopy(data)
            node = changed['games']
            for name in path[:-1]:
                node = node[name]
            node[path[-1]] = replacement
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                preview.verify_games(changed)

    def test_packaged_observer_cannot_accept_unmodified_qa_evidence(self):
        old = json.loads((ROOT / 'docs/validation/local-guest-2026-12-29.json').read_bytes())
        samples.local.verify_events(old)
        with self.assertRaises(RuntimeError):
            samples.local.verify_events(old, packaged=True)
        for event, total in zip(old['events'], (6, 4), strict=True):
            event['display'] = [f':{i + 200}' for i in range(total)]
        samples.local.verify_events(old, packaged=True)
        for screens in ([], [':104'] * 6, [':200'] * 5, [':300'] * 6):
            old['events'][0]['display'] = screens
            with self.subTest(screens=screens), self.assertRaises(RuntimeError):
                samples.local.verify_events(old, packaged=True)


if __name__ == '__main__':
    unittest.main()
