"""GTK front end for the existing host update manager, run as the VM owner."""
import sys
import threading

import arch_update as update
import arch_update_center as center
from arch_update_center import shared

TITLE = 'Управление NekoOS'
PREPARE = ('update', 'install', 'remove', 'system', 'flatpak')
BUTTONS = {
    'storage': ('Хранилище', 'k'),
    'init': ('Создать VM', 'n'), 'run': ('Запустить NekoOS', 'r'),
    'install': ('Установить LibreWolf', 'i'), 'remove': ('Удалить LibreWolf', 'd'),
    'flatpak': ('Включить Flatpak', 'f'),
    'system': ('Обновить систему', 's'), 'update': ('Подготовить обновление', 'u'),
    'activate': ('Включить копию', 'a'), 'discard': ('Удалить копию', 'x'),
    'rollback': ('Вернуться к резерву', 'b'),
}
PHASES = {
    'inspect': 'Проверяю диски и подпись выпуска…',
    'clean-cache': 'Проверяю выбранный кэш перед удалением…',
    'init': 'Копирую систему и готовлю отдельную домашнюю папку…',
    'run': 'Запускаю NekoOS и проверяю рабочий стол…',
    'running': 'NekoOS запущена. Чтобы вернуться сюда, выключите её через меню Xfce.',
    'recovered': 'Первый запуск не удался. Открыта резервная система с вашими файлами.',
    'rollback': 'Возвращаю предыдущую систему с текущей домашней папкой…',
    'discard': 'Удаляю только подготовленную копию…',
    'activate': 'Проверяю копию и выбираю её для следующего запуска…',
    'review': 'Повторно проверяю план, подпись и свободное место…',
    'source': 'Проверяю исходную систему и домашний диск…',
    'copy': 'Копирую систему и домашнюю папку для проверки…',
    'startup': 'Загружаю временную систему и сверяю версии пакетов…',
    'download': 'Получаю пакеты и проверяю суммы и подписи…',
    'install': 'Применяю изменения пакетов в копии…',
    'shutdown': 'Жду штатного выключения временной системы…',
    'bios': 'Проверяю рабочий стол и приложения в режиме BIOS…',
    'uefi': 'Проверяю рабочий стол и приложения в режиме UEFI…',
    'seal': 'Сверяю диски и целостность копии…',
    'finish': 'Сохраняю результат проверки…',
}
WARNINGS = {
    'disk': 'Диск не прошёл проверку. Сохраните исходные файлы и проверьте состояние системы.',
    'busy': 'Диски заняты. Завершите другую операцию или выключите VM и нажмите F5.',
    'trust': 'Не удалось подтвердить подпись, срок или историю выпуска. Подготовка и включение запрещены.',
    'stale': 'Источник изменился или копия повреждена. Удалите только копию и проверьте план заново.',
    'inventory': 'Состав пакетов отличается от проверенного. Сравните установленные версии с планом.',
    'space': 'Недостаточно места для копии. Освободите место и нажмите F5.',
    'network': 'Архивы недоступны. Проверьте сеть. Для повтора удалите незавершённую копию и подтвердите новый план.',
    'integrity': 'Проверка целостности или доверия к пакету не пройдена. Переход на эту копию заблокирован.',
    'pin': 'Закреплённая версия мешает обновлению. Проверьте LibreWolf и Firefox в центре приложений.',
    'dependency': 'Пакеты или зависимости расходятся с планом. Подготовка остановлена.',
    'changed': 'Состояние изменилось после подтверждения. Сверьте новый план перед повтором.',
    'cancelled': 'Подготовка отменена. Активная система и домашняя папка сохранены.',
    'failed': 'Не удалось завершить действие. Проверьте состояние и журнал в build/logs перед повтором.',
    'closed': 'Сеанс не был штатно завершён. Запрос из VM не принят.',
    'mismatch': 'Запрос не совпал с доступным планом. Проверьте версии и закрепления в центре приложений.',
    'requested': 'План из Xfce совпал с проверенным планом менеджера. Подтвердите подготовку, когда будете готовы.',
}


