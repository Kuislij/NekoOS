#!/usr/bin/env python3
"""Compare compatible desktop trials. Exit nonzero on a regression or incomplete evidence."""
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median

import arch_benchmark as bench
import arch_latency as latency

PHASES = ('fresh', 'reboot')
MIN_SAMPLES = 5
# Resolution / background noise floors. Durations use ms, CPU uses percentage
# points (not a ratio), storage is in bytes. No candidate data are used here.
MIB = 1024**2
FLOORS = {
    'boot': {k: 250 for k in ('vm_to_input_ms', 'vm_to_desktop_ms', 'guest_input_ms', 'guest_desktop_ms',
                              'before_guest_estimate_ms')},
    'applications': {f'{name}_{launch}_{event}_ms': 70 for name in ('firefox', 'thunar', 'mousepad')
                     for launch in ('first', 'repeat') for event in ('window', 'action')},
    'idle': {'guest_idle_cpu_busy_pct': 0.5, 'guest_idle_memory_used_bytes': 16 * MIB,
             'host_qemu_idle_cpu_core_pct': 2, 'host_qemu_idle_rss_bytes': 32 * MIB,
             **{f'{side}_idle_disk_{action}_bytes': MIB
                for side in ('guest', 'host_qemu') for action in ('read', 'written')}},
    'latency': {f'{stage}_{metric}_ms': budget for stage in latency.STAGES
                for metric, budget in (('input_median', 3), ('input_p95', 8), ('document', 70))},
}
MACHINE_KEYS = ('cpu_model', 'host_cpus', 'host_memory_bytes', 'host_os', 'host_kernel', 'architecture',
                'power', 'qemu', 'cpu', 'accel', 'memory', 'smp', 'machine', 'graphics', 'network', 'firmware',
                'host_cache', 'guest_cache', 'guest_idle_seconds', 'storage')
LABELS = {'pass': 'в допуске', 'blocked': 'остановить продвижение', 'review': 'повторить замер',
          'incompatible': 'несопоставимые условия', 'limits': 'пределы по исходной серии'}


def series(values, minimum=MIN_SAMPLES):
    if len(values) < minimum:
        raise ValueError(f'Нужно не менее {minimum} наблюдений, получено {len(values)}')
    if any(type(x) not in (int, float) or not 0 <= x < 2**63 for x in values):
        raise ValueError('Пропущенное или некорректное наблюдение')
    middle = median(values)
    return {'n': len(values), 'raw': values, 'median': middle,
            'mad': median(abs(x - middle) for x in values)}


def threshold(sample, floor):
    # This is an engineering tolerance, not a significance test.
    return max(3 * sample['mad'], 0.10 * sample['median'], floor)


