"""Desktop actions of the disposable test image. No arbitrary commands or paths."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gtk, Gdk, GLib

ROOT = Path('/usr/local/share/nekoos/window-qa')
sys.path.insert(0, str(ROOT))
from presentation import Presentation, file_copy, private, require, stop

STATE = Path.home() / '.neko-window-qa'
APPS = {'folio': ('x64', 'Folio.exe'), 'tally': ('x86', 'Guide.exe')}
MODES = {'windows': ('1', False), 'larger': ('1.25', False), 'separate': ('1', True)}


def confirm(text):
    prompt = Gtk.MessageDialog(message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
                               text='Разрешить передачу в Folio?')
    prompt.set_title('Разрешение для Folio')
    prompt.format_secondary_text(text)
    prompt.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Передать', Gtk.ResponseType.OK)
    prompt.set_default_response(Gtk.ResponseType.CANCEL)
    prompt.set_modal(True)
    try:
        return prompt.run() == Gtk.ResponseType.OK
    finally:
        prompt.destroy()


class Actions:
    def __init__(self, screen):
        self.screen = screen
        self.window = Gtk.Window(title='Панель Folio')
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.set_resizable(False)
        self.window.set_border_width(10)
        self.window.connect('delete-event', lambda *_: True)
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label='Folio'), False, False, 6)
        self.label = Gtk.Label(label='Доступ закрыт')
        self.busy = False
        for label, fn in (('Вставить текст', self.text), ('Выбрать файл', self.file), ('Отозвать', self.clear)):
            button = Gtk.Button(label=label)
            button.connect('clicked', lambda _, method=fn: self.action(method))
            row.pack_start(button, False, False, 0)
        row.pack_end(self.label, False, False, 6)
        self.window.add(row)
        self.window.move(62, 642)
        self.window.connect('key-press-event', self.key)
        self.window.show_all()

    def key(self, _, event):
        names = {Gdk.KEY_t: self.text, Gdk.KEY_o: self.file, Gdk.KEY_r: self.clear}
        if event.state & Gdk.ModifierType.CONTROL_MASK and event.keyval in names:
            self.action(names[event.keyval])
            return True
        return False

    def action(self, fn):
        if self.busy:
            return
        self.busy = True
        try:
            self.label.set_text(fn())
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            self.label.set_text('Не удалось передать')
        finally:
            self.busy = False

    def text(self):
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        value = clipboard.wait_for_text()
        if not value or len(value) > 240 or value.count('\n') > 6:
            return 'Нужен короткий текст'
        if not confirm('Текст из буфера обмена\n\n' + value +
                       '\n\nПрограмма сможет сохранить копию. Для вставки нажмите Ctrl+V.'):
            return 'Отмена'
        self.screen.offer_text(value)
        return 'Текст доступен'

    def file(self):
        dialog = Gtk.FileChooserDialog(title='Файл для Folio', action=Gtk.FileChooserAction.OPEN,
                                       transient_for=self.window)
        dialog.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Открыть', Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        dialog.set_local_only(True)
        dialog.set_current_folder(str(Path.home()))
        dialog.set_default_size(760, 500)
        dialog.set_position(Gtk.WindowPosition.CENTER)
        try:
            if dialog.run() != Gtk.ResponseType.OK or not dialog.get_filename():
                return 'Отмена'
            path = Path(dialog.get_filename())
        finally:
            dialog.destroy()
        content = file_copy(path)
        if not confirm(f'{path}\n\nТолько копия для чтения, {len(content)} байт. '
                       'Оригинал останется в NekoOS. Для открытия в Folio нажмите F8.'):
            return 'Отмена'
        self.screen.offer_file(path, expected=content)
        return 'Файл доступен'

    def clear(self):
        self.screen.revoke()
        return 'Доступ отозван'


def launch(folder, app, mode):
    arch, name = APPS[app]
    scale, fallback = MODES[mode]
    work = folder / 'work'
    home = folder / 'home'
    for path in (home, work):
        path.mkdir(mode=0o700, exist_ok=True)
        private(path)
    if app == 'folio':
        for namepart in ('first.txt', 'second.txt'):
            path = work / namepart
            if not os.path.lexists(path):
                path.touch(mode=0o600, exist_ok=False)
    status = home / 'status.json'
    status.unlink(missing_ok=True)
    with Presentation(folder, scale=scale, fallback=fallback).open() as screen:
        actions = Actions(screen) if app == 'folio' else None
        args = [*screen.args(folder), '/usr/local/bin/neko', 'run', '--profile', app,
                '--runtime', 'wine', '--cwd', '/work', '--status', '/home/check/status.json',
                '--', str(ROOT / arch / name)]
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as process, contextlib.ExitStack() as stack:
            stack.callback(stop, process)

            def watch():
                if process.poll() is not None or (screen.channel and screen.channel.poll() is not None):
                    Gtk.main_quit()
                    return False
                return True

            GLib.timeout_add(125, watch)
            Gtk.main()
            if actions:
                actions.window.destroy()
            require(process.poll() == 0, 'Windows session stopped')
        info = status.lstat()
        require(info.st_size < 4096 and status.resolve(strict=True) == status and status.is_file()
                and info.st_nlink == 1 and json.loads(status.read_bytes()) ==
                dict(schema=1, kind='program', win32=0, shell=0), 'Unexpected exit code')


def main(app, mode):
    require(app in APPS and mode in MODES and os.getuid() == os.geteuid() == 1000, 'Unknown QA launch')
    marker = ROOT / 'qa-only'
    require(marker.resolve(strict=True) == marker and marker.stat().st_uid == 0
            and not marker.stat().st_mode & 0o022 and marker.read_bytes() == b'NekoOS disposable display test\n',
            'Only available on the disposable window test image')
    os.umask(0o077)
    folder = STATE / app
    for target in (STATE, folder):
        target.mkdir(mode=0o700, exist_ok=True)
        private(target)
    with os.fdopen(os.open(folder / 'lock', os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT, 0o600), 'wb') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        (folder / 'last.json').unlink(missing_ok=True)
        result = dict(app=app, mode=mode, ok=False)
        try:
            launch(folder, app, mode)
            result['ok'] = True
        finally:
            with open(folder / 'last.json', 'x') as out:
                json.dump(result, out)


if __name__ == '__main__':
    main(*sys.argv[1:])
