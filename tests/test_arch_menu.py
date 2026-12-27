"""GRUB selection must move by a visible row, not just change a terminal cursor."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from arch_menu_test import highlight


def frame(*bands):
    body = bytearray(640 * 480 * 3)
    for start, height in bands:
        for y in range(start, start + height):
            begin = (640 * y + 24) * 3
            body[begin:begin + 592 * 3] = b'\xaa' * 592 * 3
    return b'P6\n640 480\n255\n' + body


class SelectionTests(unittest.TestCase):
    def test_selection_tracks_menu_rows(self):
        for y in (74, 90):
            self.assertEqual(highlight(frame((65, 1), (y, 16))), y)

    def test_ambiguous_frames_and_flat_backgrounds(self):
        for image in (frame(), frame((74, 1)), frame((74, 80)), frame((74, 16), (110, 16))):
            self.assertIsNone(highlight(image))

    def test_malformed_screenshot(self):
        for broken in (b'', frame()[:-1], frame().replace(b'P6', b'P5')):
            with self.assertRaises(ValueError):
                highlight(broken)


if __name__ == '__main__':
    unittest.main()
