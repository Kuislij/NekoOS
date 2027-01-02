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
    import threading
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
        responded = []

        def respond():
            dialog = next((d for d in Gtk.Window.list_toplevels()
                           if isinstance(d, Gtk.Dialog) and d.get_visible()), None)
            if dialog is None:
                return True
            responded.append(True)
            try:
                assert dialog.get_size()[0] <= 800 and dialog.get_size()[1] <= 600
                interact(list(children(dialog)))
            except Exception as exc:
                errors.append(exc)
            dialog.response(Gtk.ResponseType.ACCEPT if accept and not errors else Gtk.ResponseType.CANCEL)
            return False

        GLib.timeout_add(70, respond)
        open_dialog()
        pump(lambda: responded and not app.fetching)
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
    previous = read('620')

    def confirm(widgets):
        window = next(w for w in widgets if isinstance(w, Gtk.Dialog))
        assert window.get_focus() == window.get_widget_for_response(Gtk.ResponseType.ACCEPT)
        combo = next(w for w in widgets if isinstance(w, Gtk.ComboBoxText))
        assert len(combo.get_model()) == 1 and combo.get_active_id() == '620'

    ui.sources.local_games = lambda: ([dict(id='620', name='Plan', build='123')], True)
    prompt(app.pick, confirm, False)
    assert 'BuildID' not in app.notice.get_text() and app.local == {}
    prompt(app.pick, confirm)
    assert 'BuildID на диске 123' in app.notice.get_text()
    ui.sources.local_games = lambda: ([dict(id='620', name='Plan', build='124')], False)
    prompt(app.pick, confirm)
    assert 'BuildID на диске 124' in app.notice.get_text()
    def labels():
        return ' '.join(w.get_text() for w in children(app.body) if isinstance(w, Gtk.Label))

    def status(phase, **attributes):
        state = dict(phase=phase, **attributes)
        ui.sources.local_games = lambda: ([dict(id='620', name='Plan', build='124', installation=state)], False)

    status('paused', target='125', download=12, staging=0)
    app.refresh.clicked()
    pump(lambda: not app.fetching)
    assert 'на паузе' in labels() and 'скачано 12 %' in labels() and 'Рекомендация' not in labels()
    assert 'Прошлая проверка' in labels() and app.record == previous[0]

    def empty_build(widgets):
        assert any('Автоподстановка отключена' in w.get_text() for w in widgets if isinstance(w, Gtk.Label))
        assert not next(w for w in widgets if isinstance(w, Gtk.Entry)).get_text()

    prompt(lambda: app.trial('proton'), empty_build, False)
    event = ui.Gdk.Event.new(ui.Gdk.EventType.KEY_PRESS)
    event.keyval = ui.Gdk.KEY_F5
    status('preparing', target='125', download=100, staging=70)
    assert app.keys(None, event)
    pump(lambda: not app.fetching)
    assert 'скачано 100 %' in labels() and 'подготовлено 70 %' in labels()
    status('listed')
    app.refresh.clicked()
    pump(lambda: not app.fetching)
    assert 'как установленную' in labels() and 'на паузе' not in labels()
    assert 'Обновилась игра' in labels() and app.get_size()[0] <= 800 and app.get_size()[1] <= 600
    ui.sources.local_games = lambda: ([], True)
    app.refresh.clicked()
    pump(lambda: not app.fetching)
    assert 'недоступна на диске' in labels() and '124' not in app.notice.get_text()
    assert 'Рекомендация' not in labels() and app.record == previous[0]
    app.pick()
    pump(lambda: not app.fetching)
    assert app.local == {'620': dict(id='620', installation=dict(phase='missing'))}
    assert 'AppID' in app.notice.get_text() and read('620') == previous
    # Even a removable disk that stalls must leave the entry and close action usable.
    started, release = threading.Event(), threading.Event()
    calls = []

    def delayed():
        calls.append('disk')
        started.set()
        if not release.wait(3):
            raise TimeoutError
        return [dict(id='620', name='Plan', build='125')], False

    ui.sources.local_games = delayed
    ui.sources.fetch = lambda key: calls.append('network')
    app.library.clicked()
    pump(started.is_set)
    assert app.fetching and not app.library.get_sensitive() and not app.fetch.get_sensitive()
    app.pick()
    app.lookup()
    app.entry.set_text('621')
    app.select()
    release.set()
    pump(lambda: not app.fetching)
    assert calls == ['disk'] and app.fetch.get_sensitive() and app.library.get_sensitive()
    assert app.record['appid'] == '621' and '621' not in app.local and '125' not in app.notice.get_text()
    assert not any(isinstance(w, Gtk.Dialog) and w.get_visible() for w in Gtk.Window.list_toplevels())
    assert read('620') == previous and read('621')[1] is None
    # Capacity checks are independent of AppID and of the manifest picker.
    provider = Gtk.CssProvider()
    provider.load_from_data(ui.CSS)
    Gtk.StyleContext.add_provider_for_screen(ui.Gdk.Screen.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    available = dict(name='Основная', free=10 * 1024**3, state='ok', shared=None)
    other = dict(name='~/Каталог' + 'я' * 180, free=1024**3, state='readonly', shared=None)
    current = [available, other]
    ui.sources.library_space = lambda: (current, False)
    app.space_button.clicked()
    pump(lambda: not app.reading_space)
    storage = next(w for w in Gtk.Window.list_toplevels() if isinstance(w, ui.SpaceDialog) and w.get_visible())
    status = lambda: [label.get_text() for _, label in storage.rows]
    assert storage.get_size()[0] <= 800 and storage.get_size()[1] <= 600
    assert storage.get_focus() == storage.size and storage.refresh.get_sensitive()
    assert status() == ['Свободно 10 ГиБ', 'Свободно 1 ГиБ  ·  Только чтение']
    storage.size.set_text('8,5')
    assert status()[0].endswith('Останется 1,5 ГиБ') and status()[1].endswith('Только чтение')
    storage.size.set_text('10')
    assert status()[0].endswith('Без запаса')
    storage.size.set_text('12.3')
    assert status()[0].endswith('Не хватает 2,3 ГиБ')
    storage.units.set_active_id('ГБ')
    assert status()[0] == 'Свободно 10,73 ГБ  ·  Не хватает 1,57 ГБ'
    storage.size.set_text('12e-1')
    assert 'Введите положительное' in storage.tip.get_text() and status()[0] == 'Свободно 10,73 ГБ'
    storage.size.set_text('12')
    current[1] = dict(other, free=None, state='missing')
    storage.refresh.clicked()
    assert not status() and not storage.refresh.get_sensitive()
    pump(lambda: not app.reading_space)
    assert 'Нет доступа' in status()[1] and 'Свободно' not in status()[1]
    assert storage.size.get_text() == '12' and storage.units.get_active_id() == 'ГБ'
    current[1] = dict(available, shared=1)
    storage.scan()
    pump(lambda: not app.reading_space)
    assert any('Общее место' in w.get_text() for w in children(storage) if isinstance(w, Gtk.Label))
    ui.sources.library_space = lambda: ([], True)
    storage.scan()
    pump(lambda: not app.reading_space)
    assert not status() and storage.note.get_visible()
    started.clear()
    release.clear()
    ui.sources.library_space = delayed
    storage.scan()
    pump(started.is_set)
    storage.scan()
    storage.close()
    pump(lambda: not storage.live)
    assert app.live and not app.space_button.get_sensitive()
    app.space()
    assert calls == ['disk', 'disk']
    release.set()
    pump(lambda: not app.reading_space)
    assert app.space_button.get_sensitive() and app.record['appid'] == '621'
    assert read('620') == previous and read('621')[1] is None
    assert not (Path.home() / '.local/share/Steam').exists()
    started.clear()
    release.clear()
    app.pick()
    pump(started.is_set)
    app.close()
    pump(lambda: not app.live)
    release.set()
    print('NEKO_GAME_WINDOW_OK')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--fixture']:
        if (len(sys.argv) != 3 or Path.home() != Path(sys.argv[2]) or
                Path.home().parent != Path(tempfile.gettempdir()) or (Path.home() / '.local').exists()):
            raise RuntimeError('Expected an empty private test HOME')
        exercise()
    else:
        unittest.main()
