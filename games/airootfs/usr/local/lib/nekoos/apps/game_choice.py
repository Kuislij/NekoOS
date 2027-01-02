"""Per-game advice and private observations. Never change Steam, a game or its saves."""
from contextlib import suppress
from datetime import date
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import statistics
import subprocess

import game_sources as sources

ROOT = '.local/state/nekoos/game-choice'
ANALYZER = Path(__file__).with_name('frame-log')
LIMIT = 16 * 1024**2
LOG_OPTIONS = 'MANGOHUD_CONFIG=log_interval=0,log_duration=45,permit_upload=0,output_folder="$HOME" mangohud %command%'
MODES = {'linux': 'Linux', 'proton': 'Windows через Proton'}
SETTINGS = {'auto': 'Как выбрал Steam', **MODES}
CHECKS = {'play': 'Запуск и стабильность', 'graphics': 'Изображение', 'audio': 'Звук',
          'input': 'Управление', 'save': 'Загрузка сохранения', 'online': 'Сетевая игра'}
STATES = {'unknown': 'Нет данных', 'ok': 'Работает', 'fail': 'Проблема', 'na': 'Не требуется'}


def new_trial():
    return dict(checks=dict.fromkeys(CHECKS, 'unknown'), build='', runtime='', scene='',
                measured=False, runs=[], checked='')


def blank(identity):
    return dict(schema=1, appid=sources.appid(identity), store=None, online=False, current=None, previous=None,
                trials={key: new_trial() for key in MODES})


def valid(value):
    if not value:
        raise ValueError('Не удалось проверить сохранённые сведения об игре.')


def plain(text, length):
    return isinstance(text, str) and len(text) <= length and text.isprintable()


def is_day(value):
    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value


def validate_run(run):
    keys = {'frames', 'seconds', 'fps', 'p95_ms', 'p99_ms', 'over50', 'peak_rss_gib', 'software',
            'file', 'system'}
    valid(type(run) is dict and set(run) == keys and type(run['software']) is bool)
    for key in ('file', 'system'):
        valid(isinstance(run[key], str) and re.fullmatch('[a-f0-9]{64}', run[key]))
    valid(type(run['frames']) is int and 120 <= run['frames'] <= 120000)
    valid(type(run['over50']) is int and 0 <= run['over50'] <= run['frames'])
    for key in ('seconds', 'fps', 'p95_ms', 'p99_ms', 'peak_rss_gib'):
        valid(type(run[key]) in (float, int) and 0 <= run[key] <= 10_000_000 and math.isfinite(run[key]))
    valid(29 <= run['seconds'] and 0 < run['fps'] and 0 < run['p95_ms'] <= run['p99_ms'] <= 60000)
    valid(math.isclose(run['frames'] / run['seconds'], run['fps'], rel_tol=0.001, abs_tol=0.001))


def validate(record, identity):
    valid(type(record) is dict and set(record) == set(blank(identity)) and type(record['schema']) is int
          and record['schema'] == 1 and record['appid'] == identity and type(record['online']) is bool)
    for item in (record['current'], record['previous']):
        if item is not None:
            valid(type(item) is dict and set(item) == {'method', 'setting'} and item['method'] in SETTINGS
                  and plain(item['setting'], 80) and (item['method'] == 'auto') == (item['setting'] == ''))
    game = record['store']
    if game is not None:
        valid(type(game) is dict and set(game) == {'id', 'name', 'linux', 'windows', 'checked'}
              and game['id'] == identity and sources.title(game['name']) == game['name']
              and type(game['linux']) is bool and type(game['windows']) is bool and is_day(game['checked']))
    valid(type(record['trials']) is dict and set(record['trials']) == set(MODES))
    seen = set()
    for trial in record['trials'].values():
        valid(type(trial) is dict and set(trial) == set(new_trial()) and type(trial['checks']) is dict
              and set(trial['checks']) == set(CHECKS) and all(v in STATES for v in trial['checks'].values()))
        valid(trial['checks']['play'] != 'na' and trial['checks']['graphics'] != 'na'
              and trial['checks']['input'] != 'na')
        valid(plain(trial['scene'], 100) and plain(trial['runtime'], 80)
              and isinstance(trial['build'], str) and re.fullmatch('[0-9]{0,20}', trial['build'])
              and type(trial['measured']) is bool and isinstance(trial['runs'], list) and len(trial['runs']) <= 3)
        valid(trial == new_trial() or is_day(trial['checked']))
        for run in trial['runs']:
            validate_run(run)
            valid(run['file'] not in seen)
            seen.add(run['file'])
    return record


