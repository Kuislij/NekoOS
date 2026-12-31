"""Opt-in Windows support for the Xfce application centre, run as the user."""
from dataclasses import dataclass
import os
import re
import subprocess
import threading

PANEL = 'Программы Windows'
UPGRADE_FROM = {'0.1.0-2': '0.1.0-1', '0.1.0-6': '0.1.0-5'}
CONTROL = '/usr/local/lib/nekoos/apps/windows-control'
DEFAULTS = '/usr/local/lib/nekoos/apps/windows-defaults'
PKEXEC = '/usr/bin/pkexec'
TYPES = ('application/vnd.microsoft.portable-executable', 'application/x-msdownload', 'application/x-msi')
FAILED = 'Не удалось прочитать состояние компонента. Обновите сведения.'
CHANGED = 'Изменение не подтверждено. Обновите сведения и повторите выбор.'


def execute(*args):
    # The controller validates every field again under the package lock.
    # An interrupted authentication must not kill a running pacman transaction.
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=None if args[0] == PKEXEC else 60)
    if result.returncode:
        last = result.stderr.decode('utf-8', 'replace').splitlines()
        for line in reversed(last):
            if line.startswith(('neko-windows-defaults: ', 'windows-control: ')):
                raise RuntimeError(line.split(': ', 1)[1][:240])
        if args[0] == PKEXEC and result.returncode in (126, 127):
            raise RuntimeError('Подтверждение администратора отменено или недоступно.')
        raise RuntimeError(CHANGED)
    return result.stdout.decode()


def fields(raw, keys):
    result = {}
    for line in raw.splitlines():
        key, sep, value = line.partition('=')
        if not sep or not value or key in result:
            raise RuntimeError(FAILED)
        result[key] = value
    if set(result) != set(keys):
        raise RuntimeError(FAILED)
    return result


@dataclass(frozen=True)
class Plan:
    state: str
    version: str
    archive: int
    installed: int
    needed: int
    free: int
    release: str
    ticket: str

    @classmethod
    def read(cls, raw):
        sizes = ('bytes', 'installed', 'needed', 'available')
        extra = ['source'] if any(row.startswith('source=') for row in raw.splitlines()) else []
        info = fields(raw, ['state', 'version', *sizes, 'release', 'ticket', *extra])
        required = info['state'] == 'upgrade' and info['version'] == '0.1.0-6'
        if (info.get('source') != (UPGRADE_FROM['0.1.0-6'] if required else None)
                or info['state'] not in ('enabled', 'disabled', 'upgrade')
                or info['version'] not in ('0.1.0-1', '0.1.0-2', '0.1.0-3', '0.1.0-4', '0.1.0-5', '0.1.0-6')
                or (info['state'] == 'upgrade' and info['version'] not in UPGRADE_FROM)
                or any(not re.fullmatch('[a-f0-9]{64}', info[key]) for key in ('release', 'ticket'))
                or any(not re.fullmatch('[0-9]{1,20}', info[key]) for key in sizes)
                or any(int(info[key]) == 0 for key in sizes[:3])):
            raise RuntimeError(FAILED)
        return cls(info['state'], info['version'], *(int(info[k]) for k in sizes), info['release'], info['ticket'])

    @property
    def enabled(self):
        return self.state != 'disabled'

    @property
    def action(self):
        return {'disabled': 'enable', 'enabled': 'disable', 'upgrade': 'upgrade'}[self.state]

    @property
    def label(self):
        return {'disabled': 'отключено', 'enabled': 'включено', 'upgrade': 'доступно обновление'}[self.state]

    @property
    def allowed(self):
        return self.free >= self.needed

    @property
    def source_version(self):
        return UPGRADE_FROM[self.version] if self.state == 'upgrade' else ''

    def summary(self):
        if self.state == 'upgrade':
            return (f'Обновление с локального носителя {size(self.archive)}. Загрузка из сети 0 Б.\n'
                    f'С запасом нужно {size(self.needed)}. Доступно {size(self.free)}.')
        if self.enabled:
            return (f'Установлено пакетов на {size(self.installed)}. Свободно {size(self.free)}.\n'
                    f'Для удаления требуется {size(self.needed)} свободного места.')
        media = f'Пакеты с локального носителя {size(self.archive)}. Загрузка из сети 0 Б.'
        space = f'С запасом нужно {size(self.needed)}. Доступно {size(self.free)}.'
        return f'{media}\nПосле установки {size(self.installed)}. {space}'


