"""GTK source chooser. All state, reviews and changes use the same functions as neko-apps."""
from pathlib import Path
import subprocess
import sys
import threading
import traceback

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, Gio, GLib, Gtk

import flatpak_store as store
import neko_flatpak as adapter

CLI = '/usr/local/bin/neko-apps'
BUTTONS = {
    'open': ('Открыть', 'o'), 'document': ('Выбрать файл…', 'l'),
    'install': ('Установить из Flathub', 'i'), 'update': ('Обновить', 'u'),
    'remove': ('Удалить', 'd'), 'cleanup': ('Очистить платформу', 'k'),
    'use-flatpak': ('Выбрать Flatpak', 's'), 'use-arch': ('Вернуться к Arch', 's')
}
SUCCESS = {'install': 'Приложение установлено. Проверьте источник запуска.',
           'update': 'Обновление установлено.', 'remove': 'Программа удалена. Профиль сохранён.',
           'cleanup': 'Свободная платформа удалена.', 'use-flatpak': 'Выбран Flatpak. Настройки Arch сохранены.',
           'use-arch': 'Выбран Arch. Профиль Flatpak сохранён.'}


def label(text='', style=None):
    item = Gtk.Label(label=text, xalign=0, yalign=0, wrap=True, max_width_chars=58, width_chars=20)
    if style:
        item.get_style_context().add_class(style)
    return item


