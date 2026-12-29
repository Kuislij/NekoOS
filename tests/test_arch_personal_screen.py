"""The offline personal screen test must never select an existing user disk."""
from contextlib import redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_personal_screen as screen


class PersonalScreen(unittest.TestCase):
    def test_published_cancel_and_resume_match_the_recovery_image(self):
        evidence = ROOT / 'docs/validation'
        report = json.loads((evidence / 'personal-screen-2026-12-29.json').read_bytes())
        recovery = json.loads((evidence / 'personal-lock-2026-12-29.json').read_bytes())
        self.assertEqual(report['result'], 'passed')
        self.assertEqual(report['template'], recovery['template'])
        self.assertEqual((report['role'], report['network'], report['firmware']),
                         ('standard', 'offline', 'uefi'))
        self.assertEqual(report['sequence'], ['ctrl-alt-l', 'prompt', 'cancel', 'blank', 'prompt', 'resume'])
        self.assertEqual(report['unsaved_edit'], 'first unsaved line')
        self.assertEqual(report['saved_after_unlock'], 'second line after unlock')
        self.assertRegex(report['document_sha256'], r'^[0-9a-f]{64}$')
        self.assertIn('tools/arch_personal_screen.py', report['sources'])
        prompt = evidence / 'personal-screen-2026-12-29.png'
        self.assertEqual(hashlib.sha256(prompt.read_bytes()).hexdigest(), report['screenshot'])

    def test_isolated_action_has_no_account_or_profile_switches(self):
        args = screen.personal.parse(['test-lock', '--timeout', '600'])
        self.assertEqual(args.action, 'test-lock')
        self.assertFalse(hasattr(args, 'profile'))
        for option in ('--profile', '--user', '--password'):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                screen.personal.parse(['test-lock', option, 'somebody'])

    def test_waits_for_a_wide_focused_form_not_any_bright_window(self):
        width, height = 1280, 800
        header = b'P6\n1280 800\n255\n'
        black = bytes(3 * width * height)
        self.assertEqual(screen.view(header + black), 'blank')
        self.assertEqual(screen.view(header + black[:-1]), 'other')
        self.assertEqual(screen.view(header + b'\xff' * len(black)), 'other')
        pixels = bytearray(b'\x10\x28\x3c' * (width * height))

        def stripe(y, length, color):
            start = y * width * 3 + 3 * ((width - length) // 2)
            pixels[start:start + length * 3] = color * length

        for y in range(330, 470):
            stripe(y, 740, b'\xff\xff\xff')
        self.assertEqual(screen.view(header + pixels), 'other')
        stripe(390, 180, b'\x27\x72\xe7')
        self.assertEqual(screen.view(header + pixels), 'other')
        stripe(390, 420, b'\x27\x72\xe7')
        self.assertEqual(screen.view(header + pixels), 'prompt')


if __name__ == '__main__':
    unittest.main()