@dataclass(frozen=True)
class Choices:
    version: str
    exe: tuple
    msi: bool

    @classmethod
    def read(cls):
        info = fields(execute(DEFAULTS, 'status'), ['version', *TYPES])
        if (not re.fullmatch('absent|[0-9:]{1,120}', info['version'])
                or any(info[k] not in ('true', 'false') for k in TYPES)):
            raise RuntimeError(FAILED)
        return cls(info['version'], tuple(info[k] == 'true' for k in TYPES[:2]), info[TYPES[2]] == 'true')

    def selected(self, key):
        return any(self.exe) if key == 'exe' else self.msi

    def change(self, verb, scope):
        if verb not in ('enable', 'disable') or scope not in ('exe', 'msi', 'both'):
            raise RuntimeError(FAILED)
        execute(DEFAULTS, verb, scope, self.version)


def size(value):
    return f'{value / 2**20:.1f}'.replace('.', ',') + ' МиБ'


def modify(plan):
    if not plan.allowed:
        raise RuntimeError('Недостаточно места. Закройте окно и освободите место в системе.')
    execute(PKEXEC, '--disable-internal-agent', CONTROL, plan.action, plan.ticket)
    if plan.action == 'upgrade':
        return 'Компонент обновлён на проверочной копии. Выбор программ сохранён.'
    if plan.action == 'disable':
        try:
            # A different handler may have been chosen while the panel or
            # polkit prompt was open. Merge just our ID out of the latest
            # preference lists, even if GIO now hides the removed handler.
            # The helper still checks that version before writing anything.
            Choices.read().change('disable', 'both')
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
            raise RuntimeError('Компонент удалён. Проверьте выбор программ в Xfce. ' + str(error)) from error
    return ('Поддержка отключена. Сохранения и документы остались в вашей папке.' if plan.enabled
            else 'Готово. Выберите тип файла или используйте «Открыть с помощью» в Thunar.')


def inspect():
    plan = Plan.read(execute(CONTROL, 'status'))
    try:
        return plan, Choices.read(), ''
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        return plan, None, 'Не удалось прочитать выбор программ. Проверьте настройки Xfce.'


