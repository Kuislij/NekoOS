"""Replay a session series offline. A valid measurement can still rule out an optimization."""
import hashlib
import json
import re
import subprocess

import arch_compare as limits
import arch_session as session
import arch_vm as vm

STATUS = {'gain': 'устойчивый выигрыш', 'review': 'нужен повтор',
          'blocked': 'не применять', 'exploratory': 'предварительный замер'}
LABEL = {'offline': 'Без сети', 'online': 'С сетью', 'fresh': 'первый вход', 'reboot': 'повторный вход'}
COLUMNS = ('input_ms', 'folder_ms', 'loaded_input_p95_ms', 'loaded_document_ms',
           'recovered_input_p95_ms', 'recovered_document_ms')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def object_fields(items):
    result = dict(items)
    require(len(items) == len(result), 'Повторяющееся поле в отчёте')
    return result


def numeric(value):
    return type(value) in (float, int) and 0 <= value < 2 ** 63


def same(left, right):
    def canonical(value):
        return json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return canonical(left) == canonical(right)


def validate(data):
    require(type(data['format']) is int and data['format'] == 1 and data['scenario'] == 'session'
            and data['result'] == 'passed' and data['source_dirty'] is False,
            'Нужна завершённая серия из чистой копии проекта')
    require(re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', data['commit']), 'Неизвестный коммит')
    sources = data['inputs_sha256']
    require(set(sources) == set(session.inputs(data['profiles'][-1])) and
            all(re.fullmatch(r'[0-9a-f]{64}', value)
                for value in (data['system_sha256'], data['packages_sha256'], *sources.values())),
            'Не записан состав проверяемой системы или инструментов')
    machine = data['machine']
    network, count = machine['network'], data['pairs']
    profiles = data['profiles']
    experiment = profiles[-1]
    require(profiles == ['baseline'] + ([experiment] if experiment != 'baseline' else [])
            and all(name in machine for name in limits.MACHINE_KEYS)
            and machine['memory'] in ('1280M', '1536M', '2048M') and machine['guest_idle_seconds'] == 5,
            'Неизвестная конфигурация стенда')
    rows = data['samples']
    require(len(rows) == 2 * len(list(session.plan(network, experiment, count))),
            'Не все загрузки завершены')
    first = rows[0]['guest']
    for row in rows:
        guest = row['guest']
        require(type(row['pair']) is int and guest['packages_sha256'] == data['packages_sha256']
                and guest['window_s'] == 5 and all(guest[name] and guest[name] == first[name]
                for name in ('display', 'kernel', 'versions')), 'Условия изменились между загрузками')
        require(all(numeric(value) for value in row['host_events_ms'].values())
                and all(numeric(value) for value in guest['desktop'].values())
                and all(numeric(value) for value in guest['processes_ms'].values()),
                'Некорректное время запуска')
        delay = machine.get('settled_delay_seconds')
        require(('settled_delay_seconds' not in machine and 'settled' not in guest)
                or (type(delay) is int and delay == 15 and 'settled' in guest),
                'Не совпадает расписание контрольного простоя')
        observations = [*guest['observations'], guest['settled']] if delay else guest['observations']
        for observation in observations:
            require(all(numeric(observation[name]) for name in (
                'interval_ms', 'matched_tasks', 'wakeups', 'wakeup_interval_ms',
                'cpu_busy_pct', 'memory_used_bytes', 'memory_available_bytes', 'swap_used_bytes',
                'disk_read_bytes', 'disk_written_bytes'))
                and observation['matched_tasks'] <= min(observation['seen_before'], observation['seen_after'])
                and 0 < sum(observation['wakeup_top'].values()) <= observation['wakeups'],
                'Некорректные счётчики фоновой работы')
    if experiment == 'vm-initrd':
        session.verify_images(data['boot_images'], rows)
    else:
        require('boot_images' not in data, 'Неожиданная замена загрузочного образа')
    actual = session.paired(rows, network, experiment, count)
    medians = session.summary(rows)
    require(same(data['comparison'], actual) and same(data['summary'], medians),
            'Результаты не совпали с пересчётом по исходным замерам')
    full = network == 'both' and count >= limits.MIN_SAMPLES and len(profiles) == 2
    return dict(commit=data['commit'], boots=len(rows), pairs=count,
                experiment=experiment, complete_matrix=full, summary=medians,
                comparison=actual, decision=actual['verdict'] if full else 'exploratory')


def verify_sources(data):
    """Match the exact Git blobs. Never run or check out code from a report."""
    for name in session.inputs(data['profiles'][-1]):
        ref = data['commit'] + ':' + name
        raw = subprocess.check_output(['git', 'cat-file', 'blob', ref], cwd=vm.ROOT,
                                      stderr=subprocess.DEVNULL, timeout=15)
        require(hashlib.sha256(raw).hexdigest() == data['inputs_sha256'][name],
                f'Не совпадает входной файл {name}')


def inspect(path, check_sources=False):
    try:
        require(vm.safe_regular(path).st_size <= 16 * 1024**2, 'Слишком большой файл измерений')
        raw = vm.read_regular(path)
        data = json.loads(raw, object_pairs_hook=object_fields)
        result = validate(data)
        if check_sources:
            verify_sources(data)
        return dict(report_sha256=hashlib.sha256(raw).hexdigest(), checked_git=check_sources, **result)
    except (AttributeError, IndexError, KeyError, TypeError, RecursionError, OverflowError) as error:
        raise ValueError('Неверная структура отчёта о входе') from error


def describe(result):
    lines = [f"Загрузок {result['boots']} · {result['experiment']} · {STATUS[result['decision']]}",
             'Медианы, мс · ввод / папка · под нагрузкой p95 ввода / документ · после p95 ввода / документ']
    for key, row in result['summary'].items():
        link, phase, variant = key.split('/')
        values = [f'{row[k]:g}' for k in COLUMNS]
        measures = ' · '.join(' / '.join(values[i:i+2]) for i in range(0, len(values), 2))
        lines.append(f'{LABEL[link]}, {LABEL[phase]}, {variant} · {measures}')
    for key, fields in result['comparison'].get('by_phase', {}).items():
        alerts = [k for k, item in fields.items() if item['status'] != 'pass' or not item.get('consistent_gain', True)]
        if alerts:
            link, phase = key.split('/')
            lines.append(f"{LABEL[link]}, {LABEL[phase]} · проверить " + ', '.join(alerts))
    return '\n'.join(lines)


def main(args):
    result = inspect(args.report, args.check_sources)
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else describe(result))
    if args.require_gain:
        return {'gain': 0, 'blocked': 2}.get(result['decision'], 3)
    return 0
