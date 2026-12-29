"""Recompute the GTK catalog comparison using only its recorded frames and counters."""
import json
import re

import arch_catalog_guest as probe
import arch_catalog_speed as bench
from arch_report import replay, require, same, verify_blob

STEPS = ('0', '1', '2', '3', '5', '6', '7')
COUNTERS = ('client', 'pacman', 'vercmp', 'other', 'children')


def count(value):
    return type(value) is int and 0 <= value < 2 ** 63


def check_run(item, versions, owners):
    steps = item['by_step']
    frames = item['paints']
    require(count(item['pair']) and count(item['stale_frames']) and
            (not item['stale_frames'] or (not owners and item['variant'] == 'baseline')),
            'После изменения запроса видны прежние действия')
    require(set(steps) == set(STEPS) and set(frames) == set(map(str, probe.SEQUENCE)),
            'Пропущен шаг измерения')
    for key, observed in steps.items():
        require(set(observed) == set(COUNTERS) and all(count(v) for v in observed.values()) and
                observed['children'] == sum(observed[n] for n in COUNTERS[:-1]) and observed['client'] > 0,
                f'Неполный счётчик процессов на шаге {key}')
    require(same(item['processes'], {key: sum(v[key] for v in steps.values()) for key in COUNTERS}),
            'Общее число процессов расходится с измерениями')
    require(steps['0']['client'] == 2 and steps['6']['client'] == steps['7']['client'] == 1,
            'Пропущен запрос каталога или отложенный ответ')
    for stage, identity in probe.SEQUENCE.items():
        key = str(stage)
        frame = frames[key]
        requests = 0 if stage == 8 else steps[key]['client'] + int(stage == 7)
        require(frame['id'] == identity and frame['version'] == versions[identity] and
                count(frame['requests']) and frame['requests'] == requests and
                count(frame['from_first_us']) and count(frame['from_last_us']) and
                frame['from_first_us'] >= frame['from_last_us'], f'Неверный кадр на шаге {stage}')
    if owners:
        expected = 1 if item['variant'] == 'trial' else 2
        require(all(steps[k]['pacman'] == expected for k in ('2', '3', '7')),
                'Не подтверждено число проверок владельца ярлыка')
    require(all(count(item[k]) and item[k] > 0 for k in ('scope_peak_bytes', 'scope_cpu_us', 'maxrss_kib')),
            'Не записана нагрузка')


def validate(data):
    require(same(data['format'], 1) and data['scenario'] == 'catalog' and data['result'] == 'passed'
            and data['source_dirty'] is False, 'Нужна завершённая серия из чистой копии проекта')
    pairs, compare = data['pairs'], data['compare']
    owners = data['experiment'] == 'owners'
    require(count(pairs) and 1 <= pairs <= 30 and type(compare) is bool
            and ((owners and compare) or data['experiment'] == 'selection')
            and data['machine']['network'] == 'none' and data['machine']['guest_idle_seconds'] == 6,
            'Неизвестный режим измерений')
    fixture = data['fixture']
    sources = data['inputs_sha256']
    require(re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', data['commit'])
            and set(sources) == set(map(str, bench.INPUTS))
            and all(re.fullmatch(r'[0-9a-f]{64}', value) for value in
                    (data['system_sha256'], data['packages_sha256'], fixture['fixture_sha256'], *sources.values()))
            and data['reference_sha256'] == (bench.BASE_SHA if compare and not owners else None),
            'Не записан состав каталога, системы или инструментов')
    versions = fixture['versions']
    require(set(versions) == set(probe.SEQUENCE.values()) and all(isinstance(v, str) and v for v in versions.values())
            and fixture['native_rows'] == len(versions) and fixture['expanded_rows'] == len(versions) + probe.ROWS,
            'Не подтверждены размеры каталога или версии CLI')
    if owners:
        cases = fixture['owners']['cases']
        require(len(cases) >= 3 and all(n == 4 for n in cases.values()),
                'Неполное сравнение проверок владельца ярлыка')
    require(set(data['compiler']) == ({'baseline', 'trial'} if compare and not owners else {'trial'})
            and all(c['needed'] and c['time_us'] > 0 and c['installed_bytes'] > 0 for c in data['compiler'].values()),
            'Нет данных о сборке')
    for item in data['runs']:
        check_run(item, versions, owners)
    summary = bench.summarize(data['runs'], pairs, compare)
    require(same(summary, data['summary']), 'Итоги не совпали с пересчётом по исходным замерам')
    return dict(experiment=data['experiment'], pairs=pairs, compare=compare, runs=len(data['runs']),
                summary=summary, fixture=fixture, commit=data['commit'])


def verify_sources(data):
    for path in bench.INPUTS:
        verify_blob(data['commit'], path, data['inputs_sha256'][str(path)])
    if data['reference_sha256']:
        verify_blob(bench.BASE_COMMIT, bench.CATALOG, bench.BASE_SHA)


def main(args):
    result = replay(args.report, validate, verify_sources, args.check_sources)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    print(f"Проверено запусков — {result['runs']} · {result['experiment']}")
    print('Медианы · последний выбор, мс / планы / pacman за серию выборов / пик памяти, МиБ')
    for size, summary in result['summary'].items():
        for variant in ('baseline', 'trial') if result['compare'] else ('trial',):
            values = [summary[k][variant]['median'] for k in ('burst_us', 'burst_plans', 'burst_pacman', 'peak_bytes')]
            print(f"{result['fixture'][size + '_rows']} · {variant} · {values[0]/1000:.1f} / "
                  f"{values[1]:g} / {values[2]:g} / {values[3]/2**20:.1f}")
    return 0
