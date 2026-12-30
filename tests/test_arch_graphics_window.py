"""Headless reproduction of the first-login notification covering the settings button."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

LIB = Path(__file__).resolve().parents[1] / 'arch/airootfs/usr/local/lib/nekoos/graphics'


class GraphicsWindow(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'linux', 'Requires X11 and GTK')
    def test_manual_launch_dismisses_card_and_reuses_the_selected_page(self):
        for exe in ('xdotool', 'dbus-run-session', 'xvfb-run', 'Xvfb', 'xauth'):
            if not shutil.which(exe):
                self.skipTest(f'{exe} not installed')
        gtk = subprocess.run([sys.executable, '-IBc', 'import gi; gi.require_version("Gtk","3.0")'],
                             capture_output=True, timeout=5)
        if gtk.returncode:
            self.skipTest('GTK 3 Python bindings not installed')
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for name in ('window.py', 'diagnostics.py', 'frames.py', 'video.py', 'catalog.json', 'renderer.py'):
                shutil.copyfile(LIB / name, folder / name)
            probe = folder / 'probe'
            probe.write_text('#!/bin/sh\n'
                             "printf 'system\\t7.2.7-arch1-1\\tbios\\tna\\tfalse\\t-\\ttrue\\n'\n"
                             "printf 'card\\t15ad:0405\\tvmware\\tvirtual\\tTest\\tvmwgfx\\tvmwgfx\\tyes\\n'\n")
            probe.chmod(0o700)
            env = dict(PATH=os.environ['PATH'], LC_ALL='C.UTF-8', HOME=work, XDG_RUNTIME_DIR=work,
                       GDK_BACKEND='x11', LIBGL_ALWAYS_SOFTWARE='1', NO_AT_BRIDGE='1', PYTHON=sys.executable)
            script = r'''set -eu
"$PYTHON" -IB window.py --welcome &
app=$!
trap 'kill "$app" 2>/dev/null || true' EXIT
timeout 15 xdotool search --onlyvisible --sync --name '^Видеоадаптеры NekoOS$'
timeout 7 "$PYTHON" -IB window.py
id=$(timeout 10 xdotool search --onlyvisible --sync --name '^Графика NekoOS$')
test -n "$id"
if xdotool search --onlyvisible --name '^Видеоадаптеры NekoOS$'; then exit 1; fi
xdotool windowfocus "$id"
xdotool key ctrl+2
timeout 5 xdotool search --onlyvisible --sync --name '^Графика NekoOS — Драйверы$'
timeout 7 "$PYTHON" -IB window.py
timeout 7 "$PYTHON" -IB window.py --welcome
test "$(xdotool search --onlyvisible --name '^Графика NekoOS.*$')" = "$id"
test "$(xdotool search --onlyvisible --name '^Графика NekoOS — Драйверы$')" = "$id"
if xdotool search --onlyvisible --name '^Видеоадаптеры NekoOS$'; then exit 1; fi
xdotool windowfocus "$id"
xdotool key ctrl+3
timeout 5 xdotool search --onlyvisible --sync --name '^Графика NekoOS — Кадры$'
test "$(xdotool search --onlyvisible --name '^Графика NekoOS.*$')" = "$id"
xdotool key ctrl+4
timeout 5 xdotool search --onlyvisible --sync --name '^Графика NekoOS — Видео$'
test "$(xdotool search --onlyvisible --name '^Графика NekoOS.*$')" = "$id"
xdotool key ctrl+1
timeout 5 xdotool search --onlyvisible --sync --name '^Графика NekoOS$'
xdotool key Escape
wait "$app"
trap - EXIT
'''
            run = subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 800x600x24 -nolisten tcp',
                                  'dbus-run-session', '--', 'bash', '-c', script],
                                 cwd=work, env=env, capture_output=True, timeout=60, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            self.assertNotIn('Traceback', run.stderr)