def problem(error):
    if isinstance(error, (center.Changed, update.cache.Changed)):
        return 'changed'
    if isinstance(error, update.PrepareCancelled):
        return 'cancelled'
    if isinstance(error, update.BootCancelled):
        return 'closed'
    if isinstance(error, update.vm.ImageBusy) or str(error).startswith('Another build or VM is using'):
        return 'busy'
    if isinstance(error, update.PackageFailure):
        if error.code in ('http_unavailable', 'network', 'not_found'):
            return 'network'
        if error.code == 'plan_failed':
            return 'dependency'
        if error.code in ('space', 'pin', 'dependency', 'inventory'):
            return error.code
        return 'integrity'
    return 'failed'


def generation(state, key):
    value = state[key]
    if not value:
        return 'Пока нет'
    record = state['generations'][value]
    try:
        version, packages = shared.current(record)
        browser = 'LibreWolf ' + shared.WOLF[version][0] if 'librewolf' in packages else 'Без LibreWolf'
        if 'flatpak' in packages:
            browser += '  ·  Flatpak'
    except RuntimeError:
        version, browser = 'Локальная версия', 'Состав не подтверждён'
    message = f'{version}  ·  {value[4:12]}\n{browser}'
    if key == 'previous' and (state.get('last_recovery') or {}).get('failed') == value:
        reason = state['last_recovery']['cause']
        message += '\n' + {'interrupted_boot': 'Последняя проверка этой копии прервалась',
                           'graphics_not_ready': 'Не прошла проверка графики',
                           'desktop_not_ready': 'С этой копией был сбой запуска'}[reason]
    return message


def capacity(storage):
    result = f"Свободно в Linux {storage['linux_free_bytes'] / 2**30:.1f} ГиБ"
    host = storage['windows']
    if host:
        result += f"  ·  на {host['volume']} {host['free_bytes'] / 2**30:.1f} ГиБ"
    elif storage['windows_unavailable']:
        result += '  ·  место в Windows неизвестно'
    return result + f"  ·  нужно {storage['required_free_bytes'] / 2**30:g} ГиБ"


def size(value):
    for scale, unit in ((2**30, 'ГиБ'), (2**20, 'МиБ'), (2**10, 'КиБ')):
        if abs(value) >= scale:
            return f'{value / scale:.2f} {unit}'
    return f'{value} Б'


def storage_rows(view):
    roles = {'active': 'Текущая система', 'previous': 'Резерв', 'home': 'Домашняя папка',
             'pending': 'Подготовленная копия', 'scratch': 'Копия домашней папки'}
    disks = [(name, size(view.allocated_bytes[key])) for key, name in roles.items() if key in view.allocated_bytes]
    cache = []
    plan = view.downloads
    if plan and plan['file']:
        cache = [('Занято на диске', size(plan['allocated_bytes'])), ('Лимит', size(plan['capacity_bytes'])),
                 ('Владелец', f"UID {plan['owner_uid']}")]
    return disks, cache


def storage_detail(view):
    plan = view.downloads
    if plan is None:
        return 'Не удалось проверить кэш. Возможно, он занят. Закройте окно и повторите проверку клавишей F5.'
    if plan['file'] is None:
        return 'Кэш загрузок пуст.'
    if 'clean-cache' in view.actions:
        return (f"В Linux освободится до {size(plan['estimated_reclaim_bytes'])}. "
                'Размер файла WSL в Windows может остаться прежним.\n\n'
                'Удалить кэш? Пакеты может потребоваться скачать заново. '
                'Документы, приложения и резерв сохранятся.')
    if view.state['trial']:
        return 'Кэш сохранён до проверки первого запуска выбранной системы.'
    return 'Кэш сохранён для повтора. Сначала включите или удалите подготовленную копию.'


def cleanup_notice(result):
    delta = result['linux_free_change_bytes']
    return 'Кэш удалён. Свободное место в Linux   ' + ('+' if delta > 0 else '') + size(delta)


