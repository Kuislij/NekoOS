"""A view opened from the Steam card. Steam remains the only game manager."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import threading

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

import game_choice as choice
import game_sources as sources

TITLE = 'Версия игры — Steam'
CSS = b"""
window.games, .games viewport { background: #f3f6f9; }
.games label { color: #172f42; }
.games .top { background: #112d40; padding: 14px 18px; }
.games .top label { color: white; }
.games .top .sub { color: #c1d9e8; }
.games .top button { background: #244960; border-color: #537087; text-shadow: none; }
.games .top button:hover { background: #346077; }
.games .card { background: white; border-radius: 10px; border: 1px solid #dce5eb; padding: 14px; }
.games .advice { background: #ddf2ef; border-radius: 10px; border: 1px solid #cce4de; padding: 14px; }
.games .advice label { color: #125755; }
.games .title { font-weight: bold; font-size: 15pt; }
.games .head { font-weight: bold; font-size: 11pt; }
.games .sub { color: #496376; }
.games .alert { color: #844717; }
.games .tag { color: #126766; font-size: 9pt; font-weight: bold; }
.games button, .games entry { border-radius: 6px; padding: 5px 10px; }
.games .go { background: #126766; color: white; border-color: #126766; text-shadow: none; }
.games .go label { color: white; }
.games .go:hover { background: #085352; }
.games .go:disabled { background: #638583; }
"""


def style(widget, kind):
    if kind:
        widget.get_style_context().add_class(kind)
    return widget


def box(horizontal=False, gap=8, pad=0, kind=''):
    widget = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL if horizontal else Gtk.Orientation.VERTICAL, spacing=gap)
    if not kind:
        widget.set_border_width(pad)
    return style(widget, kind)


def add(parent, widget, grow=False):
    parent.pack_start(widget, grow, True, 0)
    return widget


def label(text, kind='', width=65):
    widget = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=width)
    widget.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    return style(widget, kind)


def button(text, action, primary=False):
    widget = Gtk.Button.new_with_label(text)
    widget.connect('clicked', lambda *_: action())
    return style(widget, 'go' if primary else '')


def combo(items, active):
    widget = Gtk.ComboBoxText()
    for key, text in items.items():
        widget.append(key, text)
    widget.set_active_id(active)
    return widget


def line(parent, title, child):
    row = add(parent, box(True))
    add(row, label(title, width=28), True)
    add(row, child)
    return child


def field(parent, title, current, limit, tip):
    entry = Gtk.Entry(max_length=limit, text=current, placeholder_text=tip, width_chars=29)
    return line(parent, title, entry)


def page(parent, pad):
    scroll = add(parent, Gtk.ScrolledWindow(), True)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    content = box(pad=pad, gap=12)
    scroll.add(content)
    return content


def dialog(parent, title, action, height=440):
    result = Gtk.Dialog(title=title, transient_for=parent, modal=True, destroy_with_parent=True)
    style(result, 'games')
    result.add_buttons('Отмена', Gtk.ResponseType.CANCEL, action, Gtk.ResponseType.ACCEPT)
    result.set_default_response(Gtk.ResponseType.CANCEL)
    result.set_default_size(580, min(height, max(360, parent.get_allocated_height() - 12)))
    result.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
    return result, page(result.get_content_area(), 16)


def warn(parent, text):
    msg = Gtk.MessageDialog(transient_for=parent, modal=True, buttons=Gtk.ButtonsType.CLOSE,
                            message_type=Gtk.MessageType.INFO, text=text)
    msg.run()
    msg.destroy()


def setting_text(item):
    if item is None:
        return 'Не записано'
    suffix = ' · ' + item['setting'] if item['setting'] else ''
    return choice.SETTINGS[item['method']] + suffix


SPACE_ISSUES = {
    'readonly': 'Только чтение',
    'noexec': 'Запуск запрещён на этом диске',
    'denied': 'Нет прав на запись или вход в папку',
    'noinodes': 'Нет места для новых файлов',
    'unprepared': 'Библиотека ещё не создана. Откройте Steam',
    'missing': 'Нет доступа. Проверьте подключение диска и права на папку',
}


def space_result(row, need, unit):
    free = row['free']
    if free is None:
        return SPACE_ISSUES[row['state']], 'alert'
    message = 'Свободно ' + sources.space_amount(free, unit)
    if row['state'] != 'ok':
        return message + '  ·  ' + SPACE_ISSUES[row['state']], 'alert'
    if not free:
        return message + '  ·  Диск заполнен', 'alert'
    if need is None:
        return message, 'head'
    if free < need:
        return message + '  ·  Не хватает ' + sources.space_amount(need - free, unit, shortage=True), 'alert'
    if free - need < 1:
        return message + '  ·  Без запаса', 'alert'
    return message + '  ·  Останется ' + sources.space_amount(free - need, unit), 'head'


class SpaceDialog(Gtk.Dialog):
    """Refresh only on request. Closing the window never waits for a removable drive."""

    def __init__(self, parent):
        super().__init__(title='Место для игры', transient_for=parent, modal=True, destroy_with_parent=True)
        self.owner = parent
        self.live = True
        self.rows = []
        self.connect('destroy', self.closed)
        self.connect('key-press-event', self.keys)
        style(self, 'games')
        self.set_default_size(580, min(444, max(320, parent.get_allocated_height() - 12)))
        self.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        self.refresh = self.add_button('Обновить (F5)', Gtk.ResponseType.APPLY)
        self.add_button('Закрыть', Gtk.ResponseType.CLOSE)
        self.connect('response', self.respond)
        content = page(self.get_content_area(), 14)
        line = add(content, box(True))
        add(line, label('Нужно на диске', 'head'), True)
        self.size = add(line, Gtk.Entry(width_chars=14, placeholder_text='Например, 12,5'))
        self.units = add(line, combo({k: k for k in sources.SPACE_UNITS}, 'ГиБ'))
        self.units.set_tooltip_text('1 ГиБ = 1024 МиБ. 1 ГБ = 1000 МБ.')
        self.size.connect('changed', self.render)
        self.units.connect('changed', self.render)
        self.tip = add(content, label(''))
        self.cards = add(content, box())
        self.note = add(content, label('', 'alert'))
        add(content, label('Выберите диск в Steam и оставьте запас на обновления. В виртуальной машине '
                           'проверьте также свободное место на компьютере.', 'sub'))
        self.show_all()
        self.size.grab_focus()
        self.scan()

    def respond(self, _, response):
        if response == Gtk.ResponseType.APPLY:
            self.scan()
        else:
            self.destroy()

    def closed(self, *_):
        self.live = False

    def keys(self, _, event):
        if event.keyval == Gdk.KEY_F5:
            self.scan()
            return True
        return False

    def scan(self):
        if self.owner.reading_space:
            return
        self.owner.reading_space = True
        self.owner.space_button.set_sensitive(False)
        self.refresh.set_sensitive(False)
        self.size.grab_focus_without_selecting()
        self.rows.clear()
        for child in self.cards.get_children():
            child.destroy()
        self.note.set_text('Проверяю диски…')
        self.note.show()
        self.render()

        def read():
            try:
                rows, skipped = sources.library_space()
            except sources.LOCAL_ERRORS:
                rows, skipped = [], True
            GLib.idle_add(self.finish, rows, skipped)

        threading.Thread(target=read, daemon=True).start()

    def finish(self, rows, skipped):
        self.owner.reading_space = False
        if not self.owner.live:
            return False
        self.owner.space_button.set_sensitive(not self.owner.fetching)
        if not self.live:
            return False
        self.refresh.set_sensitive(True)
        self.note.set_text('Не удалось прочитать все библиотеки Steam.' if skipped else '')
        self.note.set_visible(skipped)
        for index, row in enumerate(rows, 1):
            card = add(self.cards, box(gap=5, kind='card'))
            name = add(card, Gtk.Label(label=f"{index}  ·  {row['name']}", xalign=0,
                                       ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=55))
            name.set_tooltip_text(row['name'])
            status = add(card, label(''))
            status.set_selectable(True)
            self.rows.append((row, status))
            if row['shared']:
                add(card, label(f"Общее место с библиотекой {row['shared']}. Объёмы не складываются.", 'sub'))
        self.render()
        self.cards.show_all()
        return False

    def render(self, *_):
        unit = self.units.get_active_id()
        try:
            need = sources.required_space(self.size.get_text(), unit)
        except ValueError:
            need = None
            self.tip.set_text('Введите положительное число с точностью до трёх знаков после запятой.')
            style(self.tip, 'alert')
        else:
            self.tip.set_text('Введите размер установки из Steam. Загрузка может быть меньше.')
            self.tip.get_style_context().remove_class('alert')
        for row, label in self.rows:
            message, kind = space_result(row, need, unit)
            for css in ('head', 'alert'):
                label.get_style_context().remove_class(css)
            style(label, kind)
            label.set_text(message)


class GameWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=TITLE, icon_name='steam')
        display = self.get_display()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        self.set_default_size(min(774, area.width - 30), min(710, area.height - 70))
        self.set_position(Gtk.WindowPosition.CENTER)
        self.connect('key-press-event', self.keys)
        self.connect('destroy', self.closed)
        self.serial = 0
        self.live = True
        self.record = self.stamp = None
        self.local = {}
        self.refresh = None
        self.fetching = False
        style(self, 'games')
        root = box(gap=0)
        self.add(root)
        intro = add(root, box(True, 12, 15, 'top'))
        tag = add(intro, box(gap=3), True)
        add(tag, label('Как запустить игру', 'title'))
        add(tag, label('Приложения NekoOS   /   Steam', 'sub'))
        self.reading_space = False
        self.space_button = add(intro, button('Место на диске', self.space))
        self.space_button.set_tooltip_text('Проверить место в библиотеках Steam   Ctrl+D')
        add(intro, button('Как сравнить', self.instructions))
        outer = add(root, box(pad=14, gap=6))
        row = add(outer, box(True))
        self.entry = add(row, Gtk.Entry(max_length=1024, placeholder_text='Ссылка на игру или AppID, например 620'), True)
        self.entry.connect('activate', lambda *_: self.select())
        self.entry.connect('changed', self.edited)
        self.library = add(row, button('Из библиотеки', self.pick))
        self.fetch = add(row, button('Проверить в Steam', self.lookup, True))
        self.fetch.set_tooltip_text('Запросить у магазина сведения только об этой игре   Ctrl+R')
        self.notice = add(outer, label('', 'sub', 85))
        self.body = page(root, 14)
        self.redraw()
        self.show_all()
        self.entry.grab_focus()

    def closed(self, *_):
        self.live = False

    def keys(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if event.keyval == Gdk.KEY_F5 and self.record:
            self.pick(refresh=True)
            return True
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            actions = {Gdk.KEY_l: self.focus_query, Gdk.KEY_r: self.lookup, Gdk.KEY_i: self.pick,
                       Gdk.KEY_h: self.instructions, Gdk.KEY_d: self.space}
            if self.record:
                actions.update({Gdk.KEY_1: lambda: self.trial('linux'), Gdk.KEY_2: lambda: self.trial('proton'),
                                Gdk.KEY_m: self.settings, Gdk.KEY_k: self.gpu,
                                Gdk.KEY_Cyrillic_el: self.gpu})
            action = actions.get(Gdk.keyval_to_lower(event.keyval))
            if action:
                action()
                return True
        return False

    def focus_query(self):
        self.entry.grab_focus()
        self.entry.select_region(0, -1)

    def edited(self, *_):
        self.serial += 1
        if self.record:
            self.record = self.stamp = None
            self.redraw()
        self.notice.set_text('Enter — открыть локальные записи. Кнопка проверки передаст Steam только AppID.')

    def select(self):
        try:
            key = sources.appid(self.entry.get_text())
            if self.record and self.record['appid'] == key:
                return key
            self.record, self.stamp = choice.read(key)
        except ValueError as exc:
            self.notice.set_text(str(exc))
            return None
        except OSError:
            self.notice.set_text('Проверьте права на личную папку записей. Данные не изменены.')
            return None
        self.redraw()
        return key

    def busy(self, active):
        self.fetching = active
        self.library.set_sensitive(not active)
        self.fetch.set_sensitive(not active)
        if self.refresh is not None:
            self.refresh.set_sensitive(not active)
        self.space_button.set_sensitive(not active and not self.reading_space)

    def space(self):
        if not self.fetching and not self.reading_space:
            SpaceDialog(self)

    def pick(self, *, refresh=False):
        if self.fetching or (refresh and not self.record):
            return
        key = self.record['appid'] if refresh else None
        serial = self.serial
        self.busy(True)
        previous = self.notice.get_text()
        self.notice.set_text('Читаю записи библиотек Steam…')

        def finish(entries, skipped):
            if not self.live:
                return False
            self.busy(False)
            if serial == self.serial:
                if key:
                    self.remember_scan(entries, key)
                    self.redraw()
                else:
                    self.notice.set_text(previous)
                    self.choose(entries, skipped)
            return False

        def scan():
            try:
                entries, skipped = sources.local_games()
            except sources.LOCAL_ERRORS:
                entries, skipped = [], True
            GLib.idle_add(finish, entries, skipped)

        threading.Thread(target=scan, daemon=True).start()

    def remember_scan(self, entries, key):
        self.local = {item['id']: item for item in entries}
        if key and key not in self.local:
            # Missing drive, unreadable or conflicting records. Never reuse the old BuildID.
            self.local[key] = dict(id=key, installation=dict(phase='missing'))

    def choose(self, entries, skipped):
        if not entries:
            self.remember_scan([], self.record['appid'] if self.record else None)
            self.redraw()
            self.notice.set_text('Не удалось прочитать все записи. Вставьте ссылку или AppID.' if skipped else
                                 'В библиотеках Steam нет доступных записей. Вставьте ссылку или AppID.')
            return
        view, info = dialog(self, 'Записи Steam на диске', 'Выбрать', 272)
        add(info, label('Библиотеки Steam. В списке могут быть инструменты и неполные загрузки.'))
        titles = {}
        for item in entries:
            state = item.get('installation')
            suffix = ''
            if choice.pending(state):
                suffix = '  ·  на паузе' if state['phase'] == 'paused' else '  ·  проверить'
            titles[item['id']] = f"{item['name'][:30]}  ·  {item['id']}{suffix}"
        items = combo(titles, entries[0]['id'])
        add(info, items)
        if skipped:
            add(info, label('Часть записей недоступна или расходится. Можно ввести AppID вручную.', 'alert'))
        # Choosing a record only reads local notes. Settings still default to Cancel.
        view.set_default_response(Gtk.ResponseType.ACCEPT)
        view.show_all()
        view.get_widget_for_response(Gtk.ResponseType.ACCEPT).grab_focus()
        ok = view.run() == Gtk.ResponseType.ACCEPT
        key = items.get_active_id()
        view.destroy()
        if ok and key:
            self.remember_scan(entries, key)
            # Gtk.Entry need not emit "changed" when the same AppID is selected
            # after an update. Refresh the build without losing the store lookup.
            if self.record and self.record['appid'] == key:
                self.redraw()
            else:
                self.entry.set_text(key)
                self.select()

    def lookup(self):
        if self.fetching:
            return
        key = self.select()
        if not key:
            return
        serial = self.serial
        self.busy(True)
        self.notice.set_text('Запрашиваю список платформ у магазина Steam…')

        def finish(game, error):
            if not self.live:
                return False
            self.busy(False)
            if serial != self.serial or not self.record:
                return False
            if error:
                self.notice.set_text(error)
            else:
                self.record['store'] = game
                self.redraw()
            return False

        def query():
            try:
                game = sources.fetch(key)
            except ValueError as error:
                GLib.idle_add(finish, None, str(error))
            else:
                GLib.idle_add(finish, game, None)

        threading.Thread(target=query, daemon=True).start()

    def commit(self, record):
        try:
            stamp = choice.save(record, self.stamp)
        except (ValueError, OSError) as exc:
            warn(self, str(exc) if isinstance(exc, ValueError) else 'Не удалось сохранить запись в личной папке.')
            return False
        self.record, self.stamp = record, stamp
        self.redraw()
        return True

    def redraw(self):
        self.refresh = None
        for child in self.body.get_children():
            child.destroy()
        if not self.record:
            self.notice.set_text('Enter — открыть локальные записи. Кнопка проверки передаст Steam только AppID.')
            start = add(self.body, box(pad=18, kind='card'))
            add(start, label('С какой версии начать', 'title'))
            add(start, label('Вставьте ссылку на игру из магазина Steam или выберите её из библиотеки. '
                             'Проверить платформы можно ещё до установки.'))
            for title, detail in (
                    ('01    Доступные версии', 'Узнайте, что предлагает разработчик и что пишут игроки.'),
                    ('02    Один обычный запуск', 'Проверьте звук, управление, сохранение и нужный режим сети.'),
                    ('03    По желанию', 'Если есть проблема, сравните второй вариант и запишите, как вернуться.')):
                add(start, Gtk.Separator())
                add(start, label(title, 'tag'))
                add(start, label(detail, 'sub'))
            add(self.body, label('Загрузка и запуск остаются в Steam. Центр не меняет свойства игр.', 'sub'))
        else:
            self.show_game()
        self.body.show_all()

    def show_game(self):
        record = self.record
        key, store = record['appid'], record['store']
        local = self.local.get(key, {})
        build = local.get('build', '')
        name = (store or local).get('name', 'Игра в Steam')
        self.notice.set_text(f"AppID {key}" + (f'    ·    BuildID на диске {build}' if build else '')
                             + '    ·    Сведения магазина не подтверждают запуск')
        panel = add(self.body, box(pad=13, kind='advice'))
        add(panel, label(name, 'title'))
        state = local.get('installation')
        if local:
            row = add(panel, box(True))
            detail = add(row, label(sources.status_text(local), 'alert' if choice.pending(state) else 'tag', 52), True)
            detail.set_selectable(True)
            self.refresh = add(row, button('Обновить (F5)', lambda: self.pick(refresh=True)))
            self.refresh.set_tooltip_text('Прочитать текущую запись с диска без запроса в магазин')
            self.refresh.set_sensitive(not self.fetching)
        suggested, why = choice.recommend(record, build, installation=state)
        if suggested:
            add(panel, label('Рекомендация   ·   ' + choice.MODES[suggested], 'head'))
        add(panel, label(why))
        flags = add(panel, box(True))
        online = Gtk.CheckButton.new_with_label('Нужна сетевая игра')
        online.set_active(record['online'])
        online.connect('toggled', self.online)
        add(flags, online, True)
        add(flags, Gtk.LinkButton.new_with_label(f'https://store.steampowered.com/app/{key}/', 'Магазин ↗'))
        add(flags, Gtk.LinkButton.new_with_label(f'https://www.protondb.com/app/{key}', 'Отзывы ProtonDB ↗'))
        columns = add(self.body, box(True, 12))
        columns.set_homogeneous(True)
        for mode, title in choice.MODES.items():
            trial = record['trials'][mode]
            card = add(columns, box(pad=12, kind='card'), True)
            add(card, label(title, 'head', 31))
            if store:
                exists = store['linux' if mode == 'linux' else 'windows']
                text = 'Указана в Steam' if exists else 'В Steam не указана'
                add(card, label(text + ' · ' + store['checked'], 'sub', 30))
            else:
                add(card, label('Магазин не проверен', 'sub', 30))
            verdict, note = choice.outcome(trial, record['online'], build, installation=state)
            add(card, label(note, 'alert' if verdict in ('stale', 'fail') else 'tag', 30))
            if trial['checked']:
                add(card, label('Ваша отметка · ' + trial['checked'], 'sub', 30))
            summary = choice.summarize(trial)
            if any(row['software'] for row in trial['runs']):
                add(card, label('Программная отрисовка', 'alert', 30))
            add(card, label(summary or 'Нет замеров кадров', 'sub', 31), True)
            add(card, button('Мой результат', lambda m=mode: self.trial(m)))
        action = add(self.body, box(pad=12, kind='card'))
        add(action, label('Свойства игры в Steam', 'head'))
        selected = record['current']
        if selected:
            add(action, label('Ваша запись   ·   ' + setting_text(selected)))
        else:
            add(action, label('Сначала попробуйте штатный запуск. Можно записать настройку для возврата.', 'sub'))
        row = add(action, box(True))
        add(row, button('Как выбрать в Steam', self.settings, True))
        add(row, button('Видеокарта', self.gpu)).set_tooltip_text('Проверить видеокарту этой игры   Ctrl+K')
        if record['previous']:
            add(row, button('Как вернуть', lambda: self.settings(True)))
        add(self.body, label('Отзывы относятся к другим компьютерам. Личные отметки сохраняются только здесь. '
                             'Проверка платформ отправляет в Steam один AppID.', 'sub', 84))

    def gpu(self):
        if not self.record:
            return
        try:
            Gio.Subprocess.new(['/usr/local/bin/neko-graphics', '--game', self.record['appid']],
                               Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.notice.set_text('Не удалось открыть «Графику NekoOS». Проверьте игровой профиль.')

    def online(self, widget):
        record = deepcopy(self.record)
        record['online'] = widget.get_active()
        if not self.commit(record):
            self.redraw()

    def settings(self, restore=False):
        record = deepcopy(self.record)
        selected = record['previous' if restore else 'current']
        title = 'Возврат к прежней настройке' if restore else 'Выбор в Steam'
        view, info = dialog(self, title, 'Записать мой выбор', 558)
        add(info, label('Только для этой игры', 'head'))
        add(info, label('1. Завершите игру. Сделайте копию сохранений и проверьте Steam Cloud. '
                        'При смене версии Steam может заново загрузить файлы.'))
        add(info, label('2. В Steam откройте «Библиотека» → игра → ⚙ → «Свойства» → «Совместимость».'))
        add(info, label('3. Для штатного выбора снимите принудительный режим. Для Windows выберите '
                        'доступную версию Proton. Для Linux при наличии сборки проверьте выбор Steam '
                        'или подходящий Steam Linux Runtime. Штатный вариант тоже может использовать Proton.'))
        if restore:
            add(info, label('Верните в Steam   ·   ' + setting_text(selected), 'head'))
        else:
            add(info, label('Сначала запишите исходную настройку. После смены запишите новую. '
                            'Предыдущая останется доступна для возврата.', 'sub'))
        mode = line(info, 'Режим', combo(choice.SETTINGS, selected['method'] if selected else 'auto'))
        value = field(info, 'Название в Steam', selected['setting'] if selected else '', 80, 'Как в списке Steam')
        value.set_sensitive(mode.get_active_id() != 'auto' and not restore)
        mode.set_sensitive(not restore)
        mode.connect('changed', lambda m: value.set_sensitive(m.get_active_id() != 'auto'))
        confirm = add(info, Gtk.CheckButton.new_with_label('Я проверил эту настройку в Steam'))
        add(info, label('Кнопка сохраняет запись в NekoOS. Свойства игры меняются только в Steam.', 'sub'))
        view.set_response_sensitive(Gtk.ResponseType.ACCEPT, False)
        confirm.connect('toggled', lambda w: view.set_response_sensitive(Gtk.ResponseType.ACCEPT, w.get_active()))
        view.show_all()
        while view.run() == Gtk.ResponseType.ACCEPT:
            try:
                choice.remember(record, mode.get_active_id(), value.get_text())
            except ValueError as exc:
                warn(view, str(exc))
                continue
            self.commit(record)
            break
        view.destroy()

    def instructions(self):
        view, info = dialog(self, 'Сравнение в Steam', 'Скопировать параметры', 540)
        add(info, label('Сравнение по желанию', 'head'))
        add(info, label('Начните с обычного запуска. Если всё устраивает, вторую сборку скачивать незачем. '
                        'Если издатель запрещает оверлеи, пропустите измерение. Ограничения обходить нельзя.'))
        add(info, label('1. Сохраните прежние параметры запуска в свойствах игры. При пустом поле '
                        'можно временно вставить строку ниже. Не затирайте свои параметры.'))
        code = add(info, label(choice.LOG_OPTIONS, 'tag'))
        code.set_selectable(True)
        add(info, label('2. После прогрева нажмите левый Shift + F2 в начале воспроизводимой сцены. '
                        'MangoHud запишет 45 секунд в домашнюю папку. Автоматическая отправка отключена.'))
        add(info, label('3. Восстановите параметры запуска. Откройте «Мой результат» и добавьте CSV '
                        'без суффикса _summary. Укажите BuildID, среду, сцену и настройки. '
                        'Для вывода нужны хотя бы два повтора на вариант.'))
        add(info, label('Выше FPS означает больше кадров в секунду. P99 показывает время, за которое '
                        'успевают отрисоваться 99 % кадров. Меньшее время и редкие скачки обычно ощущаются плавнее.'))
        add(info, label('Записывайте только свои результаты. Проверяйте поддержку онлайна у издателя. '
                        'На ProtonDB сверяйте дату, GPU, версию Proton и режим игры.', 'sub'))
        view.show_all()
        if view.run() == Gtk.ResponseType.ACCEPT:
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clipboard.set_text(choice.LOG_OPTIONS, -1)
            clipboard.store()
        view.destroy()

    def trial(self, mode):
        record = deepcopy(self.record)
        item = record['trials'][mode]
        old = deepcopy(item)
        view, info = dialog(self, 'Мой результат — ' + choice.MODES[mode], 'Сохранить', 650)
        add(info, label('Что получилось в этой игре', 'head'))
        add(info, label('Оставьте неизвестные пункты без оценки. Журналы необязательны.', 'sub'))
        checks = {}
        for key, name in choice.CHECKS.items():
            options = {k: v for k, v in choice.STATES.items()
                       if k != 'na' or key in ('audio', 'save', 'online')}
            checks[key] = line(info, name, combo(options, item['checks'][key]))
        local = self.local.get(record['appid'], {})
        build = local.get('build', '')
        if choice.pending(local.get('installation')):
            build = ''
            add(info, label('Номер сборки нужно уточнить в Steam. Автоподстановка отключена.', 'alert'))
        if build and item['checked'] and item['build'] != build:
            add(info, label('На диске другая сборка. Начните новую проверку или оставьте старую запись.', 'alert'))
        number = field(info, 'BuildID в Steam', item['build'] if item['checked'] else build, 20, 'Номер сборки игры')
        runtime = field(info, 'Версия среды', item['runtime'], 80, 'Версия Proton или Linux Runtime')
        scene = field(info, 'Сцена и параметры', item['scene'], 100, 'Мост, 1080p, высокие, без лимита')
        add(info, Gtk.Separator())
        add(info, label('Кадры MangoHud', 'head'))
        summary = add(info, label(''))
        row = add(info, box(True))
        load = add(row, button('Добавить CSV', lambda: self.import_run(view, record, mode, refresh)))
        clear = add(row, button('Убрать замеры', lambda: reset()))
        measured = add(info, Gtk.CheckButton.new_with_label('Условия для обеих версий совпадают'))
        measured.set_active(item['measured'])
        add(info, label('После прогрева на одной физической карте и драйвере, с одинаковым питанием, '
                        'сценой, разрешением и настройками. Заголовка CSV для этого недостаточно.', 'sub'))
        add(info, label('Останутся только ваши отметки, сводка и отпечатки журналов. '
                        'Файлы на диске не изменятся.', 'sub'))
        cleared = False

        def reset():
            nonlocal cleared
            cleared = True
            item['runs'].clear()
            measured.set_active(False)
            refresh()

        def refresh():
            load.set_sensitive(len(item['runs']) < 3)
            clear.set_sensitive(bool(item['runs']))
            text = choice.summarize(item) or 'Можно добавить до трёх записей одной сцены.'
            if any(row['software'] for row in item['runs']):
                text += '\nПрограммная отрисовка. Эти записи исключены из сравнения.'
            summary.set_text(text)

        refresh()
        view.show_all()
        while view.run() == Gtk.ResponseType.ACCEPT:
            values = dict(build=number.get_text().strip(), runtime=runtime.get_text().strip(),
                          scene=scene.get_text().strip())
            if old['runs'] and not cleared and any(old[k] != v for k, v in values.items()):
                warn(view, 'Перед сменой условий уберите прежние замеры и сделайте новую запись.')
                continue
            if any(not c.isdecimal() or not c.isascii() for c in values['build']):
                warn(view, 'BuildID состоит из цифр. Можно оставить поле пустым.')
                continue
            item.update(**values, checks={k: v.get_active_id() for k, v in checks.items()},
                        measured=measured.get_active(), checked=date.today().isoformat())
            if self.commit(record):
                break
        view.destroy()

    def import_run(self, parent, record, mode, refresh):
        chooser = Gtk.FileChooserDialog(title='Выберите журнал MangoHud', transient_for=parent,
                                        action=Gtk.FileChooserAction.OPEN, modal=True)
        chooser.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Прочитать', Gtk.ResponseType.ACCEPT)
        chooser.set_local_only(True)
        chooser.set_current_folder(str(Path.home()))
        ext = Gtk.FileFilter()
        ext.set_name('MangoHud · CSV')
        ext.add_pattern('*.csv')
        chooser.add_filter(ext)
        result = chooser.run()
        filename = chooser.get_filename()
        chooser.destroy()
        if result == Gtk.ResponseType.ACCEPT and filename:
            try:
                choice.add_run(record, mode, choice.analyze(filename, record=record))
                refresh()
            except ValueError as exc:
                warn(parent, str(exc))
            except OSError:
                warn(parent, 'Не удалось прочитать файл. Выберите свой локальный журнал.')


def run():
    app = Gtk.Application(application_id='org.nekoos.Apps.Steam', flags=Gio.ApplicationFlags.FLAGS_NONE)

    def activate(application):
        existing = application.get_active_window()
        if existing:
            existing.present()
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        GameWindow(application).present()

    app.connect('activate', activate)
    return app.run([])
