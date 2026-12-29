"""Recompute storage peaks without access to WSL, user disks, or a running VM."""
import json
import re

import arch_footprint as space
import arch_measure as measure
from arch_report import replay, require, same, verify_blob

INPUTS = ('tools/arch_measure.py', 'tools/arch_footprint.py')


def integer(n, allow_negative=False):
    return type(n) is int and (-2**63 if allow_negative else 0) <= n < 2**63


def check_counter(series):
    previous = 0
    for value in series:
        if value is not None:
            require(integer(value) and previous is not None and value >= previous,
                    'Счётчик уменьшился или продолжился после разрыва')
        previous = value
    return previous


def breakdown(timeline, times):
    rows = timeline['samples']
    require(timeline['columns'] == space.TIMELINE_COLUMNS and len(rows) >= 2
            and rows[0][0] == 0 and rows[-1][0] == times[-1], 'Неполный временной ряд по файлам')
    known = set(times)
    previous = 0
    for row in rows:
        require(len(row) == len(space.TIMELINE_COLUMNS)
                and all(integer(n) for n in row[:2] + row[5:]) and 0 <= previous <= row[0] and row[0] in known
                and (all(integer(n) for n in row[2:5]) or row[2:5] == [None] * 3),
                'Неверная выборка по файлам или тому Windows')
        previous = row[0]
    require(type(timeline['windows_requested']) is bool and
            timeline['windows_complete'] is (timeline['windows_requested'] and all(row[2] is not None for row in rows)),
            'Неверно указана полнота измерений Windows')
    groups = {}
    for kind in space.KINDS:
        index = space.TIMELINE_COLUMNS.index(kind + '_allocated_bytes')
        peak = max(rows, key=lambda row: row[index])
        groups[kind] = dict(start_bytes=rows[0][index], end_bytes=rows[-1][index], peak_bytes=peak[index],
                            peak_logical_bytes=max(row[index-1] for row in rows), peak_at_ms=peak[0])
    return dict(groups=groups, samples=len(rows), windows_complete=timeline['windows_complete'],
                minimum_linux_free_bytes=min(row[1] for row in rows), scan_errors=sum(row[5] for row in rows))


def validate(data):
    job = data['job']
    require(same(data['format'], 2) and job in measure.JOBS and data['command'] == ['bash', 'os', 'arch', *measure.JOBS[job]]
            and re.fullmatch('[a-z0-9][a-z0-9-]{0,40}', data['tag']) and data['source_dirty'] is False
            and data['result'] == 'passed' and same(data['returncode'], 0),
            'Нужен успешный замер --timeline из чистой копии')
    require(re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', data['commit'])
            and set(data['inputs_sha256']) == set(INPUTS)
            and all(re.fullmatch('[0-9a-f]{64}', value) for value in data['inputs_sha256'].values()),
            'Не записаны версии измерителей')
    linux = data['samples']
    net = data['network']
    traffic = net['samples']
    require(data['columns'] == ['elapsed_ms', 'additional_bytes', 'written_bytes']
            and net['columns'] == ['elapsed_ms', 'received_bytes', 'sent_bytes']
            and len(linux) == len(traffic) >= 2 and linux[0][:2] == [0, 0]
            and linux[0][2] in (0, None) and traffic[0][1:] in ([0, 0], [None, None]),
            'Не записаны начальные счётчики')
    for disk, network in zip(linux, traffic):
        require(len(disk) == len(network) == 3 and integer(disk[0]) and integer(disk[1], True)
                and same(disk[0], network[0]) and (network[1] is None) == (network[2] is None),
                'Не совпадают выборки диска и сети')
    times = [r[0] for r in linux]
    require(times == sorted(times) and same(times[-1], data['duration_ms']), 'Не совпадает длительность измерения')
    peak = max(linux, key=lambda row: row[1])
    written = check_counter(row[2] for row in linux)
    received, sent = (check_counter(row[i] for row in traffic) for i in (1, 2))
    windows = measure.host_delta(data['windows_before'], data['windows_after'])
    require(same(windows, data['windows_delta']) and same(peak[1], data['peak_extra_bytes'])
            and same(written, data['written_bytes']) and same(linux[-1][1], data['linux_end_delta_bytes'])
            and same([received, sent], [net['received_bytes'], net['sent_bytes']]),
            'Сохранённые итоги расходятся с исходными измерениями')
    return dict(job=job, tag=data['tag'], commit=data['commit'], duration_ms=times[-1], peak_at_ms=peak[0],
                peak_extra_bytes=peak[1], linux_delta_bytes=linux[-1][1], written_bytes=written,
                received_bytes=received, sent_bytes=sent, windows_delta=windows, **breakdown(data['timeline'], times))


def verify_sources(data):
    for name in INPUTS:
        verify_blob(data['commit'], name, data['inputs_sha256'][name])


def main(args):
    reports = [replay(path, validate, verify_sources, args.check_sources) for path in args.reports]
    if args.json:
        print(json.dumps(reports, indent=2))
        return 0
    print('Операция · с · МиБ (пик / запись / приём / Δ Linux / Δ VHDX / Δ свободно Windows)')
    for row in reports:
        windows = row['windows_delta'] or {}
        values = (row['peak_extra_bytes'], row['written_bytes'], row['received_bytes'], row['linux_delta_bytes'],
                  windows.get('vhdx_allocated_bytes'), windows.get('free_bytes'))
        sizes = ' / '.join('н/д' if n is None else f'{n/2**20:.2f}' for n in values)
        print(f"{row['job']} {row['tag']} · {row['duration_ms']/1000:.2f} · {sizes}")
        if row['scan_errors']:
            print(f"  Ошибок обхода файлов — {row['scan_errors']}. Размеры групп могут быть занижены.")
        if not row['windows_complete']:
            print('  Нет полного ряда измерений Windows.')
    return 0