class Window:
    def __init__(self, client, identity):
        self.client, self.identity = client, identity
        name = store.APPS[identity][0]
        icon = identity if identity == store.MOUSEPAD else 'image-x-generic'
        self.title = name + ' — Источники NekoOS'
        self.window = Gtk.Window(title=self.title, icon_name=icon)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        area = self.window.get_display().get_primary_monitor()
        area = (area or self.window.get_display().get_monitor(0)).get_workarea()
        self.width, self.height = min(650, area.width - 30), min(465, area.height - 44)
        self.window.set_default_size(self.width, self.height)
        self.busy, self.cancellable = False, None
        self.window.connect('destroy', Gtk.main_quit)
        self.window.connect('delete-event', lambda *_: self.busy)
        self.window.connect('key-press-event', self.key)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=14, spacing=9)
        self.window.add(root)
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DIALOG), False, False, 0)
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        head.pack_start(label(name, 'app-name'), False, False, 0)
        self.choice = label()
        head.pack_start(self.choice, False, False, 0)
        row.pack_start(head, True, True, 0)
        self.buttons = {}
        for action, (caption, key) in BUTTONS.items():
            button = Gtk.Button(label=caption, tooltip_text='Ctrl+' + key.upper())
            button.set_no_show_all(True)
            button.connect('clicked', lambda _, a=action: self.activate(a))
            self.buttons[action] = button
            if action in ('open', 'document'):
                button.set_valign(Gtk.Align.CENTER)
                row.pack_start(button, False, False, 0)
        root.pack_start(row, False, False, 0)
        root.pack_start(Gtk.Separator(), False, False, 0)
        self.versions = label('', 'sources')
        root.pack_start(self.versions, False, False, 0)
        self.details = label()
        self.details.set_selectable(True)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.details)
        root.pack_start(scroll, True, True, 0)
        self.progress = Gtk.ProgressBar()
        self.progress.set_no_show_all(True)
        root.pack_start(self.progress, False, False, 0)
        row = Gtk.Box(spacing=10)
        self.status = label()
        self.status.set_yalign(.5)
        row.pack_start(self.status, True, True, 0)
        self.cancel = Gtk.Button(label='Отменить')
        self.cancel.connect('clicked', lambda *_: self.stop())
        self.cancel.set_no_show_all(True)
        row.pack_end(self.cancel, False, False, 0)
        self.refresh = Gtk.Button(label='Обновить сведения', tooltip_text='F5')
        self.refresh.connect('clicked', lambda *_: self.start('status'))
        row.pack_end(self.refresh, False, False, 0)
        root.pack_start(row, False, False, 0)
        root.pack_start(Gtk.Separator(), False, False, 0)
        row = Gtk.Box(spacing=8)
        for action in ('use-arch', 'use-flatpak', 'install', 'update', 'cleanup', 'remove'):
            button = self.buttons[action]
            if action == 'remove':
                row.pack_end(button, False, False, 0)
            else:
                row.pack_start(button, False, False, 0)
        root.pack_start(row, False, False, 0)
        self.buttons['open'].get_style_context().add_class('suggested-action')
        self.buttons['install'].get_style_context().add_class('suggested-action')
        css = Gtk.CssProvider()
        css.load_from_data(b'.app-name {font-size:1.55em;font-weight:700;} .sources {font-weight:bold;} '
                           b'.warning {color:#b24829;}')
        Gtk.StyleContext.add_provider_for_screen(self.window.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.window.show_all()
        self.start('status')

    def key(self, widget, event):
        if event.keyval == Gdk.KEY_Escape:
            if self.busy:
                self.stop()
            else:
                self.window.close()
            return True
        if self.busy:
            return False
        if event.keyval == Gdk.KEY_F5:
            self.start('status')
            return True
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            key = event.keyval
            if event.group:
                mapping = Gdk.Keymap.get_for_display(widget.get_display())
                result = mapping.translate_keyboard_state(event.hardware_keycode, event.state, 0)
                if result[0]:
                    key = result[1]
            for action, (_, shortcut) in BUTTONS.items():
                if self.buttons[action].get_visible() and Gdk.keyval_to_lower(key) == ord(shortcut):
                    self.activate(action)
                    return True
        return False

    def activate(self, action):
        if self.busy:
            return
        if action in ('open', 'document'):
            args = [CLI, 'open', self.identity]
            if action == 'document':
                dialog = Gtk.FileChooserDialog(title='Выберите документ', transient_for=self.window, modal=True,
                                               action=Gtk.FileChooserAction.OPEN)
                dialog.set_local_only(True)
                dialog.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Открыть', Gtk.ResponseType.OK)
                dialog.set_current_folder(str(Path.home()))
                file = dialog.get_filename() if dialog.run() == Gtk.ResponseType.OK else None
                dialog.destroy()
                if not file:
                    return
                args.extend(['--', file])
            try:
                child = Gio.Subprocess.new(args, Gio.SubprocessFlags.STDERR_SILENCE)
                child.wait_check_async(None, self.opened)
                self.status.set_text('После работы с файлом сохраните изменения и закройте программу.')
            except GLib.Error:
                self.status.set_text('Не удалось запустить программу.')
            return
        self.start(action)

    def opened(self, child, result):
        try:
            child.wait_check_finish(result)
        except GLib.Error:
            if not self.busy:
                self.status.set_text('Не удалось открыть приложение. Закройте другие окна программы и проверьте источник.')

    def confirm(self, plan):
        action = plan['operation']
        title = adapter.TITLE[action] + ' — ' + store.APPS[self.identity][0]
        dialog = Gtk.Dialog(title=title, transient_for=self.window, modal=True)
        dialog.set_default_size(min(540, self.width), min(410, self.height))
        dialog.add_button('Отмена', Gtk.ResponseType.CANCEL)
        button = dialog.add_button(BUTTONS[action][0], Gtk.ResponseType.ACCEPT)
        style = 'destructive-action' if action in ('remove', 'cleanup') else 'suggested-action'
        button.get_style_context().add_class(style)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        body = label(adapter.describe(plan))
        body.set_selectable(True)
        scroll = Gtk.ScrolledWindow(margin=16)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(body)
        dialog.get_content_area().pack_start(scroll, True, True, 0)
        dialog.show_all()
        ok = dialog.run() == Gtk.ResponseType.ACCEPT
        dialog.destroy()
        return ok

    def stop(self):
        if self.cancellable:
            self.cancellable.cancel()
            self.cancel.set_sensitive(False)
            self.status.set_text('Останавливаю операцию и проверяю изменения…')

    def transfer(self, key, percent):
        if self.busy and self.cancellable and not self.cancellable.is_cancelled():
            name = 'Freedesktop 26.08' if key == store.RUNTIME else store.APPS[self.identity][0]
            self.status.set_text(f'Flatpak   ·   {name}   ·   {percent}%')
            self.progress.set_fraction(max(0, min(100, percent)) / 100)
            self.progress.show()
        return False

    def start(self, action, ticket=None):
        if self.busy:
            return
        self.busy = True
        self.cancellable = Gio.Cancellable() if action in ('install', 'update') else None
        text = 'Проверяю установленные сборки…' if action == 'status' else (
            'Применяю проверенный план…' if ticket else 'Проверяю источник, версии и зависимости…')
        self.status.get_style_context().remove_class('warning')
        self.status.set_text(text)
        self.window.set_title(text + ' — ' + self.title)
        self.refresh.set_sensitive(False)
        for button in self.buttons.values():
            button.set_sensitive(False)
        self.cancel.set_sensitive(True)
        self.cancel.set_visible(bool(self.cancellable))
        threading.Thread(target=self.worker, args=(action, ticket)).start()

    def worker(self, action, ticket):
        result, error, current = None, None, None
        try:
            if action != 'status':
                result = adapter.operate(self.client, self.identity, action, reviewed=ticket,
                                         progress=lambda *args: GLib.idle_add(self.transfer, *args),
                                         cancellable=self.cancellable)
        except Exception as exc:
            diagnostic(action, 'apply' if ticket else 'plan', exc)
            error = str(exc) if isinstance(exc, RuntimeError) else 'Не удалось выполнить операцию. Нажмите F5.'
        try:
            current = adapter.state(self.client, self.identity)
        except Exception as exc:
            diagnostic(action, 'refresh', exc)
            error = error or (str(exc) if isinstance(exc, RuntimeError) else 'Не удалось проверить источник.')
        GLib.idle_add(self.ready, current, action, result, error)

    def ready(self, current, action, result, error):
        self.busy = False
        self.cancellable = None
        self.cancel.hide()
        self.progress.hide()
        self.refresh.set_sensitive(True)
        self.window.set_title(self.title)
        actions = set()
        info = ''
        if current:
            selected = current['selected']
            name = {'arch': 'Arch', 'flatpak': 'Flatpak', None: 'не выбран'}[selected]
            self.choice.set_text('Источник запуска  ·  ' + name if selected else 'Источник не выбран')
            self.versions.set_text('Arch    ' + (current['arch'] or 'не установлен') +
                                   '         Flatpak    ' + (adapter.build_label(current) or 'не установлен'))
            self.details.set_text('Проверено в NekoOS   ·   Flathub ' + adapter.build_label(current, latest=True) +
                                  '   ·   Freedesktop 26.08   ·   x86_64\n' +
                                  store.ORIGIN + '\n\n' + adapter.access_text(self.identity) + '\n\n'
                                  'Профиль Flatpak   ' + current['permissions']['profile'] + '\n'
                                  'Сборка Arch работает с правами пользователя. Настройки хранятся отдельно.\n\n'
                                  'Свободно в домашней папке   ' + adapter.size(current['free_bytes']))
            if selected:
                actions.update(('open', 'document'))
            if current['pin']:
                info = adapter.PIN
            elif current['flatpak']:
                actions.add('update')
                if not current['preference']:
                    actions.add('remove')
                if current['arch']:
                    actions.add('use-flatpak' if selected == 'arch' else 'use-arch')
            else:
                actions.add('install')
            if current['cleanup']:
                actions.add('cleanup')
        else:
            self.choice.set_text('Проверка источника')
            self.versions.set_text('')
            self.details.set_text('После устранения причины повторите проверку клавишей F5.')
        for name, button in self.buttons.items():
            button.set_label(BUTTONS[name][0])
            button.set_visible(name in actions)
            button.set_sensitive(name in actions)
        if error:
            info = error
            self.status.get_style_context().add_class('warning')
            if error == store.NETWORK and action in ('install', 'update'):
                self.buttons[action].set_label('Повторить загрузку')
        elif result and result['applied']:
            info = result.get('menu_warning') or SUCCESS[action]
        elif result and (result.get('operations') or action.startswith('use-')):
            if self.confirm(result):
                self.start(action, result['ticket'])
                return False
            info = 'Отменено. Установленные программы и выбор источника сохранены.'
        elif result:
            info = 'Доступных проверенных обновлений нет.'
        self.status.set_text(info)
        return False


def diagnostic(action, phase, exc):
    # Keep identifiers, paths, tickets, documents and raw library messages out of diagnostics.
    frames = [f'{Path(frame.f_code.co_filename).stem}.{frame.f_code.co_name}:{line}'
              for frame, line in traceback.walk_tb(exc.__traceback__)
              if Path(frame.f_code.co_filename).name in ('flatpak_window.py', 'neko_flatpak.py', 'flatpak_store.py')]
    print('neko-flatpak', action, phase, type(exc).__name__, *frames, file=sys.stderr, flush=True)


def run(client, identity):
    Window(client, identity)
    Gtk.main()
    return 0
