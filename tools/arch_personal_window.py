"""Small GTK launcher for the personal VM. It runs in the owner's Linux session."""
import os
from pathlib import Path
import subprocess
import threading

import arch_personal as personal
import arch_personal_vm as wire
import arch_storage as storage
import arch_vm as vm

TITLE = 'Личная NekoOS'
LOCALES = {'ru_RU.UTF-8': 'Русский', 'en_US.UTF-8': 'English'}
ROLES = {'standard': 'Обычный пользователь', 'admin': 'Администратор'}
STYLE = b"""
#surface { background: #f5f7fa; color: #172f40; }
#mast { background: #192f41; padding: 18px 24px; }
#mast label { color: #f2fbfb; }
#mast .subtle { color: #b7d7d4; }
#surface .heading { font-size: 15pt; font-weight: 700; }
#fields { padding: 18px 26px 8px; }
#fields label { color: #172f40; }
#fields entry, #fields combobox button { min-height: 34px; }
#fields combobox button label { color: @theme_fg_color; }
#fields .subtle { color: #456074; }
#surface #actions { padding: 10px 26px 20px; }
#actions label { color: #365266; }
#actions label.problem { color: #992e20; }
#start { background: #07695e; color: white; border: 0; border-radius: 6px; padding: 6px 16px; min-height: 28px; }
#start label { color: white; font-weight: bold; text-shadow: none; }
#start:hover { background: #08554e; }
#start:disabled { background: #758e98; }
#start:focus { outline-color: #b2ede4; }
"""


def validate(login, language, role, first, repeated):
    try:
        account = wire.person(login, language, role)
    except RuntimeError:
        if login in {'neko', 'root', 'nobody', 'daemon', 'lightdm'}:
            raise ValueError('Это системное имя. Выберите другой логин.') from None
        raise ValueError('Начните с буквы a–z. Дальше допустимы a–z, 0–9, _ и -.') from None
    if first != repeated:
        raise ValueError('Пароли различаются. Введите их ещё раз.')
    try:
        return account, wire.secret_bytes(first)
    except RuntimeError:
        raise ValueError('Нужно от 12 до 128 байт. Уберите двоеточие, управляющие знаки и пробелы по краям.') from None


def inspect(root, name, games=False):
    """Only choose a view here. The VM manager checks the disks again under lock."""
    folder = personal.destination(root, name)
    if os.path.lexists(folder):
        vm.safe_directory(folder)
        vm.safe_regular(folder / personal.ACCOUNT, writable=True)
        record = vm.read_json(folder / personal.ACCOUNT)
        wire.identity(record)
        vm.safe_regular(folder / 'state.json', writable=True)
        if games:
            personal.require(personal.manager_for(root, name, 30).games_profile(), 'Wrong gaming profile')
        return 'run', record
    template = root / (personal.GAMES_TEMPLATE if games else personal.TEMPLATE)
    if not os.path.lexists(template):
        return 'build', None
    vm.safe_directory(template)
    for f in ('SHA256SUMS', 'system-template.img', 'snapshot.txt'):
        vm.safe_regular(template / f)
    # Older templates have no locker. Offer to rebuild before requesting
    # a password. Existing profiles are handled above and stay in place.
    lock = template / 'packages.lock'
    vm.safe_regular(lock)
    if not personal.supports_new_profile(vm.sha256_file(lock), games):
        return 'build', None
    return 'create', None


def home_choices():
    choices = {}
    for gib in personal.GAME_HOME_GIB:
        budget = storage.required_bytes(home_bytes=personal.home_capacity(True, gib)) // storage.GIB
        choices[str(gib)] = f'{gib} ГиБ   ·   нужно {budget} ГиБ с системой'
    return choices


def problem(error):
    # Host and guest diagnostics can contain paths. Do not copy raw output into
    # a widget, log or clipboard. The CLI remains available for diagnosis.
    if isinstance(error, storage.InsufficientSpace):
        targets = []
        if error.linux:
            targets.append('в Linux')
        if error.windows:
            targets.append('на диске Windows с WSL')
        return f'Нужно {error.required_gib:g} ГиБ. Мало места ' + ' и '.join(targets) + '.'
    message = str(error)
    for marker, text in (
        ('NAME_TAKEN', 'Это имя уже занято в Linux. Выберите другой логин.'),
        ('CREDENTIAL_DRIFT', 'У этой копии системы другой пароль. Вернитесь к текущему поколению.'),
        ('already exists', 'Профиль уже создан. Закройте и снова откройте это окно.'),
        ('busy', 'Диски заняты. Выключите другую копию NekoOS и повторите попытку.'),
        ('locked', 'Уже идёт другая операция. Дождитесь её завершения.'),
        ('checksum', 'Нарушена целостность шаблона. Заново соберите личный образ.'),
        ('space', 'Для операции мало места. Проверьте раздел с Ubuntu WSL.'),
        ('Timed out', 'Истекло время ожидания экрана входа. Проверьте состояние профиля.'),
    ):
        if marker.lower() in message.lower():
            return text
    return 'Операция не завершена. Проверьте состояние профиля и инструкцию в docs/personal-profile.md.'