def _read(fd, identity):
    try:
        data = sources.read_file(identity + '.json', 32000, fd)
    except FileNotFoundError:
        return blank(identity), None
    try:
        item = json.loads(data, object_pairs_hook=lambda pairs: dict(sources.unique(pairs)))
        return validate(item, identity), hashlib.sha256(data).hexdigest()
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        raise ValueError('Запись об игре повреждена. Исходный файл сохранён.') from None


def read(identity, home=None):
    key = sources.appid(identity)
    try:
        with sources.owned_directory(home or Path.home(), ROOT) as directory:
            return _read(directory, key)
    except FileNotFoundError:
        return blank(key), None


def save(record, expected, home=None):
    key = sources.appid(record['appid'])
    validate(record, key)
    data = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    valid(len(data) <= 32000)
    with sources.owned_directory(home or Path.home(), ROOT, create=True) as directory:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if _read(directory, key)[1] != expected:
            raise ValueError('Данные изменились в другом окне. Откройте игру заново.')
        temp = '.' + secrets.token_hex(16)
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, key + '.json', src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=directory)
    return hashlib.sha256(data).hexdigest()


def remember(record, method, setting):
    # This records the user's own report of the setting they just selected in Steam.
    setting = '' if method == 'auto' else setting.strip()
    if method not in SETTINGS or not plain(setting, 80) or (method != 'auto' and not setting):
        raise ValueError('Для возврата укажите точное название, как в свойствах игры.')
    choice = dict(method=method, setting=setting)
    if choice != record['current']:
        record['previous'], record['current'] = record['current'], choice


def check_unused(record, digests):
    if any(old['file'] in digests for item in record['trials'].values() for old in item['runs']):
        raise ValueError('Этот журнал уже учтён. Для повтора нужна другая запись.')


def analyze(path, *, record=None):
    data = sources.read_file(path, LIMIT)
    try:
        result = subprocess.run([str(ANALYZER)], input=data, capture_output=True, timeout=5,
                                env={'LC_ALL': 'C'}, cwd='/')
    except (OSError, subprocess.SubprocessError):
        raise ValueError('Не удалось запустить анализ кадров в этом профиле.') from None
    if result.returncode:
        message = {b'short': 'Нужны хотя бы 30 секунд и 120 кадров. Запишите 45 секунд после прогрева.',
                   b'sampling': 'В журнале пропущены кадры. Для записи нужен log_interval=0.',
                   b'virtual': 'В журнале видна виртуальная графика или WSL. Запишите сцену на самом ноутбуке.',
                   b'adapter': 'В заголовке нет однозначной модели GPU. Проверьте исходный журнал MangoHud.'}
        raise ValueError(message.get(result.stderr.strip(), 'Выберите полный CSV MangoHud 0.8.4 без суффикса _summary.'))
    run = json.loads(result.stdout)
    # The parser accepts both LF and CRLF. Normalize only the fingerprint,
    # after checking the original bytes. The source file stays untouched.
    canonical = data.replace(b'\r\n', b'\n')
    start = canonical.index(b'\n') + 1
    header = canonical[start:canonical.index(b'\n', start)]
    run['system'] = hashlib.sha256(header).hexdigest()
    run['file'] = hashlib.sha256(canonical).hexdigest()
    if record is not None and any(t['runs'] for t in record['trials'].values()):
        # Older releases stored the hash of the raw bytes. Recognize files
        # already imported on either platform without rewriting saved notes.
        check_unused(record, {run['file'], hashlib.sha256(data).hexdigest(),
                              hashlib.sha256(canonical.replace(b'\n', b'\r\n')).hexdigest()})
    validate_run(run)
    return run


