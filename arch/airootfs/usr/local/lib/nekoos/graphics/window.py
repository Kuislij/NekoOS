"""Read-only graphics settings and opt-in frame measurements."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys
import threading

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostics
import frames
import video

STYLE = b"""
window.graphics, .page, .page viewport { background: #f3f6f9; color: #162e42; }
.graphics label { color: #152f44; }
.graphics .top { background: #112d40; }
.graphics .top label { color: #fff; }
.graphics .top label.dim { color: #bbd0dc; }
.graphics .top image { color: #7ee4d4; }
.graphics .top .tag { background: #22465b; border-radius: 12px; padding: 5px 11px; }
.graphics .card { background: white; border-radius: 10px; border: 1px solid #dce5eb; }
.graphics .note { background: #e2f2f0; border-radius: 10px; border: 1px solid #cce3e0; }
.graphics .warning { background: #fff1d9; border-radius: 10px; border: 1px solid #f1dfbf; }
.graphics .note label { color: #125755; }
.graphics .warning label { color: #674318; }
.graphics .title { font-weight: bold; font-size: 15pt; }
.graphics .medium { font-weight: bold; font-size: 11pt; }
.graphics .dim { color: #445e6f; }
.graphics .small { font-size: 9pt; }
.graphics .kicker { font-weight: bold; font-size: 9pt; color: #036e69; }
.graphics .bar { background: #fff; border-top: 1px solid #dce5eb; }
.graphics button { border-radius: 6px; padding: 5px 13px; }
.graphics .go { background: #126766; color: white; border-color: #126766; text-shadow: none; }
.graphics .go label { color: white; }
.graphics .go:hover { background: #085352; }
.graphics .go:disabled { background: #537877; }
.graphics expander title { padding-top: 4px; padding-bottom: 4px; }
"""
MODES = {'software': 'Программная отрисовка', 'accelerated': 'Аппаратное ускорение',
         'unknown': 'Ускорение не определено'}
FIRMWARE = {'uefi': 'UEFI', 'bios': 'BIOS', 'wsl': 'WSL', 'unknown': 'Режим загрузки неизвестен'}
SECURE = {'on': 'Secure Boot включён', 'off': 'Secure Boot выключен',
          'unknown': 'Статус Secure Boot недоступен', 'na': ''}
VIRTUAL = {'virtio': 'Virtio GPU', 'vmware': 'VMSVGA / VMware SVGA', 'qemu': 'QEMU VGA',
           'vbox': 'VirtualBox VGA', 'qxl': 'QXL', 'hyperv': 'Hyper-V', 'dxg': 'Виртуальная графика WSL'}
VENDORS = {'10de': 'NVIDIA', '8086': 'Intel', '1002': 'AMD'}
TITLES = {'nvidia': 'NVIDIA 615', 'nouveau': 'Nouveau и Mesa', 'mesa': 'Mesa'}
REASONS = {
    'inventory': 'Не все видеоадаптеры удалось опознать. Повторите проверку после загрузки рабочего стола.',
    'changed': 'Устройства или подключение изменились во время проверки. Обновите сведения.',
    'live': 'Сеанс Live работает в памяти. После перезагрузки изменения исчезнут.',
    'virtual': 'Физическая NVIDIA не проверена. Для проверки видеокарты компьютера загрузите NekoOS с флешки.',
    'wsl': 'WSL получает графику через Windows. Драйвер физической карты обслуживает Windows.',
    'unknown': 'Для этого сочетания устройств нет проверенного набора драйверов. Сохраните текущие настройки.',
    'legacy': 'Этой карте требуется прежняя ветка NVIDIA. В проверенном выпуске её нет.',
    'branch-conflict': 'В этом выпуске нет общего драйвера для всех карт NVIDIA. Сохраните текущую версию. Обновление одной карты может оставить другую без изображения.',
    'kernel': 'Для запущенного ядра нет проверенного комплекта. Проверьте версию системы после перезагрузки.',
    'secure': 'Secure Boot включён. Загрузка новых модулей с доверенной подписью пока не проверена.',
    'firmware': 'Не удалось прочитать состояние защиты при загрузке. Сохраните текущие настройки.',
    'offline': 'Нет маршрута в сеть. Подключитесь к сети и обновите сведения.',
    'external': 'Текущий модуль или пакет отличается от проверенного. Смена драйвера требует отдельной проверки.',
    'busy': 'Менеджер пакетов занят или состояние системы изменилось. Повторите проверку позже.',
    'space': 'Недостаточно места даже для загрузки и распаковки файлов.',
    'switch': 'Для смены драйвера нужна отдельная загрузка с возможностью возврата.',
    'base': 'Версии системных библиотек отличаются от проверенных. Нужен обновлённый каталог.',
    'policy': 'Проверка доверенных подписей не подтверждена. Проверьте настройки pacman.',
    'snapshot': 'Каталог пакетов не совпадает с проверенным выпуском. Нужна повторная сверка.',
    'signature': 'Подпись в каталоге отсутствует или изменилась. Пакеты использовать нельзя.',
    'package': 'Сведения о пакете отличаются от проверенных. Обновите каталог вместе с системой.',
    'missing': 'Список зависимостей неполный или отличается от проверенного набора.',
    'unavailable': 'Не удалось проверить локальный каталог. Сохраните текущие настройки.',
}


def amount(size):
    scale, label = (1024**3, 'ГиБ') if size >= 1024**3 else (1024**2, 'МиБ')
    return f'{size / scale:.1f} {label}'.replace('.', ',')


def model(card):
    if card['branch'] == 'virtual':
        return VIRTUAL.get(card['family'], 'Виртуальный видеоадаптер')
    vendor = VENDORS.get(card['pci'][:4], '')
    device = card['model']
    if device == '-':
        return (vendor or 'Видеоадаптер') + ' ' + card['pci']
    return device if device.startswith(vendor) else f'{vendor} {device}'


def driver(card):
    name, module = card['driver'], card['module']
    if name == '-':
        return 'Драйвер не назначен'
    return 'Драйвер ' + name + (f'   ·   Модуль {module}' if module not in ('-', name) else '')


def style(widget, *classes):
    for name in classes:
        widget.get_style_context().add_class(name)
    return widget


def box(vertical=True, space=8, pad=0, kind=''):
    item = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, spacing=space)
    item.set_border_width(pad)
    if kind:
        # GtkBox border_width is outside the painted background in GTK 3.
        surface = style(Gtk.Box(), kind)
        surface.pack_start(item, True, True, 0)
        surface.inset = item
        return surface
    return item


def add(parent, child, expand=False):
    getattr(parent, 'inset', parent).pack_start(child, expand, expand, 0)
    return child


def label(text, *classes, width=48, selectable=False):
    node = Gtk.Label(label=text, xalign=0, use_markup=False, selectable=selectable)
    if width:
        node.set_line_wrap(True)
        node.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        node.set_max_width_chars(width)
    return style(node, *classes)


def button(title, action, primary=False):
    item = Gtk.Button.new_with_mnemonic(title)
    item.connect('clicked', lambda _: action())
    if primary:
        style(item, 'go')
    return item


def warn(parent, messages):
    if not messages:
        return
    row = add(parent, box(space=5, pad=13, kind='warning'))
    for code in dict.fromkeys(messages):
        add(row, label(REASONS[code], width=68))


def header(system):
    row = box(False, 16, 16, 'top')
    icon = Gtk.Image.new_from_icon_name('video-display-symbolic', Gtk.IconSize.DIALOG)
    icon.set_pixel_size(36)
    add(row, icon)
    center = add(row, box(space=3), True)
    add(center, label('Графика', 'title', width=0))
    details = ['Linux ' + system['kernel'], FIRMWARE[system['firmware']], SECURE[system['secure_boot']]]
    add(center, label('   ·   '.join(x for x in details if x), 'dim', 'small'))
    add(row, label('Только просмотр', 'small', 'tag', width=0)).set_valign(Gtk.Align.CENTER)
    return row


def overview(state):
    page = box(pad=15, space=10)
    gl = state['gl']
    summary = add(page, box(pad=14, space=4, kind='note'))
    add(summary, label('OPENGL   /   ТЕКУЩЕЕ ОКНО', 'small'))
    add(summary, label(MODES[gl['mode']], 'medium'))
    add(summary, label(gl['renderer'] or 'Не удалось создать контекст OpenGL.', selectable=True))
    add(summary, label(diagnostics.output_label(state['outputs']), 'small', selectable=True))
    for index, card in enumerate(state['cards'], start=1):
        panel = add(page, box(pad=13, space=5, kind='card'))
        title = 'ВИРТУАЛЬНЫЙ АДАПТЕР' if card['branch'] == 'virtual' else 'ВИДЕОАДАПТЕР'
        if len(state['cards']) > 1:
            title += ' ' + str(index)
        if gl['matched'] and gl['pci'] == card['pci']:
            title += '   ·   OPENGL'
        add(panel, label(title + '   /   ' + card['pci'], 'kicker', width=0))
        add(panel, label(model(card), 'medium', selectable=True))
        details = [driver(card)]
        if card['branch'] not in ('unknown', 'virtual'):
            details.append(card['family'])
        if card['branch'] in ('470', '580', '615'):
            details.append('Ветка ' + card['branch'])
        if card['driver'] == 'nvidia' and state['nvidia_module'] != '-':
            details.append(state['nvidia_module'])
        add(panel, label('   ·   '.join(details), 'dim', selectable=True))
    reasons = state['reasons']
    if 'virtual' in reasons:
        reasons = ['wsl' if 'wsl' in reasons else 'virtual']
    elif gl['mode'] == 'software' and not reasons:
        add(page, label('OpenGL работает на процессоре. Откройте раздел «Драйверы» для проверки вариантов.', 'dim'))
    warn(page, reasons)
    return page

def plans(state):
    page = box(pad=15, space=10)
    date = '.'.join(reversed(state['snapshot'].split('/')))
    detail = f"Снимок Arch от {date}   ·   Свободно {amount(state['free'])}"
    add(page, label(detail, 'dim', 'small'))
    warn(page, ['wsl'] if 'wsl' in state['reasons'] else state['reasons'])
    if 'branch-conflict' in state['reasons']:
        group = add(page, box(pad=14, space=8, kind='card'))
        add(group, label('Совместимость по каталогу NVIDIA', 'medium'))
        for card in state['cards']:
            if card['pci'].startswith('10de:'):
                branch = card['branch']
                text = 'ветка ' + branch if branch in ('470', '580', '615') else 'ветка неизвестна'
                add(group, label(f"{model(card)}  ·  {card['pci']}  ·  {text}", width=62, selectable=True))
        add(group, label('Для OpenGL и Vulkan нужны согласованные модуль ядра и библиотеки NVIDIA для 32 и 64 бит.',
                         'small', 'dim', width=66))
    for plan in state['options']:
        panel = add(page, box(pad=14, space=7, kind='card'))
        key = plan['key']
        add(panel, label(TITLES[key], 'medium'))
        if key == 'nvidia':
            description = 'Открытый модуль ядра, библиотеки NVIDIA и прошивка GSP.'
            if 'nvidia-prime' in plan['targets']:
                description += ' PRIME позволяет выбрать видеокарту для отдельной программы.'
        elif key == 'nouveau':
            description = 'Модуль nouveau из ядра, прошивка NVIDIA и Vulkan через NVK.'
        else:
            description = 'Модуль ядра, прошивка и библиотеки Mesa с Vulkan для этой конфигурации.'
        add(panel, label(description, 'dim', width=66))
        if plan['packages']:
            cost = f"Загрузка до {amount(plan['download'])}    ·    Файлы {amount(plan['installed'])}"
            add(panel, label(cost, 'kicker'))
        else:
            add(panel, label('Нужные пакеты уже есть в системе.', 'kicker'))
        warn(panel, plan['restrictions'])
        details = add(panel, Gtk.Expander(label='Пакеты и версии'))
        listing = box(space=4, pad=6)
        for p in plan['packages']:
            add(listing, label(p['name'] + '   ' + p['version'], 'small', selectable=True))
        for name in plan['already']:
            version = diagnostics.CATALOG['packages'][name]['version']
            add(listing, label(f'{name}   {version}   ·   установлен', 'small', 'dim', selectable=True))
        details.add(listing)
    if state['options']:
        add(page, label('Размеры указаны без резерва для новой системы и отката. Сверены метаданные подписей. '
                        'Перед установкой нужно проверить сами архивы. Загрузки и установки здесь нет.', 'dim',
                        'small', width=76))
    elif 'wsl' in state['reasons']:
        add(page, label('Физическая видеокарта не проверена. Запустите NekoOS с флешки для диагностики на компьютере.', 'dim', width=68))
    elif 'virtual' in state['reasons']:
        add(page, label('Виртуальной машине не нужен драйвер NVIDIA с хоста. '
                        'В этом окне можно проверить, как работает OpenGL в гостевой системе.', 'dim', width=68))
    return page


def scroll(page):
    view = style(Gtk.ScrolledWindow(), 'page')
    view.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    view.add(page)
    return view


def read_state():
    # Bound total wait, including a locked or unresponsive package manager.
    try:
        raw = diagnostics.command('/usr/bin/python3', '-IB', diagnostics.HERE / 'diagnostics.py', deadline=20)
        state = json.loads(raw)
        state['outputs'] = diagnostics.read_outputs(state['cards'])
        return state
    except diagnostics.ERRORS:
        return None


def geometry():
    display = Gdk.Display.get_default()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    return monitor.get_workarea()


def report_dialog(parent, live):
    dialog = Gtk.FileChooserDialog(title='Сохранить отчёт о графике', transient_for=parent, use_header_bar=1,
                                   modal=True, action=Gtk.FileChooserAction.SAVE)
    dialog.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Сохранить', Gtk.ResponseType.ACCEPT)
    dialog.set_default_response(Gtk.ResponseType.ACCEPT)
    dialog.set_local_only(True)
    dialog.set_current_folder(str(Path.home()))
    dialog.set_current_name(datetime.now().strftime('NekoOS-GPU-%Y%m%d-%H%M%S.json'))
    if live:
        hint = Gtk.Label(label='В Live файлы из домашней папки исчезнут после выключения.')
        hint.set_line_wrap(True)
        hint.set_max_width_chars(55)
        hint.show()
        dialog.set_extra_widget(hint)
    # GtkFileChooser may restore a size from a larger display during map.
    area = geometry()
    width, height = min(900, area.width - 52), min(600, area.height - 110)
    dialog.set_default_size(width, height)

    def fit(widget):
        widget.resize(width, height)
        widget.move(area.x + (area.width - width) // 2, area.y + (area.height - height - 52) // 2)

    dialog.connect_after('map', fit)
    return dialog


def ms(value):
    return f'{value:.2f}'.replace('.', ',') + ' мс'


def scene_status(case):
    if case['status'] == 'passed':
        if case['mode'] == 'observed':
            return {'8086': 'Intel активна', '1002': 'AMD активна', '10de': 'NVIDIA активна'}[case['pci'][:4]]
        return {'software': 'На процессоре', 'virtual': 'Виртуальная среда',
                'unknown': 'GPU не подтверждён'}[case['mode']]
    code = case['reason']
    if code in frames.PRIME_ERRORS:
        return 'Нет PRIME'
    if code == 'loader32':
        return 'Нет среды 32 бит'
    if code in ('probe32', 'probe64'):
        return 'Нет модуля'
    if code in ('timeout', 'input-timeout', 'resize-timeout'):
        return 'Время истекло'
    if code == 'cancelled':
        return 'Отменено'
    if code == 'changed':
        return 'Система изменилась'
    if code == 'pixels':
        return 'Ошибка цвета'
    return 'Недоступно' if case['status'] == 'unavailable' else 'Ошибка проверки'


def guidance(data):
    cases = data['cases']
    for case in cases:
        if case.get('reason') in frames.PRIME_ERRORS:
            return {
                'prime-guest': 'Для NVIDIA PRIME загрузите Live GPU на самом ноутбуке. В виртуальной машине оставьте автоматический выбор.',
                'prime-card': 'Не удалось определить NVIDIA. Проверьте список карт на вкладке «Обзор».',
                'prime-driver': 'Проверьте модуль NVIDIA и версию драйвера. В Live GPU для PRIME нужен обычный пункт загрузки.',
                'prime-tool': 'Нужен проверенный пакет nvidia-prime. Загрузите образ Live GPU и повторите тест.',
                'prime-abi': 'Для PRIME в 32-битных программах нужны совпадающие версии lib32-nvidia-utils и nvidia-utils.',
            }[case['reason']]
    if any(c['status'] == 'failed' for c in cases):
        return 'Проверка прервалась. Закройте другие программы с 3D-графикой и повторите тест. Код ошибки есть в отчёте.'
    if any(c['status'] == 'cancelled' for c in cases):
        return 'Проверка отменена. Для продолжения запустите её ещё раз.'
    # A virtual GPU can serve OpenGL while only Vulkan falls back to the CPU.
    if cases and all(c.get('mode') == 'software' for c in cases):
        if any(c['branch'] == 'virtual' for c in data['system']['cards']):
            return 'В этой виртуальной машине кадры рисует процессор. Для проверки видеокарты запустите тест на самом компьютере.'
        return 'Кадры рисует процессор. Проверьте драйверы и поддержку OpenGL и Vulkan для нужной разрядности.'
    if any(c['status'] == 'unavailable' for c in cases):
        return 'Откройте «Драйверы» и проверьте доступные варианты. Для игр 32 бит нужны отдельные библиотеки и модуль проверки.'
    if data.get('requested') == 'nvidia-prime' and not all(map(frames.on_nvidia, cases)):
        return 'Запрос PRIME выполнен, но работа NVIDIA подтверждена не во всех режимах. Сравните результаты с автоматическим выбором.'
    if any(c['mode'] != 'observed' for c in cases):
        return 'Сцена работает. Проверьте выбранную карту в отчёте. Драйвер или виртуальная среда ограничивают проверку GPU.'
    return 'Выбранная видеокарта и показания счётчиков отрисовки совпали во всех четырёх тестах.'


def table(report):
    grid = Gtk.Grid(column_spacing=12, row_spacing=9)
    for x, text in enumerate(('Режим', 'Результат', 'Первый кадр', '95% кадров', 'CPU')):
        title = label(text, 'kicker', width=0)
        if x == 3:
            title.set_tooltip_text('Время, в которое уложились 95% кадров после прогрева.')
        if x == 4:
            title.set_tooltip_text('Загрузка процессора относительно одного ядра. Может превышать 100%.')
        grid.attach(title, x, 0, 1, 1)
    for y, row in enumerate(report['cases'], 1):
        values = [frames.APIS[row['api']] + '  ' + str(row['bits']), scene_status(row)]
        if row['status'] == 'passed':
            values += [ms(row['first_us'] / 1000), ms(row['p95_ns'] / 10**6), f"{row['cpu_percent']:.0f}%"]
        else:
            values += ['—'] * 3
        for x, value in enumerate(values):
            cell = label(value, 'small', width=0)
            cell.set_hexpand(True)
            detail = row.get('renderer', row.get('reason', ''))
            if row.get('nvml_sm_percent'):
                detail += f"\nNVML · активность процесса {row['nvml_sm_percent']}% в отдельной пробе"
            elif row.get('drm_cycles'):
                ticks = row['drm_cycles']
                detail += f"\nDRM Xe · такты отрисовки {ticks['busy']}, интервал {ticks['total']}, движков {ticks['capacity']}"
            elif row.get('engine_ns'):
                detail += '\nDRM · работа графического движка ' + ms(row['engine_ns'] / 1e6)
            cell.set_tooltip_text(detail)
            grid.attach(cell, x, y, 1, 1)
    return grid


def comparison(pair):
    grid = Gtk.Grid(column_spacing=12, row_spacing=9)
    for x, name in enumerate(('Режим', 'Автовыбор', '95% кадров', 'NVIDIA PRIME', '95% кадров')):
        grid.attach(label(name, 'kicker', width=0), x, 0, 1, 1)
    for y, (auto, prime) in enumerate(zip(pair['auto']['cases'], pair['nvidia-prime']['cases']), 1):
        grid.attach(label(f"{frames.APIS[auto['api']]}  {auto['bits']}", 'small', width=0), 0, y, 1, 1)
        for x, row in ((1, auto), (3, prime)):
            value = ms(row['p95_ns'] / 1e6) if row['status'] == 'passed' else '—'
            for col, text in enumerate((scene_status(row), value), x):
                cell = label(text, 'small', width=17)
                cell.set_hexpand(True)
                cell.set_tooltip_text(row.get('renderer', row.get('reason', '')))
                grid.attach(cell, col, y, 1, 1)
    return grid


class WindowCheck:
    """One explicit, short sample. Nothing is installed or remembered."""

    def __init__(self, app, appid=None, parent=None):
        self.appid = appid
        self.alive = True
        self.cancel = None
        self.timer = None
        self.window = style(Gtk.Window(title='Видеокарта игры' if appid else 'Видеокарта окна',
                                       icon_name='video-display'), 'graphics')
        if parent:
            self.window.set_transient_for(parent)
            self.window.set_destroy_with_parent(True)
        if app:
            app.add_window(self.window)
        self.window.connect('destroy', self.closed)
        self.window.connect('key-press-event', self.keys)
        area = geometry()
        self.window.set_default_size(min(area.width - 34, 610), min(area.height - 70, 506 if appid else 410))
        self.window.set_position(Gtk.WindowPosition.CENTER)
        root = box(space=0)
        self.window.add(root)
        title = add(root, box(space=4, pad=15, kind='top'))
        add(title, label('Какая видеокарта работает', 'title'))
        add(title, label('Steam   /   AppID ' + appid if appid else 'Активное окно X11', 'dim'))
        body = box(space=11, pad=14)
        add(root, scroll(body), True)
        add(body, label('Запустите игру. Нажмите «Проверить окно» и за 5 секунд переключитесь '
                        'в неё. Останьтесь в игре ещё 3 секунды, затем вернитесь сюда.' if appid else
                        'Нажмите «Проверить окно» и за 5 секунд переключитесь в нужную программу. '
                        'Оставьте её активной ещё 3 секунды, затем вернитесь сюда.', width=65))
        info = add(body, box(space=6, pad=12, kind='note'))
        self.info = info.get_style_context()
        self.message = add(info, label('Проверка займёт 2 секунды. Результат останется только в окне.',
                                       width=62, selectable=True))
        if appid:
            instructions = add(body, box(space=7, pad=12, kind='card'))
            add(instructions, label('NVIDIA для одной игры', 'medium'))
            self.advice = add(instructions, label('Проверяю доступность PRIME…', width=60))
            self.command = add(instructions, label('', 'medium', selectable=True))
            self.command.set_no_show_all(True)
            threading.Thread(target=self.availability, daemon=True).start()
        add(body, label('Только для своего окна. Проверяются параметры PRIME, события X11 и показания '
                        'драйвера для процесса. Изображение и ввод не записываются.', 'dim', 'small', width=72))
        bar = add(root, box(False, 10, 12, 'bar'))
        self.status = add(bar, label('Ctrl+Enter', 'small', 'dim', width=20), True)
        self.start = add(bar, button('П_роверить окно', self.check, True))
        add(bar, button('_Закрыть', self.window.close))
        self.window.show_all()
        self.start.grab_focus()

    def availability(self):
        try:
            reason = frames.game_prime(frames.context())
        except diagnostics.ERRORS:
            reason = 'unknown'
        GLib.idle_add(self.guide, reason)

    def guide(self, reason):
        if not self.alive:
            return False
        if not reason:
            text = ('В свойствах игры в Steam найдите параметры запуска. Если поле пустое, вставьте строку '
                    'ниже и перезапустите игру. Для возврата удалите строку и снова запустите игру. '
                    'Существующие параметры оставьте без изменений.')
            self.command.set_text(frames.PRIME_COMMAND)
            self.command.show()
        elif reason == 'prime-guest':
            text = 'В виртуальной среде PRIME недоступен. Оставьте обычный запуск в Steam.'
        else:
            text = 'Пока оставьте обычный запуск. ' + frames.next_step(reason, 64, 'vulkan')
        self.advice.set_text(text)
        return False

    def closed(self, *_):
        self.alive = False
        self.stop()

    def stop(self):
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        if self.cancel:
            self.cancel.set()
            self.cancel = None

    def keys(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.window.close()
            return True
        if (event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
                and event.state & Gdk.ModifierType.CONTROL_MASK):
            self.check()
            return True
        return False

    def check(self):
        if self.cancel:
            self.stop()
            self.ready('Проверка отменена.')
            return
        self.cancel = threading.Event()
        self.start.set_label('_Отменить')
        self.remaining = 5
        self.info.remove_class('warning')
        self.message.set_text('Переключитесь в нужное окно и оставайтесь в нём до конца проверки.')
        self.status.set_text('До начала 5 с')
        self.timer = GLib.timeout_add_seconds(1, self.tick)

    def tick(self):
        self.remaining -= 1
        if self.remaining:
            self.status.set_text(f'До начала {self.remaining} с')
            return True
        self.timer = None
        if self.window.is_active():
            self.ready('Проверка не началась. Переключитесь в нужное окно до конца отсчёта.', True)
            return False
        self.status.set_text('Проверяю окно…')
        threading.Thread(target=self.observe, args=(self.cancel,), daemon=True).start()
        return False

    def observe(self, cancel):
        result = frames.observe_window(self.appid, cancel)
        GLib.idle_add(self.finish, cancel, result)

    def finish(self, cancel, result):
        if self.alive and self.cancel is cancel and not cancel.is_set():
            self.ready(frames.window_description(result), frames.window_warning(result))
        return False

    def ready(self, message, warning=False):
        self.cancel = None
        if warning:
            self.info.add_class('warning')
        self.message.set_text(message)
        self.status.set_text('Ctrl+Enter')
        self.start.set_label('П_роверить окно')


class ScenePage:
    def __init__(self, owner, offer_prime=False):
        self.owner = owner
        self.cancel = threading.Event()
        self.report = None
        self.view = None
        self.offer_prime = offer_prime
        self.pair = {}
        self.page = box(pad=15, space=10)
        self.draw()

    def draw(self):
        for child in self.page.get_children():
            child.destroy()
        data = self.pair.get(self.view, self.report)
        card = add(self.page, box(space=8, pad=13, kind='card'))
        if data:
            if len(self.pair) >= 2:
                header = add(card, box(False, 8))
                add(header, label('Результаты', 'medium', width=0), True)
                choice = add(header, Gtk.ComboBoxText())
                for key, title in (('both', 'Сравнить'), ('auto', 'Автовыбор'), ('nvidia-prime', 'NVIDIA PRIME')):
                    choice.append(key, title)
                if 'return' in self.pair:
                    choice.append('return', 'После PRIME')
                choice.set_active_id(self.view)
                choice.connect('changed', self.switch)
            elif self.offer_prime:
                title = 'Запрос NVIDIA PRIME' if data.get('requested') == 'nvidia-prime' else 'Автоматический выбор'
                add(card, label(title, 'medium'))
            if self.view == 'both':
                add(card, comparison(self.pair))
                data = self.pair['auto']
                add(card, label('Время, в которое уложились 95% кадров. Прочерк означает, что замера нет.',
                                'small', 'dim', width=72))
            else:
                add(card, table(data))
                labels = list(dict.fromkeys(c['renderer'] for c in data['cases'] if 'renderer' in c))
                if labels:
                    add(card, label('   ·   '.join(labels), 'small', 'dim', width=70, selectable=True))
                    add(card, label('120 кадров после прогрева. CPU указан относительно одного ядра.', 'small', 'dim', width=72))
            add(card, label(diagnostics.output_label(data['system']['outputs']), 'small', width=72, selectable=True))
            note = add(self.page, box(pad=12, kind='note'))
            advice = frames.comparison_summary(self.pair) if self.view in ('both', 'return') else guidance(data)
            add(note, label(advice, width=72))
        else:
            add(card, label('Проверка отрисовки', 'medium'))
            add(card, label('Одна и та же сцена откроется в OpenGL и Vulkan. Тест проверит 64-битные и 32-битные программы по отдельности.', width=65))
            note = add(self.page, box(pad=13, space=5, kind='note'))
            add(note, label('Нажмите пробел или щёлкните по коту', 'medium'))
            add(note, label('Сделайте это в каждом открывшемся окне. Сцена изменит размер и покажет 120 кадров. Esc остановит проверку.', width=65))
            hint = ('Выберите «Автоматически», затем «NVIDIA PRIME» и снова «Автоматически». Выбор действует только для теста.'
                    if self.offer_prime else 'Тест не устанавливает пакеты. Недоступные режимы будут отмечены в таблице.')
            add(self.page, label(hint, 'dim', 'small', width=72))
        buttons = add(self.page, box(False, 8))
        main = '_Автоматически' if self.offer_prime else 'П_овторить' if data else '_Начать проверку'
        self.start_button = add(buttons, button(main, self.start, True))
        self.start_button.set_tooltip_text('Запустить тест (Ctrl+Enter)')
        if self.offer_prime:
            add(buttons, button('NVIDIA PRIME', lambda: self.start(prime=True))).set_tooltip_text(
                'Запросить NVIDIA только для тестовых окон (Ctrl+Shift+Enter)')
        if data:
            copy = add(buttons, button('_Копировать оба' if len(self.pair) == 2 else '_Копировать отчёт', self.copy))
            copy.set_tooltip_text('Скопировать результаты в JSON (Ctrl+Shift+C)')
            add(buttons, button('_Сохранить…', self.save)).set_tooltip_text('Сохранить отчёт в файл (Ctrl+S)')
        inspect = add(self.page, button('Проверить окно программы', self.owner.inspect_window))
        inspect.set_tooltip_text('Проверить активность видеокарты для текущего окна (Ctrl+K)')
        self.page.show_all()

    def switch(self, choice):
        self.view = choice.get_active_id()
        self.draw()

    def save(self):
        if self.owner.busy or not self.report:
            return
        dialog = report_dialog(self.owner.window, Path('/usr/share/nekoos/live-build.json').is_file())
        try:
            if dialog.run() != Gtk.ResponseType.ACCEPT:
                return
            path = dialog.get_filename()
            if not path:
                self.owner.status.set_text('Выберите локальную папку.')
                return
            key = self.report.get('requested', 'auto')
            frames.export_report(Path(path), self.pair or {key: self.report})
            self.owner.status.set_text('Отчёт сохранён')
        except FileExistsError:
            self.owner.status.set_text('Файл уже есть. Укажите другое имя.')
        except diagnostics.ERRORS:
            self.owner.status.set_text('Не удалось сохранить. Проверьте папку и место.')
        finally:
            dialog.destroy()

    def copy(self):
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        data = self.pair if len(self.pair) >= 2 else self.report
        clipboard.set_text(json.dumps(data, ensure_ascii=False, indent=2), -1)
        clipboard.store()
        self.owner.status.set_text('Отчёт скопирован')

    def progress(self, bits, api):
        if self.owner.alive and not self.cancel.is_set():
            self.owner.status.set_text(f'Проверяем {frames.APIS[api]}   ·   {bits} бит')
        return False

    def start(self, prime=False):
        owner = self.owner
        if owner.busy:
            return
        owner.busy = True
        owner.refresh.set_sensitive(False)
        self.start_button.get_parent().set_sensitive(False)
        owner.task = 'scene'
        owner.status.set_text('Готовим сцену…')
        owner.title()

        def run():
            try:
                result = frames.measure(True, self.cancel,
                                        lambda *args: GLib.idle_add(self.progress, *args), prime=prime)
            except diagnostics.ERRORS:
                result = None
            GLib.idle_add(self.finish, result)

        # Closing settings signals the child and waits for it to leave no test windows behind.
        threading.Thread(target=run, daemon=False).start()

    def finish(self, result):
        owner = self.owner
        if not owner.alive:
            return False
        owner.busy = False
        owner.refresh.set_sensitive(True)
        owner.task = None
        self.report = result
        if self.offer_prime:
            self.pair = frames.collect_runs(self.pair, result)
        self.view = 'return' if 'return' in self.pair else 'both' if len(self.pair) == 2 else None
        self.draw()
        owner.status.set_text('Результаты проверки' if result else 'Нет данных. Обновите сведения.')
        owner.title()
        return False


def playback_summary(player):
    if player['decoders'] == ['no']:
        return 'Декодирование на процессоре'
    names = ['процессор' if key == 'no' else key for key in player['decoders']]
    return 'Декодер mpv   ·   ' + ' → '.join(names)


def video_stats(player):
    counts = player['frame_drops'], player['decoder_drops']
    drops = str(sum(counts)) if None not in counts else 'нет данных'
    sync = player['sync_p95_ms']
    delay = ('%.1f мс' % sync).replace('.', ',') if sync is not None else 'нет данных'
    sound = player['ao'] if player['ao'] not in (None, 'null') else 'нет вывода'
    return f'Пропуски   {drops}       |       Звук   {sound}       |       Расхождение p95   {delay}'


class VideoPage(ScenePage):
    def __init__(self, owner):
        self.profile = 'h264'
        super().__init__(owner)

    def draw(self):
        for child in self.page.get_children():
            child.destroy()
        card = add(self.page, box(space=7, pad=13, kind='card'))
        row = add(card, box(False, 10))
        add(row, label('Маяк', 'medium', width=0), True)
        choice = add(row, Gtk.ComboBoxText())
        for key, title in video.TITLES.items():
            choice.append(key, title)
        choice.set_active_id(self.profile)
        choice.set_tooltip_text('Выбрать профиль видео')
        choice.connect('changed', self.changed)
        self.choice = choice
        add(card, label('1280 × 720   ·   30 кадров/с   ·   8 секунд   ·   Стерео', 'dim', 'small', width=70))
        if self.report:
            player = self.report.get('player')
            if player:
                add(card, label(playback_summary(player), 'medium', width=63))
                stats = add(card, label(video_stats(player), 'small', 'dim', width=70))
                stats.set_tooltip_text('В 95% замеров расхождение звука и видео в mpv не превышало этого значения.')
                note = add(self.page, box(space=5, pad=12, kind='note'))
                if self.report['requested'] == 'no':
                    text = 'Аппаратный декодер отключён для этой проверки. Нажмите «Запустить mpv», чтобы сравнить с автоматическим выбором.'
                elif player['decoders'][-1] == 'no':
                    text = ('mpv прочитал ролик на процессоре. Сравните с обычным H.264 High.'
                            if self.profile == 'high10' else
                            'mpv прочитал ролик на процессоре. Если видео тормозит, проверьте драйверы и сравните с другой программой.')
                else:
                    text = 'Режим сообщил mpv. Для проверки физической карты нужны отдельные показания видеодекодера.'
                add(note, label(text, width=69))
                add(note, label('Тестовый файл создан на процессоре. Аппаратное кодирование проверяется отдельно.',
                                'small', width=72))
            else:
                note = add(self.page, box(pad=12, kind='warning'))
                add(note, label(video.STATUS[self.report['reason']], width=66))
        else:
            add(card, label('Выберите формат ролика. Сравните автоматический выбор декодера в mpv с воспроизведением на процессоре.', width=66))
            note = add(self.page, box(pad=12, space=5, kind='note'))
            add(note, label('При вспышке маяка звучит короткий сигнал', 'medium', width=56))
            add(note, label('Звук чередуется слева и справа. Пробел ставит на паузу, F открывает полный экран, Q останавливает проверку.', width=68))
            add(self.page, label('Ролик удаляется после проверки. Подготовка AV1 может занять до двух минут.', 'dim', 'small', width=70))
        buttons = add(self.page, box(False, 8))
        self.start_button = add(buttons, button('З_апустить mpv', self.start, True))
        self.start_button.set_tooltip_text('Создать и воспроизвести ролик (Ctrl+Enter)')
        self.cpu_button = add(buttons, button('На _процессоре', lambda: self.start(software=True)))
        self.cpu_button.set_tooltip_text('Отключить аппаратное декодирование на один запуск (Ctrl+Shift+Enter)')
        if self.report:
            add(buttons, button('_Копировать отчёт', self.copy))
        self.page.show_all()

    def changed(self, choice):
        self.profile = choice.get_active_id()
        if self.report:
            self.report = None
            self.owner.title()
            # GTK still updates the combo after emitting changed. Only
            # replace the old results after the current signal has returned.
            GLib.idle_add(self.reset, choice)
        self.owner.status.set_text('Профиль выбран')

    def reset(self, choice):
        if self.owner.alive and not self.owner.busy and self is self.owner.video and choice is self.choice:
            self.draw()
            self.choice.grab_focus()
        return False

    def playing(self):
        if self.owner.alive and not self.cancel.is_set():
            self.owner.status.set_text('Идёт воспроизведение…')
        return False

    def start(self, *, software=False):
        owner = self.owner
        if owner.busy:
            return
        owner.busy = True
        owner.task = 'video'
        owner.refresh.set_sensitive(False)
        self.choice.set_sensitive(False)
        self.start_button.set_sensitive(False)
        self.cpu_button.set_sensitive(False)
        owner.status.set_text('Готовим ролик   ·   ' + video.TITLES[self.profile])
        owner.title()

        def run():
            result = video.measure(self.profile, self.cancel, lambda: GLib.idle_add(self.playing),
                                   method='no' if software else 'auto')
            GLib.idle_add(self.finish, result)

        threading.Thread(target=run, daemon=False).start()


class Settings:
    def __init__(self):
        self.window = style(Gtk.Window(title='Графика NekoOS'), 'graphics')
        self.window.set_icon_name('video-display')
        self.window.set_position(Gtk.WindowPosition.CENTER)
        area = geometry()
        self.window.set_default_size(min(area.width - 44, 690), min(area.height - 70, 574))
        self.window.connect('destroy', self.closed)
        self.window.connect('key-press-event', self.key)
        page = box(space=0)
        self.window.add(page)
        self.content = add(page, box(space=0), True)
        footer = add(page, box(False, 10, 10, 'bar'))
        self.status = add(footer, label('', 'small', 'dim', width=26), True)
        self.refresh = add(footer, button('_Обновить', self.request))
        self.refresh.set_tooltip_text('Повторить проверку (Ctrl+R или F5)')
        add(footer, button('_Закрыть', self.window.close, True))
        self.page = 'overview'
        self.scene = self.video = self.task = None
        self.observer = None
        self.stack = None
        self.busy = False
        self.alive = True
        self.window.show_all()
        self.request()

    def closed(self, *_):
        self.alive = False
        if self.scene:
            self.scene.cancel.set()
        if self.video:
            self.video.cancel.set()

    def key(self, widget, event):
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if event.keyval == Gdk.KEY_Escape:
            self.window.close()
        elif event.keyval == Gdk.KEY_F5 or (ctrl and event.keyval in (Gdk.KEY_r, Gdk.KEY_R, Gdk.KEY_Cyrillic_ka)):
            self.request()
        elif ctrl and event.keyval in (Gdk.KEY_k, Gdk.KEY_K, Gdk.KEY_Cyrillic_el):
            self.inspect_window()
        elif ctrl and self.stack and event.keyval in (Gdk.KEY_1, Gdk.KEY_2, Gdk.KEY_3, Gdk.KEY_4):
            self.stack.set_visible_child_name({Gdk.KEY_1: 'overview', Gdk.KEY_2: 'plans',
                                               Gdk.KEY_3: 'scene', Gdk.KEY_4: 'video'}[event.keyval])
        elif ctrl and self.stack and self.stack.get_visible_child_name() in ('scene', 'video'):
            check = self.scene if self.stack.get_visible_child_name() == 'scene' else self.video
            if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                if check is self.video and event.state & Gdk.ModifierType.SHIFT_MASK:
                    check.start(software=True)
                elif check is self.scene and event.state & Gdk.ModifierType.SHIFT_MASK:
                    if check.offer_prime:
                        check.start(prime=True)
                    else:
                        self.status.set_text('NVIDIA PRIME недоступен')
                else:
                    check.start()
            elif check is self.scene and event.keyval in (Gdk.KEY_s, Gdk.KEY_S, Gdk.KEY_Cyrillic_yeru, Gdk.KEY_Cyrillic_YERU):
                check.save()
            elif (event.state & Gdk.ModifierType.SHIFT_MASK and check.report and not self.busy
                  and event.keyval in (Gdk.KEY_c, Gdk.KEY_C, Gdk.KEY_Cyrillic_es, Gdk.KEY_Cyrillic_ES)):
                check.copy()
            else:
                return False
        else:
            return False
        return True

    def inspect_window(self):
        if self.busy:
            return
        if not self.observer or not self.observer.alive:
            self.observer = WindowCheck(self.window.get_application(), parent=self.window)
        self.observer.window.present()

    def request(self, *_):
        if self.busy:
            return
        self.busy = True
        self.refresh.set_sensitive(False)
        self.window.set_title('Проверяем графику')
        self.status.set_text('Получаем сведения…')
        if self.stack:
            self.page = self.stack.get_visible_child_name()
        self.stack = None
        for child in self.content.get_children():
            child.destroy()
        spinner = add(self.content, Gtk.Spinner(), True)
        spinner.set_halign(Gtk.Align.CENTER)
        spinner.set_valign(Gtk.Align.CENTER)
        spinner.set_size_request(32, 32)
        spinner.start()
        self.content.show_all()

        def run():
            GLib.idle_add(self.show, read_state())

        threading.Thread(target=run, daemon=True).start()

    def show(self, data):
        if not self.alive:
            return False
        for child in self.content.get_children():
            child.destroy()
        if data is None:
            warn(self.content, ['inventory'])
            self.status.set_text('Нет данных')
        else:
            add(self.content, header(data))
            self.stack = Gtk.Stack()
            self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
            switch = Gtk.StackSwitcher(stack=self.stack, halign=Gtk.Align.CENTER)
            switch.set_margin_top(12)
            add(self.content, switch)
            add(self.content, self.stack, True)
            self.stack.add_titled(scroll(overview(data)), 'overview', 'Обзор')
            self.stack.add_titled(scroll(plans(data)), 'plans', 'Драйверы')
            self.scene = ScenePage(self, frames.PRIME.is_file() or
                                   any(c['pci'].startswith('10de:') for c in data['cards']))
            self.stack.add_titled(scroll(self.scene.page), 'scene', 'Кадры')
            self.video = VideoPage(self)
            self.stack.add_titled(scroll(self.video.page), 'video', 'Видео')
            self.status.set_text('Без изменений в системе')
        self.content.show_all()
        if self.stack:
            self.stack.set_visible_child_name(self.page)
            self.stack.connect('notify::visible-child-name', self.title)
        self.busy = False
        self.refresh.set_sensitive(True)
        self.title()
        return False

    def title(self, *_):
        if self.stack:
            page = self.stack.get_visible_child_name()
            title = {'overview': '', 'plans': ' — Драйверы', 'scene': ' — Кадры', 'video': ' — Видео'}[page]
            if page == 'video':
                if self.task == 'video':
                    title = ' — Проверка видео'
                elif self.video.report:
                    title = ' — Результаты видео'
            if page == 'scene':
                if self.task == 'scene':
                    title = ' — Проверка кадров'
                elif self.scene.report:
                    title = ' — Сравнение' if len(self.scene.pair) >= 2 else ' — Результаты'
            self.window.set_title('Графика NekoOS' + title)
        else:
            self.window.set_title('Графика недоступна')


def welcome(state, open_settings):
    """A first-login card in the corner, without grabbing keyboard focus."""
    window = style(Gtk.Window(title='Видеоадаптеры NekoOS'), 'graphics')
    window.set_decorated(False)
    window.set_resizable(False)
    window.set_default_size(326, -1)
    window.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
    window.set_accept_focus(False)
    window.set_focus_on_map(False)
    window.set_skip_taskbar_hint(True)
    window.set_skip_pager_hint(True)
    window.set_keep_above(True)
    page = box(space=6, pad=15, kind='card')
    window.add(page)
    add(page, label('ГРАФИКА   /   NEKOOS', 'kicker', width=0))
    cards = Counter((model(c), driver(c)) for c in state['cards'])
    for (name, bound), count in list(cards.items())[:2]:
        title = name + (f' × {count}' if count > 1 else '')
        add(page, label(title, 'medium', width=34))
        add(page, label(bound, 'small', 'dim', width=40))
    add(page, label(MODES[state['gl']['mode']], width=38))
    actions = box(False, space=7)
    page.inset.pack_end(actions, False, False, 0)
    add(actions, button('Подробнее', open_settings, True))
    add(actions, button('Скрыть', window.close))
    area = geometry()

    def place(_, rect):
        window.move(area.x + area.width - rect.width - 14, area.y + 14)

    window.connect('size-allocate', place)
    window.show_all()

    def hide():
        nonlocal timer
        timer = None
        window.destroy()
        return False

    def closed(*_):
        if timer is not None:
            GLib.source_remove(timer)

    timer = GLib.timeout_add_seconds(10, hide)
    window.connect('destroy', closed)
    return window


class Graphics:
    """Keep the first-login notification and the settings window mutually exclusive."""
    def __init__(self, app):
        self.app = app
        self.card = None
        self.settings = None
        self.game = None
        self.started = False
        app.connect('command-line', self.command)

    def command(self, app, command):
        request = command.get_arguments()[1:]
        if len(request) == 2 and request[0] == 'game':
            try:
                frames.number(request[1], 1, 2**32 - 1)
            except ValueError:
                return 2
            self.started = True
            if self.card:
                self.card.destroy()
            if self.game and self.game.alive and self.game.appid != request[1]:
                self.game.window.destroy()
            if not self.game or not self.game.alive:
                self.game = WindowCheck(app, request[1])
            self.game.window.present()
        elif request == ['welcome']:
            if not self.started:
                self.started = True
                app.hold()

                def check():
                    GLib.idle_add(self.show_card, read_state())

                threading.Thread(target=check, daemon=True).start()
        else:
            self.open_settings()
        return 0

    def show_card(self, state):
        try:
            # The user may already have opened (and closed) settings during the check.
            if not self.settings and not self.game and state and state['cards']:
                self.card = welcome(state, self.open_settings)
                self.app.add_window(self.card)
                self.card.connect('destroy', self.card_closed)
        finally:
            self.app.release()
        return False

    def card_closed(self, *_):
        self.card = None

    def open_settings(self, *_):
        self.started = True
        if self.settings is None or not self.settings.alive:
            self.settings = Settings()
            self.app.add_window(self.settings.window)
        if self.card:
            self.card.destroy()
        self.settings.window.present()


def main():
    parser = argparse.ArgumentParser(description='Графика NekoOS', allow_abbrev=False)
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--json', action='store_true', help='Вывести сведения в JSON')
    options.add_argument('--render', action='store_true', help='Проверить OpenGL и Vulkan, вывести отчёт в JSON')
    parser.add_argument('--interactive', action='store_true', help='Ждать ввода пользователя при --render')
    parser.add_argument('--prime', action='store_true', help='Запросить NVIDIA PRIME только для --render')
    options.add_argument('--video', choices=tuple(video.TITLES), help='Показать ролик в mpv и вывести JSON')
    options.add_argument('--window-gpu', nargs='?', const=False, metavar='APPID',
                         help='Проверить активное окно X11 и вывести JSON. AppID ограничивает проверку игрой.')
    options.add_argument('--game', metavar='APPID', help='Открыть проверку видеокарты игры из Steam')
    options.add_argument('--welcome', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.interactive and not args.render:
        parser.error('--interactive требует --render')
    if args.prime and not args.render:
        parser.error('--prime требует --render')
    for identity in (args.game, None if args.window_gpu is False else args.window_gpu):
        if identity is not None:
            try:
                frames.number(identity, 1, 2**32 - 1)
            except ValueError:
                parser.error('Укажите числовой AppID.')
    if args.window_gpu is not None:
        report = frames.observe_window(args.window_gpu or None)
        print(json.dumps(report, separators=(',', ':')))
        raise SystemExit(0 if report['status'] == 'sampled' else 1)
    if args.video:
        report = video.measure(args.video)
        print(json.dumps(report, ensure_ascii=False, separators=(',', ':')))
        raise SystemExit(0 if report['status'] == 'played' else 1)
    if args.render:
        try:
            report = frames.measure(args.interactive, prime=args.prime)
        except diagnostics.ERRORS:
            raise SystemExit('Не удалось получить сведения для проверки кадров.')
        print(json.dumps(report, ensure_ascii=False, separators=(',', ':')))
        raise SystemExit(0 if frames.successful(report) else 1)
    if args.json:
        try:
            print(json.dumps(diagnostics.collect(), ensure_ascii=False))
        except diagnostics.ERRORS:
            raise SystemExit('Не удалось получить сведения о видеокарте.')
        return
    global Gtk, Gdk, GLib, Pango
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango
    GLib.set_prgname('neko-graphics')
    if not Gtk.init_check()[0]:
        raise SystemExit('Откройте настройки из графического сеанса.')
    provider = Gtk.CssProvider()
    provider.load_from_data(STYLE)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    app = Gtk.Application(application_id='org.nekoos.Graphics',
                          flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
    Graphics(app)
    request = ['game', args.game] if args.game else ['welcome' if args.welcome else 'open']
    raise SystemExit(app.run(['neko-graphics', *request]))


if __name__ == '__main__':
    main()
