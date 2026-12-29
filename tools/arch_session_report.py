"""Replay a session series offline. A valid measurement can still rule out an optimization."""
import json
import re

import arch_compare as limits
import arch_session as session
from arch_report import replay, require, same, verify_blob

STATUS = {'gain': 'устойчивый выигрыш', 'review': 'нужен повтор',
          'blocked': 'не применять', 'exploratory': 'предварительный замер'}
LABEL = {'offline': 'Без сети', 'online': 'С сетью', 'fresh': 'первый вход', 'reboot': 'повторный вход'}
COLUMNS = ('input_ms', 'folder_ms', 'loaded_input_p95_ms', 'loaded_document_ms',
           'recovered_input_p95_ms', 'recovered_document_ms')


def numeric(value):
    return type(value) in (float, int) and 0 <= value < 2 ** 63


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
                and all(type(observation[k]) is int and observation[k] > 0
                        for k in ('matched_tasks', 'seen_before', 'seen_after', 'wakeups'))
                and observation['matched_tasks'] <= min(observation['seen_before'], observation['seen_after'])
                and 0 < len(observation['wakeup_top']) <= min(10, observation['matched_tasks'])
                and all(type(n) is int and n > 0 for n in observation['wakeup_top'].values())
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
    return dict(commit=data['commit'], boots=len(rows), pairs=count, boot_images=data.get('boot_images'),
                experiment=experiment, complete_matrix=full, summary=medians,
                comparison=actual, decision=actual['verdict'] if full else 'exploratory')


def verify_sources(data):
    """Match the exact Git blobs. Never run or check out code from a report."""
    for name in session.inputs(data['profiles'][-1]):
        verify_blob(data['commit'], name, data['inputs_sha256'][name])


def inspect(path, check_sources=False):
    return replay(path, validate, verify_sources, check_sources)


def describe(result):
    lines = [f"Загрузок {result['boots']} · {result['experiment']} · {STATUS[result['decision']]}",
             'Медианы, мс · ввод / папка · под нагрузкой p95 ввода / документ · после p95 ввода / документ']
    for key, row in result['summary'].items():
        link, phase, variant = key.split('/')
        values = [f'{row[k]:g}' for k in COLUMNS]
        measures = ' · '.join(' / '.join(values[i:i+2]) for i in range(0, len(values), 2))
        lines.append(f'{LABEL[link]}, {LABEL[phase]}, {variant} · {measures}')
    if result.get('boot_images'):
        for variant, image in result['boot_images'].items():
            lines.append(f"{variant} · initramfs {image['size_bytes']/2**20:.2f} МиБ · "
                         f"модулей {image['modules']} · сборка {image['build_ms']} мс")
        lines.append('Медианы, мс · до ядра (оценка) / ядро / initramfs / от корневого раздела до Xfce')
        for key, row in result['summary'].items():
            stages = ('before_kernel_estimate_ms', 'kernel_ms', 'initrd_ms', 'userspace_to_shell_ms')
            lines.append(key + ' · ' + ' / '.join(f'{row[k]:.1f}' for k in stages))
    if all('settled_wakeups_per_s' in row for row in result['summary'].values()):
        lines.append('Пробуждения в секунду · до нагрузки / сразу после / через 15 с · поздний простой, CPU и память')
        for key, row in result['summary'].items():
            rates = ' / '.join(f"{row[stage + '_wakeups_per_s']:.1f}" for stage in ('idle', 'recovered', 'settled'))
            lines.append(f"{key} · {rates} · {row['settled_cpu_busy_pct']:.2f}% · "
                         f"{row['settled_memory_used_bytes']/2**20:.1f} МиБ")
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