def add_run(record, mode, run):
    validate_run(run)
    check_unused(record, {run['file']})
    trial = record['trials'][mode]
    if len(trial['runs']) >= 3:
        raise ValueError('Уже есть три записи. Перед новой серией уберите старые замеры.')
    if any(run['system'] != old['system'] for old in trial['runs']):
        raise ValueError('Условия записи изменились. Начните новую серию.')
    trial['runs'].append(run)
    trial['checked'] = date.today().isoformat()


def summarize(trial):
    rows = trial['runs']
    if not rows:
        return ''
    median = lambda k: statistics.median(row[k] for row in rows)
    peaks = [row['peak_rss_gib'] for row in rows]
    memory = f'{max(peaks):.2f} ГиБ' if all(peaks) else 'нет данных'
    rates = [row['fps'] for row in rows]
    spread = f' ({min(rates):.0f}–{max(rates):.0f})' if len(rows) > 1 else ''
    stalls = statistics.median(r['over50'] * 60 / r['seconds'] for r in rows)
    return (f"{len(rows)} × {median('seconds'):.0f} с   ·   {median('fps'):.1f} FPS{spread}\n"
            f"P95 {median('p95_ms'):.1f} мс   ·   P99 {median('p99_ms'):.1f} мс\n"
            f"Дольше 50 мс   ·   {stalls:.1f} в минуту\nПик памяти процесса   ·   {memory}")


def performance(trials):
    """Conservative local heuristics, never select a runtime or change a Steam setting here."""
    linux, proton = trials['linux'], trials['proton']
    items = [*linux['runs'], *proton['runs']]
    if not items:
        return 'linux', 'По вашим отметкам работают обе версии. Выбираем Linux. Скорость не сравнивали.'
    if any(row['software'] for row in items):
        return None, 'Есть программная отрисовка. Эти записи не сравниваем с работой видеокарты.'
    if not linux['runs'] or not proton['runs']:
        return None, 'Замеры есть для одного варианта. Сравнения скорости пока нет.'
    if (not linux['build'] or linux['build'] != proton['build'] or not linux['scene'].strip()
            or linux['scene'] != proton['scene'] or not all(t['runtime'].strip() for t in (linux, proton))
            or not all(t['measured'] for t in (linux, proton)) or len({r['system'] for r in items}) != 1
            or max(r['seconds'] for r in items) > min(r['seconds'] for r in items) * 1.1):
        return None, 'Для сравнения нужны одна сборка, стенд, сцена и длительность. Укажите версии и условия.'
    if min(len(linux['runs']), len(proton['runs'])) < 2:
        return None, 'Одна пара замеров даёт ориентир. Для вывода повторите сцену в каждом варианте.'

    def signal(field, fraction, absolute=0):
        def values(trial):
            return [r[field] if field != 'stalls' else r['over50'] * 60 / r['seconds'] for r in trial['runs']]
        a, b = values(linux), values(proton)
        if max(a) * (1 + fraction) + absolute < min(b):
            return 1 if field == 'fps' else -1
        if max(b) * (1 + fraction) + absolute < min(a):
            return -1 if field == 'fps' else 1
        return 0

    # -1 favours Linux, +1 favours Proton. Require non-overlapping repetitions.
    metrics = [(signal('p99_ms', .10), 'меньше задержек на медленных кадрах'),
               (signal('stalls', .10, 2), 'реже кадры дольше 50 мс'),
               (signal('p95_ms', .10), 'более ровная отрисовка'),
               (signal('fps', .05), 'выше средний FPS')]
    if all(r['peak_rss_gib'] > 0 for r in items):
        metrics.append((signal('peak_rss_gib', .20, .25), 'меньше памяти процесса'))
    directions = {score for score, _ in metrics if score}
    if len(directions) == 2:
        return None, 'Есть компромисс между показателями. Выберите более важные для вас и сохраните настройку.'
    for score, reason in metrics:
        if score:
            return ('linux' if score < 0 else 'proton'), 'В ваших повторных замерах ' + reason + '.'
    return 'linux', 'В повторных замерах нет устойчивого преимущества. При прочих равных выбираем Linux.'