def main():
    if os.getuid() == 0 or os.getuid() != os.geteuid():
        raise SystemExit('Откройте центр из обычного сеанса Xfce.')
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango

    def label(text='', *, heading=False, dim=False):
        item = Gtk.Label(xalign=0, wrap=True, max_width_chars=52)
        item.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if heading:
            item.set_markup('<span size="large" weight="bold">' + GLib.markup_escape_text(text) + '</span>')
        else:
            item.set_text(text)
        if dim:
            item.get_style_context().add_class('dim-label')
        return item

    class Panel(Gtk.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title=PANEL)
            self.set_icon_name('application-x-executable')
            self.set_default_size(546, 488)
            self.set_position(Gtk.WindowPosition.CENTER)
            self.busy = False
            self.plan = self.choices = None
            self.connect('delete-event', lambda *_: self.busy)
            self.connect('key-press-event', self.keys)
            view = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            self.add(view)
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, border_width=20)
            view.add(body)
            header = Gtk.Box(spacing=14)
            header.pack_start(Gtk.Image.new_from_icon_name('application-x-executable', Gtk.IconSize.DIALOG), False, False, 0)
            title = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            header.pack_start(title, True, True, 0)
            self.heading = label()
            title.add(label(PANEL, heading=True))
            title.add(self.heading)
            self.spinner = Gtk.Spinner()
            header.pack_end(self.spinner, False, False, 0)
            body.pack_start(header, False, False, 0)
            body.add(label('Открывайте EXE и установщики MSI из файлового менеджера. '
                           'Перед запуском проверьте доступ к папке. Часть программ может не работать.'))
            self.info = label(dim=True)
            body.add(self.info)
            actions = Gtk.Box(spacing=8)
            self.change = Gtk.Button(label='Включить')
            self.change.connect('clicked', self.confirm)
            actions.pack_start(self.change, False, False, 0)
            self.refresh = Gtk.Button(label='Обновить   F5')
            self.refresh.connect('clicked', lambda *_: self.reload())
            actions.pack_end(self.refresh, False, False, 0)
            body.add(actions)
            body.add(Gtk.Separator())
            body.add(label('Открывать в моём профиле', heading=True))
            self.assoc = {}
            row = Gtk.Box(spacing=8)
            for key in ('exe', 'msi'):
                button = Gtk.Button(label=key.upper())
                button.connect('clicked', self.choose, key)
                row.pack_start(button, True, True, 0)
                self.assoc[key] = button
            body.add(row)
            body.add(label('Можно выбрать каждый тип отдельно. Ваши предыдущие программы останутся в списке.', dim=True))
            self.notice = label()
            body.add(self.notice)
            self.show_all()
            self.reload()

        def lock(self, message):
            self.busy = True
            self.spinner.start()
            for item in (self.change, self.refresh, *self.assoc.values()):
                item.set_sensitive(False)
            self.notice.set_text(message)
            self.set_title(f'{PANEL} — проверка')

        def reload(self, action=None, message='Проверяем состав системы и подпись…'):
            if self.busy:
                return
            self.lock(message)

            def worker():
                result = ''
                if action:
                    try:
                        result = action()
                    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                        result = str(error)
                try:
                    plan, choices, warning = inspect()
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                    plan, choices, warning = None, None, str(error)
                GLib.idle_add(self.ready, plan, choices, '\n'.join(filter(None, (result, warning))))

            threading.Thread(target=worker, daemon=False).start()

        def ready(self, plan, choices, message):
            self.plan, self.choices = plan, choices
            self.busy = False
            self.spinner.stop()
            self.refresh.set_sensitive(True)
            active = bool(plan and plan.enabled)
            state = plan.label if plan else 'ошибка проверки'
            version = (f'{plan.source_version} → ' if plan and plan.source_version else '') + (plan.version if plan else '')
            self.set_title(f'{PANEL} — {state}')
            self.heading.set_text(f'NekoOS {version}   ·   Wine 11.18   ·   {state}' if plan else state)
            self.info.set_text(plan.summary() if plan else '')
            self.info.set_tooltip_text(plan.release if plan else None)
            captions = {'enable': 'Включить   Ctrl+I', 'disable': 'Удалить   Ctrl+D', 'upgrade': 'Обновить   Ctrl+U'}
            self.change.set_label(captions[plan.action] if plan else 'Изменить')
            self.change.set_sensitive(bool(plan and plan.allowed))
            style = self.change.get_style_context()
            remove = plan and plan.action == 'disable'
            style.remove_class('suggested-action' if remove else 'destructive-action')
            style.add_class('destructive-action' if remove else 'suggested-action')
            if plan and not plan.allowed:
                message = 'Недостаточно места для операции. ' + message
            for key, button in self.assoc.items():
                selected = bool(choices and choices.selected(key))
                verb = 'Вернуть' if selected else 'Выбрать'
                button.set_label(f'{verb} {key.upper()}   Ctrl+{key[0].upper()}')
                button.set_sensitive(active and choices is not None)
                button.set_tooltip_text('Снять выбор NekoOS' if selected else 'Открывать через NekoOS')
            if active and choices and any(choices.exe) != all(choices.exe):
                message = 'Для разных типов EXE выбраны разные программы. ' + message
            self.notice.set_text(message)
            return GLib.SOURCE_REMOVE

        def confirm(self, *_):
            if self.busy or not self.change.get_sensitive():
                return
            plan, choices = self.plan, self.choices
            if plan.action == 'upgrade':
                question = f'Обновить компонент с {plan.source_version} до {plan.version}?'
                button = 'Обновить'
                details = ('Закройте приложения Windows во всех сеансах. На проверочной копии изменится '
                           'только пакет neko-windows. Версия Wine, права и выбор программ сохранятся.')
            elif plan.action == 'disable':
                question = 'Удалить поддержку для всех пользователей?'
                button = 'Удалить'
                details = ('Закройте приложения Windows во всех сеансах. Восемь пакетов будут удалены. '
                           'Сохранятся ваши файлы и разрешения. В вашем профиле будет снят только выбор NekoOS. '
                           'Настройки других пользователей не изменятся.')
                if not choices:
                    details += '\nНевозможно прочитать настройки Xfce. Проверьте их после удаления.'
            else:
                question = 'Установить поддержку программ Windows?'
                button = 'Установить'
                details = ('Будут проверены и установлены восемь пакетов для всех пользователей. '
                           'Выбор программ по умолчанию останется прежним.')
            prompt = Gtk.MessageDialog(transient_for=self, modal=True, destroy_with_parent=True,
                                       message_type=Gtk.MessageType.QUESTION, text=question)
            prompt.set_title('Подтверждение изменения')
            prompt.format_secondary_text(details + '\n\n' + plan.summary() +
                                         '\nВыпуск ' + plan.release[:12] + '   ·   ' + 'Arch 2026/09/29')
            cancel = prompt.add_button('Отмена', Gtk.ResponseType.CANCEL)
            prompt.add_button(button, Gtk.ResponseType.ACCEPT)
            prompt.set_default_response(Gtk.ResponseType.CANCEL)
            cancel.grab_focus()
            response = prompt.run()
            prompt.destroy()
            if response == Gtk.ResponseType.ACCEPT:
                self.reload(lambda: modify(plan), 'Ждём подтверждения и проверяем пакеты…')

        def choose(self, button, key):
            if self.busy or not button.get_sensitive():
                return
            choices = self.choices
            verb = 'disable' if choices.selected(key) else 'enable'

            def apply():
                choices.change(verb, key)
                return (f'Выбран запуск {key.upper()} через NekoOS.' if verb == 'enable'
                        else f'Для {key.upper()} снят выбор NekoOS.')

            self.reload(apply, 'Проверяем настройки Xfce…')

        def keys(self, _, event):
            if self.busy:
                return False
            if event.keyval == Gdk.KEY_Escape:
                self.close()
                return True
            if event.keyval == Gdk.KEY_F5:
                self.reload()
                return True
            if event.state & Gdk.ModifierType.CONTROL_MASK:
                key = event.keyval
                if event.group:
                    keymap = Gdk.Keymap.get_for_display(self.get_display())
                    ok, value, *_ = keymap.translate_keyboard_state(event.hardware_keycode, event.state, 0)
                    if ok:
                        key = value
                key = Gdk.keyval_to_lower(key)
                actions = {'enable': Gdk.KEY_i, 'disable': Gdk.KEY_d, 'upgrade': Gdk.KEY_u}
                if self.plan and key == actions[self.plan.action]:
                    self.confirm()
                    return True
                if key in (Gdk.KEY_e, Gdk.KEY_m):
                    name = 'exe' if key == Gdk.KEY_e else 'msi'
                    self.choose(self.assoc[name], name)
                    return True
            return False

    def activate(app):
        panel = app.get_active_window() or Panel(app)
        panel.present()

    app = Gtk.Application(application_id='org.nekoos.WindowsPanel', flags=Gio.ApplicationFlags.FLAGS_NONE)
    app.connect('activate', activate)
    raise SystemExit(app.run([]))


if __name__ == '__main__':
    main()