def evaluate(before, after, floor):
    tolerance = threshold(before, floor)
    upper = before['median'] + tolerance
    result = {'baseline': before, 'tolerance': round(tolerance, 3), 'upper': round(upper, 3)}
    if after is None:
        return result
    delta = after['median'] - before['median']
    over = sum(x > upper for x in after['raw'])
    if over >= math.ceil(0.8 * after['n']) and delta > tolerance:
        status = 'blocked'
    elif (delta > tolerance or after['mad'] > tolerance or before['mad'] >
          max(floor, 0.15 * before['median'])):
        status = 'review'
    else:
        status = 'pass'
    result.update(candidate=after, change=round(delta, 3), over=over, status=status)
    return result


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def validate(report, profile, phases=PHASES):
    require(type(report['format']) is int and report['format'] == 1 and report['scope'] == 'installed-vm',
            'Ожидалась установленная VM')
    require(report['result'] == 'passed' and report['source_dirty'] is False,
            'Нужен успешный замер из чистой копии')
    require(re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', report['commit']), 'Не указан коммит')
    require(type(report['delay_fixture_ms']) is int and 0 <= report['delay_fixture_ms'] <= 15000,
            'Неизвестны условия проверки')
    require(re.fullmatch('[a-f0-9]{64}', report['inputs_sha256'][bench.PROBE]), 'Нет версии измерителя')
    for key in ('system_sha256', 'packages_sha256', 'profile_sha256'):
        require(re.fullmatch('[a-f0-9]{64}', report[key]), 'Нужна контрольная сумма ' + key)
    require(isinstance(report['profiles'], list) and profile in report['profiles']
            and all(name in bench.PROFILES for name in report['profiles'])
            and len(set(report['profiles'])) == len(report['profiles']),
            'Нет подходящего профиля')
    machine = report['machine']
    for key in MACHINE_KEYS:
        require(machine[key], 'Отсутствует параметр стенда ' + key)
    for key in ('power_source', 'power_scheme'):
        require(machine['power'][key] not in (None, '', 'Unknown'), 'Неизвестны параметры питания')
    count = report['pairs']
    require(type(count) is int and MIN_SAMPLES <= count <= 40, 'Недостаточно или слишком много пар')
    seen = set()
    groups = {name: {} for name in phases}
    if phases == ('latency',):
        require(report['scenario'] == 'latency' and profile == 'nekoos' and machine['workload']
                and re.fullmatch('[a-f0-9]{64}', report['inputs_sha256'][latency.PROBE]),
                'Неизвестный сценарий нагрузки')
    else:
        require(report.get('scenario', 'desktop') == 'desktop', 'Нужен сценарий рабочего стола')
    guest_id = None
    for row in report['samples']:
        key = (row['profile'], row['phase'], row['pair'])
        require(row['phase'] in phases and row['profile'] in report['profiles'] and
                type(row['pair']) is int and 1 <= row['pair'] <= count and key not in seen,
                'Повтор или неверный номер измерения')
        seen.add(key)
        if row['profile'] != profile:
            continue
        guest = row['guest']
        ident = {name: guest[name] for name in ('kernel', 'versions', 'display', 'interfaces')}
        require(guest['packages_sha256'] == report['packages_sha256'] and ident['interfaces'] == ['lo']
                and all(ident.values()) and guest_id in (None, ident), 'Изменились условия внутри серии')
        guest_id = ident
        if row['phase'] == 'latency':
            groups['latency'][row['pair']] = latency.flatten(row)
            continue
        for scope in (guest['idle'], row['qemu_idle']):
            expected = 1000 * machine['guest_idle_seconds']
            require(expected * 0.95 <= scope['interval_ms'] <= expected * 1.05, 'Изменился интервал простоя')
        require(tuple((app['application'], app['launch']) for app in guest['applications']) == bench.APPLICATIONS
                and all(0 < app['window_ms'] <= app['action_ms'] for app in guest['applications']),
                'Не подтверждены окна и полезные действия')
        metrics = bench.flatten(row)
        require(0 < metrics['vm_to_desktop_ms'] <= metrics['vm_to_input_ms'] and
                0 < metrics['guest_desktop_ms'] <= metrics['guest_input_ms'], 'Некорректные отметки времени')
        groups[row['phase']][row['pair']] = metrics
    require(len(seen) == len(report['profiles']) * count * len(phases), 'Неполный набор загрузок')
    return groups, guest_id


def identity(report, guest):
    return {**{k: report[k] for k in ('commit', 'started_utc', 'snapshot', 'system_sha256', 'profile_sha256',
                                       'packages_sha256', 'pairs', 'delay_fixture_ms')}, 'guest': guest}


def compare(base, candidate=None, profile='nekoos', component='all'):
    result = {'format': 1, 'scope': 'installed-vm', 'profile': profile, 'component': component,
              'status': 'review', 'metrics': {}}
    try:
        require(base['delay_fixture_ms'] == 0, 'Искусственная задержка в эталоне')
        phases = ('latency',) if base.get('scenario') == 'latency' else PHASES
        groups, guest = validate(base, profile, phases)
        result.update(baseline=identity(base, guest), machine=base['machine'])
        if candidate is not None:
            current, actual = validate(candidate, profile, phases)
            result['candidate'] = identity(candidate, actual)
            mismatch = [key for key in MACHINE_KEYS if base['machine'][key] != candidate['machine'][key]]
            mismatch += [key for key in ('interfaces', 'display') if guest[key] != actual[key]]
            if base['inputs_sha256'][bench.PROBE] != candidate['inputs_sha256'][bench.PROBE]:
                mismatch.append('guest_probe')
            if phases == ('latency',) and (
                    base['machine']['workload'] != candidate['machine']['workload'] or
                    base['inputs_sha256'][latency.PROBE] != candidate['inputs_sha256'][latency.PROBE]):
                mismatch.append('workload')
            if mismatch:
                result.update(status='incompatible', reason=', '.join(mismatch))
                return result
            require(base['started_utc'] != candidate['started_utc'], 'Нужна независимая серия')
        for phase in phases:
            for group, metrics in FLOORS.items():
                if component not in ('all', group) or (phase == 'latency') != (group == 'latency'):
                    continue
                for key, floor in metrics.items():
                    unit = key.rsplit('_', 1)[-1]
                    old = series([row[key] for _, row in sorted(groups[phase].items())])
                    new = None if candidate is None else series([row[key] for _, row in sorted(current[phase].items())])
                    result['metrics'][phase + '/' + key] = {'unit': unit, **evaluate(old, new, floor)}
        require(result['metrics'], 'Неизвестный набор метрик')
        states = {m.get('status') for m in result['metrics'].values()}
        result['status'] = ('limits' if candidate is None else 'blocked' if 'blocked' in states else
                            'review' if 'review' in states or candidate['delay_fixture_ms'] else 'pass')
        if candidate and candidate['delay_fixture_ms']:
            result['fixture'] = True
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError) as error:
        result.update(reason=f'Нужен повторный замер ({error})', metrics={})
    return result


def describe(result):
    lines = [LABELS[result['status']] + ' · ' + result['profile'] + ' · ' + result['component']]
    if 'reason' in result:
        lines.append(result['reason'])
    for name, row in result['metrics'].items():
        text = f"{name}   {row['baseline']['median']:g}"
        if 'candidate' in row:
            text += f" → {row['candidate']['median']:g} ({row['change']:+g})   {LABELS[row['status']]}"
        lines.append(text + f"   предел {row['upper']:g} {row['unit']}")
    return '\n'.join(lines)


def main(args):
    def read(path):
        data = Path(path).read_bytes()
        return json.loads(data), hashlib.sha256(data).hexdigest()

    baseline, before = read(args.baseline)
    candidate, after = read(args.candidate) if args.operation == 'compare' else (None, None)
    if args.operation == 'compare' and not isinstance(candidate, dict):
        raise ValueError('Нужен отчёт кандидата')
    result = compare(baseline, candidate, args.profile, args.component)
    result['baseline_sha256'] = before
    if after:
        result['candidate_sha256'] = after
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else describe(result))
    return {'pass': 0, 'limits': 0, 'blocked': 2}.get(result['status'], 3)