def pending(installation):
    return installation is not None and installation.get('phase') != 'listed'


def outcome(trial, online, build='', *, installation=None):
    if trial['checked'] and pending(installation):
        return 'stale', 'Прошлая проверка. Состояние файлов изменилось или неизвестно.'
    if trial['checked'] and build and trial['build'] != build:
        return 'stale', 'Обновилась игра или не указан BuildID'
    required = [key for key in CHECKS if key != 'online' or online]
    failed = [CHECKS[key] for key in required if trial['checks'][key] == 'fail']
    if failed:
        return 'fail', 'Проблема — ' + ', '.join(failed).lower()
    unknown = [key for key in required if trial['checks'][key] == 'unknown'
               or (key == 'online' and trial['checks'][key] == 'na')]
    if unknown:
        return 'unknown', 'Проверено %d из %d' % (len(required) - len(unknown), len(required))
    return 'ok', 'Работает по вашим отметкам'


def recommend(record, build='', *, installation=None):
    """Return a suggestion and its evidence. A choice recorded in Steam always stays in place."""
    if pending(installation):
        return None, ('Сначала проверьте игру в разделе «Загрузки» Steam. '
                      'Затем нажмите F5, чтобы перечитать запись с диска.')
    trials = record['trials']
    status = {m: outcome(t, record['online'], build)[0] for m, t in trials.items()}
    store = record['store']
    offered = {'linux': store and store['linux'], 'proton': store and store['windows']}
    good = [m for m in MODES if status[m] == 'ok']
    if store and any(not offered[m] for m in good):
        return None, 'Ваша проверка и список сборок в Steam расходятся. Уточните доступность версии в библиотеке.'
    if len(good) == 2:
        if trials['linux']['build'] != trials['proton']['build']:
            return None, 'У проверенных вариантов разные BuildID. Проверьте текущую сборку игры.'
        mode, explanation = performance(trials)
        return mode, explanation
    if good:
        return good[0], 'В ваших проверках этот вариант прошёл все нужные действия.'
    if all(value == 'fail' for value in status.values()):
        return None, 'Проблемы у обоих вариантов. Проверьте ограничения и данные разработчика.'
    if not store:
        return None, 'Проверьте доступные сборки в Steam или отметьте, что работает у вас.'
    # A store entry is not current evidence about the user's build. In
    # particular never re-use an old online=ok after the manifest changes.
    options = [m for m in MODES if offered[m] and status[m] not in ('fail', 'stale')]
    if any(offered[m] and status[m] == 'stale' for m in MODES):
        return None, 'Изменился BuildID. Проверьте выбранный вариант ещё раз, прежде чем сравнивать сборки.'
    if not options:
        return None, 'Пока нет подходящего варианта. Проверьте ограничения и поддержку издателя.'
    if record['online'] and not any(trials[m]['checks']['online'] == 'ok' for m in options):
        return None, 'Сетевой режим не подтверждён. Сначала уточните поддержку у издателя игры.'
    if record['online']:
        options = [m for m in options if trials[m]['checks']['online'] == 'ok']
    if options[0] == 'linux':
        return 'linux', 'Steam указывает сборку Linux. Начните с неё. Вторую загружать пока незачем.'
    return 'proton', ('В магазине есть версия Windows. Проверьте поддержку Proton и ограничения издателя. '
                      'Работа игры здесь пока не подтверждена.')