class Window:
    def __init__(self, root, name, timeout, games=False):
        self.root, self.name, self.timeout = root, name, timeout
        self.games = games
        self.home_gib = str(personal.GAME_HOME_GIB[0])
        self.busy = False
        css = Gtk.CssProvider()
        css.load_from_data(STYLE)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        w = self.window = Gtk.Window(title=TITLE)
        w.set_position(Gtk.WindowPosition.CENTER)
        w.set_default_size(620, -1)
        w.connect('delete-event', lambda *_: self.busy)
        w.connect('destroy', self.closed)
        w.connect('key-press-event', self.key)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.set_name('surface')
        w.add(page)
        mast = Gtk.Box(spacing=18)
        mast.set_name('mast')
        page.pack_start(mast, False, False, 0)
        logo = root / 'arch/airootfs/usr/share/backgrounds/nekoos/neko.svg'
        if logo.is_file():
            image = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(logo), 480, 270, True)
            mast.pack_start(Gtk.Image.new_from_pixbuf(image.new_subpixbuf(205, 95, 70, 65)), False, False, 0)
        banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER)
        self.title = label('', 'heading')
        banner.pack_start(self.title, False, False, 0)
        caption = 'NekoOS    /    Игры    /    ' if games else 'NekoOS    /    '
        banner.pack_start(label(caption + name, 'subtle'), False, False, 0)
        mast.pack_start(banner, True, True, 0)
        self.fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.fields.set_name('fields')
        page.pack_start(self.fields, True, True, 0)
        actions = Gtk.Box(spacing=14)
        actions.set_name('actions')
        page.pack_end(actions, False, False, 0)
        self.notice = label('')
        self.notice.set_width_chars(32)
        self.notice.set_max_width_chars(38)
        self.spinner = Gtk.Spinner()
        self.start = Gtk.Button()
        self.start.set_name('start')
        self.start.connect('clicked', self.submit)
        actions.pack_start(self.spinner, False, False, 0)
        actions.pack_start(self.notice, True, True, 0)
        actions.pack_end(self.start, False, False, 0)
        self.secret = []
        self.show_page()

    def clear(self):
        for entry in self.secret:
            entry.set_text('')
        self.secret = []

    def closed(self, *_):
        self.clear()
        if Gtk.main_level():
            Gtk.main_quit()

    def key(self, widget, event):
        if event.keyval == Gdk.KEY_Escape and not self.busy:
            widget.close()
            return True
        return False

    def add(self, widget):
        self.fields.pack_start(widget, False, False, 0)

    def form(self):
        self.title.set_text('Создайте свой профиль')
        if self.games:
            self.add(label('Файлы и игры хранятся на отдельном диске. Он растёт по мере записи. '
                           'Проверьте запас места в Ubuntu и на разделе Windows с WSL.'))
        else:
            self.add(label('Система сохранит файлы на отдельном диске. Вход по паролю.'))
        grid = Gtk.Grid(row_spacing=10, column_spacing=22)
        self.add(grid)
        self.login = Gtk.Entry(max_length=31, placeholder_text='Например, andrei')
        self.language, self.role = choices(LOCALES), choices(ROLES)
        self.secret = [Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD) for _ in range(2)]
        rows = [('_Логин', self.login), ('_Язык системы', self.language), ('П_рава', self.role)]
        if self.games:
            self.disk_size = choices(home_choices())
            self.disk_size.set_active_id(self.home_gib)
            rows.append(('_Домашний диск', self.disk_size))
        rows.extend([('_Пароль', self.secret[0]), ('П_овторите пароль', self.secret[1])])
        for row, (text, widget) in enumerate(rows):
            prompt = label(text)
            prompt.set_use_underline(True)
            prompt.set_mnemonic_widget(widget)
            grid.attach(prompt, 0, row, 1, 1)
            widget.set_hexpand(True)
            grid.attach(widget, 1, row, 1, 1)
        self.secret[0].set_placeholder_text('От 12 до 128 байт')
        self.secret[1].connect('activate', self.submit)
        self.add(label('Администратор может менять систему через sudo. У обычного пользователя таких прав нет. '
                       'Диски виртуальной машины не зашифрованы.', 'subtle'))
        self.start.set_label('Создать профиль')
        self.login.grab_focus()

    def show_page(self, notice=''):
        self.clear()
        for child in self.fields.get_children():
            self.fields.remove(child)
        self.action = None
        self.set_notice(notice)
        try:
            self.action, account = inspect(self.root, self.name, self.games)
        except (RuntimeError, ValueError, OSError):
            self.title.set_text('Проверьте профиль')
            self.add(label('Файлы уже существуют, но прочитать их не удалось. Создание поверх них отключено. '
                           'Посмотрите инструкцию в docs/personal-profile.md.'))
            self.start.set_label('Проверить снова')
        if self.action == 'build':
            self.title.set_text('Подготовка системы')
            if self.games:
                self.add(label('В систему войдут загрузчики Steam и Discord из Arch. Каждый клиент можно '
                               'загрузить отдельно после входа. Игры потребуют места в домашней папке.'))
            self.add(label('Сначала нужно собрать образ NekoOS в Ubuntu. Для загрузки пакетов понадобится '
                           'интернет и свободное место на разделе WSL. После сборки выберите логин и пароль.'))
            self.add(label('Существующие виртуальные машины сохранятся.', 'subtle'))
            self.start.set_label('Собрать образ')
        elif self.action == 'create':
            self.form()
        elif self.action == 'run':
            self.title.set_text('Войти как ' + account['login'])
            if self.games:
                self.add(label('В «Приложениях NekoOS» найдите Steam или Discord. Для загрузки оставьте сеть включённой. '
                               '3D-графику в этой VM рисует процессор.'))
            self.add(label(ROLES[account['role']] + '    ·    ' + LOCALES[account['locale']]))
            self.add(label('Введите логин и пароль в окне NekoOS. Чтобы сохранить работу, выключайте систему '
                           'из меню Xfce.'))
            self.offline = Gtk.CheckButton.new_with_mnemonic('Запустить _без сети')
            self.uefi = Gtk.CheckButton.new_with_mnemonic('Использовать _UEFI')
            self.uefi.set_active(True)
            self.add(self.offline)
            self.add(self.uefi)
            self.start.set_label('Запустить NekoOS')
        self.window.set_title(TITLE)
        self.window.show_all()
        self.spinner.hide()
        if self.action == 'create':
            self.login.grab_focus()
        else:
            self.start.grab_focus()
        self.window.resize(620, 1)

    def set_notice(self, text, failed=False):
        css = self.notice.get_style_context()
        (css.add_class if failed else css.remove_class)('problem')
        self.notice.set_text(text)

    def submit(self, *_):
        if self.busy:
            return
        if not self.action:
            self.show_page()
            return
        argv = [self.action]
        if self.games:
            argv.append('--games')
        secret = None
        if self.action != 'build':
            argv += ['--profile', self.name, '--timeout', str(self.timeout)]
        if self.action == 'create':
            try:
                account, secret = validate(self.login.get_text(), self.language.get_active_id(),
                                           self.role.get_active_id(), *(entry.get_text() for entry in self.secret))
            except ValueError as exc:
                self.set_notice(str(exc), failed=True)
                return
            argv += ['--user', account['login'], '--locale', account['locale'], '--role', account['role']]
            if self.games:
                self.home_gib = self.disk_size.get_active_id()
                argv += ['--home-gib', self.home_gib]
            self.clear()
        elif self.action == 'run':
            if self.offline.get_active():
                argv.append('--offline')
            if self.uefi.get_active():
                argv.append('--uefi')
        self.busy = True
        self.fields.set_sensitive(False)
        self.start.set_sensitive(False)
        self.spinner.show()
        self.spinner.start()
        self.set_notice({'create': 'Готовлю отдельные диски и проверяю вход…', 'build': 'Собираю образ в Ubuntu…',
                         'run': 'Запускаю систему…'}[self.action])
        self.window.set_title(TITLE + ' — ' + {'create': 'Создание профиля', 'build': 'Сборка образа',
                                              'run': 'Запуск'}[self.action])
        threading.Thread(target=self.worker, args=(personal.parse(argv), secret)).start()

    def worker(self, args, secret):
        error = ''
        try:
            personal.command(self.root, args, supply=lambda: secret,
                             observe=(lambda session: GLib.idle_add(self.running)) if args.action == 'run' else None)
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            error = problem(exc)
        except Exception:
            error = 'Не удалось завершить операцию. Проверьте профиль в Ubuntu.'
        finally:
            if secret is not None:
                secret[:] = bytes(len(secret))
        GLib.idle_add(self.finish, args.action, error)

    def running(self):
        if self.busy:
            self.set_notice('Система открыта в окне QEMU.')
        return False

    def finish(self, action, error):
        self.spinner.stop()
        self.busy = False
        self.fields.set_sensitive(True)
        self.start.set_sensitive(True)
        self.show_page({'create': 'Профиль готов.', 'run': 'Сеанс завершён.', 'build': 'Образ собран.'}[action])
        if error:
            self.set_notice(error, failed=True)
        return False


def label(text, style=None):
    item = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=62)
    if style:
        item.get_style_context().add_class(style)
    return item


def choices(values):
    field = Gtk.ComboBoxText()
    for key, name in values.items():
        field.append(key, name)
    field.set_active(0)
    return field


def initialize():
    global Gdk, GdkPixbuf, GLib, Gtk
    try:
        import gi
        gi.require_version('Gtk', '3.0')
        gi.require_version('Gdk', '3.0')
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
    except (ImportError, ValueError) as error:
        raise RuntimeError('Установите python3-gi и gir1.2-gtk-3.0 в Ubuntu.') from error
    if not Gtk.init_check()[0]:
        raise RuntimeError('Для запуска окна нужна графическая сессия Linux или WSLg.')


def run(root, name, timeout, *, games=False):
    initialize()
    Window(Path(root), name, timeout, games)
    Gtk.main()
