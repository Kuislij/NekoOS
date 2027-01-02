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
xdotool key ctrl+k
check=$(timeout 7 xdotool search --onlyvisible --sync --name '^Видеокарта окна$')
xdotool windowfocus "$check"
xdotool key ctrl+Return
xdotool key ctrl+Return
xdotool key Escape
timeout 7 "$PYTHON" -IB window.py --game 620
game=$(timeout 7 xdotool search --onlyvisible --sync --name '^Видеокарта игры$')
timeout 7 "$PYTHON" -IB window.py --game 620
test "$(xdotool search --onlyvisible --name '^Видеокарта игры$')" = "$game"
xdotool windowfocus "$game"
xdotool key Escape
xdotool windowfocus "$id"
xdotool key ctrl+4
timeout 5 xdotool search --onlyvisible --sync --name '^Графика NekoOS — Видео$'
test "$(xdotool search --onlyvisible --name '^Графика NekoOS.*$')" = "$id"
xdotool key ctrl+1
timeout 5 xdotool search --onlyvisible --sync --name '^Графика NekoOS$'
xdotool key Escape
wait "$app"
trap - EXIT
"$PYTHON" -IB - <<'PY'
import sys
import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gtk, Gdk, GLib, Pango
sys.path.insert(0, '.')
import window
window.Gtk, window.Gdk, window.Pango = Gtk, Gdk, Pango
# A driver for just one card is not a plan for the whole machine.
def labels(node):
    if isinstance(node, Gtk.Label):
        yield node.get_text()
    if isinstance(node, Gtk.Container):
        for child in node.get_children():
            yield from labels(child)

group = [dict(pci='10de:1b80', model='GTX 1080', branch='580'),
         dict(pci='10de:25a2', model='RTX 3050', branch='615')]
view = window.plans(dict(snapshot='2026/09/29', free=2**32, reasons=['branch-conflict'], cards=group, options=[]))
rows = list(labels(view))
assert any('нет общего драйвера' in row for row in rows), rows
for card in group:
    assert sum(card['pci'] in row and card['model'] in row and card['branch'] in row for row in rows) == 1, rows
assert any('32 и 64' in row for row in rows)
view.destroy()
# A healthy PRIME result must not hide a software-only ordinary application.
from copy import deepcopy
from unittest.mock import Mock
import json
page = window.ScenePage(Mock(alive=True), offer_prime=True)
system = dict(environment='none', complete=True, nvidia_module='615.71.09',
              packages={'nvidia-utils': '615.71.09-1', 'lib32-nvidia-utils': '615.71.09-1',
                        'nvidia-prime': '1.0-6'},
              cards=[dict(pci='8086:9a68', driver='i915', branch='intel'),
                     dict(pci='10de:25a2', driver='nvidia', branch='615')],
              outputs=dict(complete=True, ports=[dict(pci='8086:9a68', driver='i915', kind='panel', state='active')]))
auto = dict(system=system, cases=[
    dict(bits=bits, api=api, mode='observed', status='passed', pci='8086:9a68', driver='i915',
         first_us=3551, p95_ns=15900000, cpu_percent=42)
    for bits, api in window.frames.CASES])
prime = dict(deepcopy(auto), requested='nvidia-prime')
for case in prime['cases']:
    case.update(pci='10de:25a2', driver='nvidia')
again = deepcopy(auto)
auto['cases'][2].update(mode='software', pci=None, driver=None)
page.finish(auto)
page.finish(prime)
assert any('автовыбор 3/4' in line and 'OpenGL 32' in line and 'CPU' in line for line in labels(page.page))
page.finish(again)
assert page.view == 'return'
assert any('совпало с автовыбором 3/4' in line for line in labels(page.page))
page.copy()
saved = json.loads(Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text())
assert saved == {'auto': auto, 'nvidia-prime': prime, 'return': again}
page.page.destroy()
window.GLib = GLib
# No selector in the VM. UI preview with a local mock never alters Steam or starts a process.
from unittest.mock import patch
with patch.object(window.frames, 'context', return_value=system), \
        patch.object(window.frames, 'game_prime', return_value='prime-guest'):
    check = window.WindowCheck(None, '620')
    GLib.timeout_add(260, Gtk.main_quit)
    Gtk.main()
    assert not check.command.get_visible() and 'виртуальной' in check.advice.get_text()
    assert check.window.get_size()[0] <= 800 and check.window.get_size()[1] <= 600
    check.guide('')
    assert check.command.get_visible() and check.command.get_text() == 'prime-run %command%'
    check.start.clicked()
    token = check.cancel
    assert token and check.timer and not token.is_set()
    check.start.clicked()
    assert token.is_set() and check.cancel is None
    check.finish(token, {'status': 'unavailable', 'reason': 'appid'})
    assert 'отменена' in check.message.get_text()
    check.start.clicked()
    token = check.cancel
    check.window.destroy()
    assert not check.alive and token.is_set()
parent = Gtk.Window()
parent.set_default_size(600, 400)
parent.set_position(Gtk.WindowPosition.CENTER)
parent.show_all()
area = window.geometry()
# Simulate a panel reserving 28 px at the top of the smallest desktop.
area.y += 28
area.height -= 28
window.geometry = lambda: area
dialog = window.report_dialog(parent, True)
GLib.timeout_add(450, lambda: dialog.response(Gtk.ResponseType.CANCEL))
dialog.run()
w, h = dialog.get_allocated_width(), dialog.get_allocated_height()
left, top = dialog.get_position()
assert left >= area.x and top >= area.y and left+w <= area.x+area.width and top+h <= area.y+area.height
for control in (dialog.get_widget_for_response(Gtk.ResponseType.ACCEPT),
                dialog.get_widget_for_response(Gtk.ResponseType.CANCEL), dialog.get_extra_widget()):
    a = control.get_allocation()
    x, y = control.translate_coordinates(dialog, 0, 0)
    assert control.get_mapped() and x >= 0 and y >= 0 and a.width > 0 and a.height > 0
    assert x+a.width <= w and y+a.height <= h
dialog.destroy()
parent.destroy()
PY
'''
            run = subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 800x600x24 -nolisten tcp',
                                  'dbus-run-session', '--', 'bash', '-c', script],
                                 cwd=work, env=env, capture_output=True, timeout=60, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            self.assertNotIn('Traceback', run.stderr)