def description(item):
    text = {'update': 'Обновление', 'install': 'Установка', 'remove': 'Удаление'}[item['operation']]
    version = item['version']
    if item['full_upgrade']:
        version = f"{item['installed_version']} → {version}"
    title = 'поддержки Flatpak' if item['id'] == shared.SUPPORT else 'LibreWolf'
    lines = [f'{text} {title} {version}  ·  Arch / extra']
    if item['id'] == shared.SUPPORT:
        count = len(item['extra_packages'])
        size = item['installed_bytes_including_dependencies'] / 2**20
        lines += [f'Системные пакеты и порталы доступа к файлам. Всего {count + 1} пакетов, {size:.1f} МиБ.',
                  'Приложения из Flathub устанавливаются отдельно в домашнюю папку.']
    if item['full_upgrade']:
        lines.append(f"Вся система   {item['current_snapshot']} → {item['target_snapshot']}")
        lines.append('Также обновятся ' + ', '.join(item['extra_packages']) + '.')
    if item['download_bytes']:
        lines.append(f"Загрузка без кэша {item['download_bytes'] / 2**20:.1f} МиБ.")
    return '\n'.join(lines)


def confirmation(view, action):
    state = view.state
    if action == 'init':
        return ('Создать отдельную управляемую VM из обычной VM или проверенного шаблона? '
                'Понадобятся место для копии и отдельный диск для домашней папки.')
    if action == 'rollback':
        retry = (state.get('last_recovery') or {}).get('failed') == state['previous']
        question = 'Повторно проверить запуск этой копии?' if retry else 'Вернуться к системе?'
        return (question + '\n' + generation(state, 'previous') +
                '\n\nТекущая версия станет резервной. Документы останутся в общей домашней папке.')
    if action == 'discard':
        return ('Удалить только копию ' + state['pending']['id'] +
                '?\n\nАктивная система, резерв и ваши документы сохранятся.')
    if action == 'activate':
        return ('Выбрать проверенную копию ' + state['pending']['id'] +
                ' для следующей загрузки?\n\nТекущая версия станет резервной. '
                'Если рабочий стол не запустится, менеджер попробует вернуть её.')
    if action == 'system':
        detail = 'Обновление всего снимка NekoOS до ' + view.release['snapshot']
        storage = view.plan['storage']
    else:
        item = view.applications[action]
        detail, storage = description(item), item['storage']
    return (detail + '\n\n' + capacity(storage) +
            '\n\nПодготовить и проверить отдельную копию? Текущая версия и резерв останутся на месте. '
            'Домашняя папка и профили сохранятся.')


def overview(view):
    state = view.state
    if not state:
        return 'Первый запуск', 'Понадобится проверенный образ NekoOS с GRUB. Обычная VM останется отдельно.'
    pending = state['pending']
    if pending:
        if 'activate' in view.actions:
            heading = 'Копия проверена в BIOS и UEFI'
            detail = 'Следующий шаг — включить копию для первой загрузки.'
            if 'application' in pending:
                change = shared.transaction(state['generations'][state['active']], pending['release'],
                                            pending['application'])
                detail = description(change)
            else:
                detail = 'Вся система   ' + pending['release']['snapshot']
            if state['previous']:
                detail += '\n\nПри включении понадобится заменить старый резерв. Текущая версия станет новым резервом.'
            return heading, detail
        return ('Копия недоступна для запуска',
                'Чтобы повторить подготовку, удалите эту копию. Ваши файлы и действующая система сохранятся.')
    if state['trial']:
        if state['trial']['phase'] == 'booting':
            return 'Предыдущий запуск прерван', 'При запуске менеджер вернёт резервную систему с текущими файлами.'
        return ('Первая загрузка',
                'Запустите NekoOS. Менеджер проверит ядро, рабочий стол и домашний диск. '
                'Если проверка не пройдёт, он попробует вернуть резервную систему.')
    if view.warning:
        return 'Требуется проверка', 'После устранения причины обновите сведения клавишей F5.'
    if 'update' in view.applications:
        item = view.applications['update']
        return 'Обновление приложений и системы', description(item)
    if view.plan['can_prepare']:
        return ('Доступен новый снимок', 'Можно обновить всю систему до ' + view.release['snapshot'] +
                ' или отдельно установить LibreWolf из текущего снимка.')
    if 'already_active' in view.plan['prepare_blockers']:
        if 'flatpak' in view.actions:
            return ('Доступен дополнительный источник приложений',
                    description(view.applications['flatpak']) + '\n\nЗависимости\n' +
                    ', '.join(view.applications['flatpak']['extra_packages']))
        return 'Установлен текущий выпуск', 'В подписанном каталоге testing нет более нового снимка.'
    return 'Подготовка недоступна', 'Проверьте свободное место и состав системных дисков.'


