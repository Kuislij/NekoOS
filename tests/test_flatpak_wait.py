"""Replay a long running transfer, a vanished window and an unrelated program."""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_flatpak_test as provider


class WaitingForSources(unittest.TestCase):
    def simulate(self, pending, done):
        script = 'set -euo pipefail\n' + provider.COMMON + r'''
elapsed=0
sleep() { elapsed=$((elapsed + $1)); SECONDS=$elapsed; }
focus_title() { test "$1" = 'Mousepad — Источники NekoOS' || exit 9; }
xdotool() {
    if [[ "$*" != 'mousemove 350 350' && "$*" != 'mousemove 350 351' ]]; then exit 10; fi
    printf 'MOVED %s\n' "$elapsed"
}
wmctrl() {
    local title
    if ((elapsed < 1382)); then title="$PENDING"; else title="$DONE"; fi
    printf '0x1  0 nekoos %s\n' "$title"
}
await_sources Mousepad
'''
        return subprocess.run(['bash', '-c', script], text=True, capture_output=True, timeout=10,
                              env={'PENDING': pending, 'DONE': done, 'LC_ALL': 'C.UTF-8',
                                   'HOME': '/nonexistent', 'XDG_RUNTIME_DIR': '/nonexistent'})

    def test_slow_runtime_can_finish_within_vm_deadline(self):
        title = 'Mousepad — Источники NekoOS'
        r = self.simulate('Применяю проверенный план… — ' + title, title)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r'NEKO_SOURCE_WAIT Mousepad 60[0-2]')
        self.assertIn('NEKO_SOURCE_READY Mousepad 138', r.stdout)
        self.assertEqual(r.stdout.count('MOVED '), 23)

    def test_disappearance_or_a_different_app_does_not_count_as_completion(self):
        for current in ('', 'Ristretto — Источники NekoOS', 'Mousepad — Приложения NekoOS'):
            result = self.simulate(current, 'Mousepad — Источники NekoOS')
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, '')
            self.assertIn('NEKO_SOURCE_WAIT Mousepad', result.stdout)
            self.assertNotIn('NEKO_SOURCE_READY', result.stdout)
            self.assertNotIn('MOVED ', result.stdout)
