"""Exercise Steam advice on a private X display, with a stub store and no Steam process."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

LIB = Path(__file__).resolve().parents[1] / 'games/airootfs/usr/local/lib/nekoos/apps'


class GameWindowTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'linux', 'Requires X11 and GTK')
    def test_choice_cancel_switch_restore_and_game_boundary(self):
        for name in ('dbus-run-session', 'xvfb-run', 'Xvfb', 'xauth'):
            if not shutil.which(name):
                self.skipTest(name + ' not installed')
        probe = subprocess.run([sys.executable, '-IBc', 'import gi; gi.require_version("Gtk","3.0")'],
                               capture_output=True, timeout=5)
        if probe.returncode:
            self.skipTest('GTK 3 Python bindings unavailable')
        with tempfile.TemporaryDirectory() as home:
            env = dict(PATH=os.environ['PATH'], HOME=home, NO_AT_BRIDGE='1', GDK_BACKEND='x11',
                       LANG='C.UTF-8', XDG_CONFIG_HOME=home + '/config', XDG_DATA_HOME=home + '/.local/share')
            child = subprocess.run(['dbus-run-session', '--', 'xvfb-run', '-a', '-s',
                                    '-screen 0 800x600x24 -nolisten tcp', sys.executable, '-IB', __file__,
                                    '--fixture', home],
                                   env=env, timeout=25, text=True, capture_output=True)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(child.stdout.strip(), 'NEKO_GAME_WINDOW_OK')
            self.assertNotIn('Traceback', child.stderr)


def exercise():
    sys.path.insert(0, str(LIB))
    import game_window as ui
    from game_window import GLib, Gtk
    from game_choice import read

    def children(widget):
        yield widget
        if isinstance(widget, Gtk.Container):
            for child in widget.get_children():
                yield from children(child)

    def pump(until):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            while Gtk.events_pending():
                Gtk.main_iteration()
            if until():
                return
            time.sleep(.01)
        raise AssertionError('window did not reach expected state')

    def prompt(open_dialog, interact, accept=True):
        errors = []

        def respond():
            dialog = next(d for d in Gtk.Window.list_toplevels() if isinstance(d, Gtk.Dialog) and d.get_visible())
            try:
                assert dialog.get_size()[0] <= 800 and dialog.get_size()[1] <= 600
                interact(list(children(dialog)))
            except Exception as exc:
                errors.append(exc)
            dialog.response(Gtk.ResponseType.ACCEPT if accept and not errors else Gtk.ResponseType.CANCEL)
            return False

        GLib.timeout_add(70, respond)
        open_dialog()
        if errors:
            raise errors[0]

    def setting(widgets, proton=False):
        if proton:
            next(w for w in widgets if isinstance(w, Gtk.ComboBoxText)).set_active_id('proton')
            next(w for w in widgets if isinstance(w, Gtk.Entry)).set_text('Proton 10')
        next(w for w in widgets if isinstance(w, Gtk.CheckButton)).set_active(True)

    def sample(key):
        return dict(id=key, name='Synthetic demo', linux=True, windows=True, checked='2026-12-30')

    ui.sources.fetch = sample
    app = ui.GameWindow(None)
    app.entry.set_text('https://store.steampowered.com/app/620/')
    app.fetch.clicked()
    pump(lambda: not app.fetching)
    assert app.record['store'] == sample('620')
    assert app.get_size()[0] <= 800 and app.get_size()[1] <= 600
    prompt(app.settings, setting, False)
    assert read('620')[1] is None
    prompt(app.settings, setting)
    prompt(app.settings, lambda w: setting(w, True))
    assert read('620')[0]['previous']['method'] == 'auto'
    assert read('620')[0]['current']['setting'] == 'Proton 10'
    prompt(lambda: app.settings(True), setting)
    assert read('620')[0]['current']['method'] == 'auto'
    assert read('620')[0]['previous']['setting'] == 'Proton 10'
    prompt(lambda: app.trial('linux'), lambda widgets: next(
        w for w in widgets if isinstance(w, Gtk.ComboBoxText)).set_active_id('fail'))
    assert read('620')[0]['trials']['linux']['checks']['play'] == 'fail'
    assert ui.choice.recommend(app.record)[0] == 'proton'
    # A store response from a previous game must not populate a new selection.
    app.fetch.clicked()
    app.entry.set_text('621')
    app.select()
    pump(lambda: not app.fetching)
    assert app.record['store'] is None and app.record['current'] is None and read('621')[1] is None
    app.entry.set_text('620')
    app.select()
    assert app.record == read('620')[0]
    assert not (Path.home() / '.local/share/Steam').exists()
    app.close()
    print('NEKO_GAME_WINDOW_OK')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--fixture']:
        if (len(sys.argv) != 3 or Path.home() != Path(sys.argv[2]) or
                Path.home().parent != Path(tempfile.gettempdir()) or (Path.home() / '.local').exists()):
            raise RuntimeError('Expected an empty private test HOME')
        exercise()
    else:
        unittest.main()