class Window:
    def __init__(self, manager):
        self.manager = manager
        self.view = None
        self.busy = False
        self.cancel = threading.Event()
        self.window = Gtk.Window(title=TITLE)
        self.window.set_default_size(782, 560)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.set_icon_name('system-software-update')
        self.window.connect('destroy', Gtk.main_quit)
        self.window.connect('delete-event', lambda *_: self.busy)
        self.window.connect('key-press-event', self.key)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=22)
        self.window.add(root)
        row = Gtk.Box(spacing=16)
        root.pack_start(row, False, False, 0)
        name = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row.pack_start(name, True, True, 0)
        name.pack_start(self.label('Система NekoOS', 'heading'), False, False, 0)
        self.channel = self.label('Управляемая VM', 'dim-label')
        name.pack_start(self.channel, False, False, 0)
        storage = Gtk.Button.new_with_label(BUTTONS['storage'][0])
        storage.set_tooltip_text('Ctrl+K')
        storage.set_no_show_all(True)
        storage.connect('clicked', lambda *_: self.choose('storage'))
        row.pack_start(storage, False, False, 0)
        self.refresh = Gtk.Button.new_with_label('Обновить   F5')
        self.refresh.connect('clicked', lambda *_: self.start('inspect'))
        row.pack_start(self.refresh, False, False, 0)
        row = Gtk.Box(spacing=20, homogeneous=True)
        self.current, self.previous = self.label(), self.label()
        for text, value in (('Текущая система', self.current), ('Резерв', self.previous)):
            value.set_width_chars(32)
            group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            group.pack_start(self.label(text, 'strong'), False, False, 0)
            group.pack_start(value, False, False, 0)
            row.pack_start(group, True, True, 0)
        root.pack_start(row, False, False, 0)
        self.boot = self.label('', 'dim-label')
        root.pack_start(self.boot, False, False, 0)
        root.pack_start(Gtk.Separator(), False, False, 0)
        self.heading = self.label('Сверяю состояние…', 'section')
        root.pack_start(self.heading, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.body = self.label()
        self.body.set_yalign(0)
        self.body.set_selectable(True)
        scroll.add(self.body)
        root.pack_start(scroll, True, True, 0)
        self.space = self.label('', 'dim-label')
        root.pack_start(self.space, False, False, 0)
        self.receipt = self.label('', 'strong')
        self.receipt.set_no_show_all(True)
        root.pack_start(self.receipt, False, False, 0)
        row = Gtk.Box(spacing=10)
        self.spinner = Gtk.Spinner()
        self.spinner.set_no_show_all(True)
        self.status = self.label('', 'strong')
        self.status.set_width_chars(54)
        row.pack_start(self.spinner, False, False, 0)
        row.pack_start(self.status, True, True, 0)
        self.stop = Gtk.Button.new_with_label('Отменить')
        self.stop.connect('clicked', self.stop_preparation)
        self.stop.set_no_show_all(True)
        row.pack_end(self.stop, False, False, 0)
        root.pack_start(row, False, False, 0)
        root.pack_start(Gtk.Separator(), False, False, 0)
        self.buttons = {'storage': storage}
        row = Gtk.Box(spacing=10)
        for action in ('init', 'run', 'rollback', 'discard', 'remove', 'install', 'flatpak',
                       'system', 'update', 'activate'):
            title, key = BUTTONS[action]
            button = Gtk.Button.new_with_label(title)
            button.set_no_show_all(True)
            button.set_tooltip_text('Ctrl+' + key.upper())
            button.connect('clicked', lambda _, a=action: self.choose(a))
            self.buttons[action] = button
            if action in ('activate', 'update', 'run', 'init'):
                button.get_style_context().add_class('suggested-action')
            row.pack_start(button, False, False, 0)
        root.pack_start(row, False, False, 0)
        css = Gtk.CssProvider()
        css.load_from_data(b'.heading {font-weight:bold;font-size:1.55em;} .strong {font-weight:bold;} '
                           b'.section {font-size:1.18em;font-weight:bold;} .problem {color:#b24829;}')
        Gtk.StyleContext.add_provider_for_screen(self.window.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.window.show_all()
        self.start('inspect')

    @staticmethod
    def label(text='', style=None):
        label = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=68)
        label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if style:
            label.get_style_context().add_class(style)
        return label

    def key(self, widget, event):
        if self.busy:
            if event.keyval == Gdk.KEY_Escape and self.stop.get_visible():
                self.stop_preparation()
                return True
            return False
        if event.keyval == Gdk.KEY_F5:
            self.start('inspect')
            return True
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            key = Gdk.keyval_to_lower(event.keyval)
            if key == ord('q'):
                self.window.close()
                return True
            for action, (_, shortcut) in BUTTONS.items():
                if key == ord(shortcut) and self.buttons[action].get_visible():
                    self.choose(action)
                    return True
        return False

    @staticmethod
    def ask(dialog, accept, destructive):
        cancel = dialog.add_button('Отмена' if accept else 'Закрыть', Gtk.ResponseType.CANCEL)
        if accept:
            button = dialog.add_button(accept, Gtk.ResponseType.ACCEPT)
            if destructive:
                button.get_style_context().add_class('destructive-action')
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        cancel.grab_focus()
        result = dialog.run()
        dialog.destroy()
        return result == Gtk.ResponseType.ACCEPT

    def confirm(self, title, detail, accept, destructive=False):
        dialog = Gtk.MessageDialog(transient_for=self.window, modal=True, title=title, text=title,
                                   message_type=Gtk.MessageType.WARNING if destructive else Gtk.MessageType.QUESTION)
        dialog.format_secondary_text(detail)
        return self.ask(dialog, accept, destructive)

    def storage(self):
        dialog = Gtk.Dialog(title=BUTTONS['storage'][0], transient_for=self.window, modal=True)
        dialog.set_default_size(488, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=18)
        dialog.get_content_area().pack_start(box, True, True, 0)
        disks, cache = storage_rows(self.view)
        for title, items in (('Диски NekoOS в Linux', disks), ('Кэш загрузок', cache)):
            if items is cache:
                box.pack_start(Gtk.Separator(), False, False, 4)
            box.pack_start(self.label(title, 'section'), False, False, 0)
            for name, value in items:
                row = Gtk.Box(spacing=16)
                row.pack_start(self.label(name), True, True, 0)
                row.pack_end(self.label(value, 'strong'), False, False, 0)
                box.pack_start(row, False, False, 0)
        if cache:
            box.pack_start(self.label(self.view.downloads['file'], 'dim-label'), False, False, 0)
        explanation = self.label(storage_detail(self.view))
        explanation.set_width_chars(50)
        box.pack_start(explanation, False, False, 0)
        box.show_all()
        clean = 'clean-cache' in self.view.actions
        if self.ask(dialog, 'Удалить кэш' if clean else None, clean) and clean:
            self.start('clean-cache')

    def choose(self, action):
        if self.busy or not self.view or action not in self.view.actions:
            return
        if action == 'storage':
            self.storage()
            return
        retire = None
        if action != 'run':
            title = BUTTONS[action][0]
            button = 'Подготовить копию' if action in PREPARE else title
            if not self.confirm(title, confirmation(self.view, action), button, action == 'discard'):
                return
            if action == 'activate' and self.view.state['previous']:
                candidate = self.view.state['previous']
                if not self.confirm('Заменить старый резерв?', generation(self.view.state, 'previous') +
                                    '\n' + candidate + '\n\nЭта версия будет удалена. Вернуться к ней будет нельзя. '
                                    'Её место займёт текущая система. Документы сохранятся.',
                                    'Заменить резерв', True):
                    return
                retire = candidate
        self.start(action, retire)

    def stop_preparation(self, *_):
        self.cancel.set()
        self.stop.set_sensitive(False)
        self.status.set_text('Остановлю подготовку после текущего этапа. Закрывать VM не нужно.')


    def start(self, action, retire=None):
        if self.busy:
            return
        self.busy = True
        self.receipt.hide()
        self.cancel.clear()
        self.refresh.set_sensitive(False)
        for button in self.buttons.values():
            button.set_sensitive(False)
        self.stop.set_sensitive(True)
        self.stop.set_visible(action in PREPARE)
        self.spinner.show()
        self.spinner.start()
        self.status.get_style_context().remove_class('problem')
        self.phase('review' if action in PREPARE else action)
        threading.Thread(target=self.worker, args=(self.view, action, retire)).start()

    def phase(self, phase):
        self.window.set_title(PHASES[phase] + ' — ' + TITLE)
        if not self.cancel.is_set():
            self.status.set_text(PHASES[phase])
        if phase in ('finish', 'inspect'):
            self.stop.hide()
        return False

    def worker(self, view, action, retire):
        last = None

        def progress(phase):
            nonlocal last
            if phase != last:
                GLib.idle_add(self.phase, phase)
                last = phase
            return self.cancel.is_set()

        notice = ''
        result = port = cleanup = None
        try:
            with center.locked(self.manager):
                if action != 'inspect':
                    try:
                        outcome = center.perform(self.manager, view, action, retire=retire, progress=progress)
                        if action == 'clean-cache':
                            cleanup = outcome
                            print('NEKO_CENTER_CACHE_REMOVED', cleanup['allocated_bytes'],
                                  cleanup['linux_free_change_bytes'], flush=True)
                        else:
                            port = outcome
                    except update.PrepareCancelled:
                        notice = 'cancelled'
                        print('NEKO_CENTER_CANCELLED', action, flush=True)
                    except Exception as error:
                        notice = problem(error)
                        print('NEKO_CENTER_ACTION_FAILED', action, str(error), file=sys.stderr, flush=True)
                progress('inspect')
                result = center.inspect(self.manager)
            if port and not port.clean:
                notice = 'closed'
            elif port and port.payload is not None:
                notice = 'requested' if result.matches(port) else 'mismatch'
                print('NEKO_CENTER_REQUEST', notice, flush=True)
        except Exception as error:
            notice = problem(error)
            print('NEKO_CENTER_REVIEW_FAILED', str(error), file=sys.stderr, flush=True)
        GLib.idle_add(self.ready, result, notice, cleanup)

    def ready(self, view, notice, cleanup=None):
        self.view = view
        self.busy = False
        self.spinner.stop()
        self.spinner.hide()
        self.stop.hide()
        self.refresh.set_sensitive(True)
        actions = view.actions if view else set()
        for action, button in self.buttons.items():
            button.set_visible(action in actions)
            button.set_sensitive(action in actions)
        self.channel.set_text('Управляемая VM')
        self.current.set_text('—')
        self.previous.set_text('—')
        self.boot.set_text('')
        self.space.set_text('')
        if view:
            heading, body = overview(view)
            self.heading.set_text(heading)
            self.body.set_text(body)
            state = view.state
            if state:
                self.current.set_text(generation(state, 'active'))
                self.previous.set_text(generation(state, 'previous'))
                boot = 'Загрузка подтверждена' if state['trial'] is None else 'Ожидается проверка запуска'
                if state['last_recovery']:
                    boot += '  ·  Последний автоматический возврат ' + state['last_recovery']['time_utc']
                self.boot.set_text(boot)
            if view.approval:
                self.channel.set_text(f"testing   ·   {view.release['snapshot']}   ·   подпись проверена")
            if view.plan:
                self.space.set_text(capacity(view.plan['storage']))
                if 'insufficient_space' in view.plan['prepare_blockers'] and not state['pending']:
                    notice = notice or 'space'
            if notice not in ('changed', 'busy', 'failed'):
                notice = view.warning or notice
        else:
            self.heading.set_text('Не удалось проверить состояние VM')
            self.body.set_text('После устранения причины нажмите F5.')
        if notice and notice not in ('requested', 'cancelled'):
            self.status.get_style_context().add_class('problem')
        if cleanup:
            self.receipt.set_text(cleanup_notice(cleanup))
            self.receipt.show()
        self.status.set_text(WARNINGS.get(notice, ''))
        self.window.set_title(TITLE)
        if notice == 'requested':
            self.window.present()
            self.buttons['update'].grab_focus()
        return False


def run(root, timeout):
    global Gtk, Gdk, GLib, Pango
    try:
        import gi
        gi.require_version('Gtk', '3.0')
        gi.require_version('Gdk', '3.0')
        from gi.repository import Gtk, Gdk, GLib, Pango
    except (ImportError, ValueError) as error:
        raise RuntimeError('Для окна установите python3-gi и gir1.2-gtk-3.0 в Ubuntu.') from error
    if not Gtk.init_check()[0]:
        raise RuntimeError('Для окна нужна графическая сессия Linux или WSLg.')
    Window(update.Manager(root=root, timeout=timeout))
    Gtk.main()
