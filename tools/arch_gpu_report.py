"""Read the JSON saved by the Live GPU window. No VM, GPU access or subprocesses."""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/graphics'))
import diagnostics
import frames
import arch_live_report
from arch_report import replay, replay_bytes, require, same

REFERENCE = ROOT / 'docs/validation/live-gpu-2026-12-30.json'
REFERENCES = (REFERENCE, ROOT / 'docs/validation/live-gpu-outputs-2026-12-30.json',
              ROOT / 'docs/validation/live-gpu-xe-2027-01-02.json')
# Only these reviewed binaries can have emitted a scene3 row in an exported report.
XE_HELPERS = {'64': '0b65326733a74330dedde3d490eef29f20d6abc3be2e923fa14cd942f6b3b728',
              '32': 'a24a95ccbb897902c3936480dbf1f17845d076f5e190b83712afadb43f7e4c70'}
MODES = {'observed': 'есть показания процесса', 'software': 'на процессоре',
         'virtual': 'виртуальная среда', 'unknown': 'GPU не подтверждён'}
REASONS = {'prime-guest': 'нет доступа к физической NVIDIA',
           'prime-card': 'не удалось определить NVIDIA', 'prime-driver': 'проверьте драйвер NVIDIA',
           'prime-tool': 'проверьте пакет nvidia-prime', 'prime-abi': 'разные версии библиотек NVIDIA',
           'loader32': 'нет загрузчика для 32 бит', 'cancelled': 'отменено'}


def reference(path):
    def load(data):
        checked = arch_live_report.validate(data, require_gpu=True)
        return dict(stamp=dict(commit=checked['build_commit'], sha256=checked['build_sha256']),
                    system=data['gpu_profile']['automatic']['system'])

    return replay(path, load, None, False)


def identity(system, baseline):
    require(set(system) == set(baseline) and type(system['complete']) is bool
            and re.fullmatch('[a-z0-9_-]{1,32}', system['environment'])
            and system['nvidia_module'] in ('-', baseline['packages']['nvidia-utils'].rsplit('-', 1)[0]),
            'Неизвестная среда или версия NVIDIA')
    for key in ('kernel', 'helpers', 'packages'):
        require(same(system[key], baseline[key]), 'Версии ядра, программ или библиотек отличаются от сборки')
    cards = system['cards']
    require(isinstance(cards, list) and len(cards) <= 64, 'Некорректный список карт')
    for card in cards:
        require(set(card) == {'pci', 'driver', 'module', 'branch'} and frames.PCI.fullmatch(card['pci'])
                and card['branch'] in ('virtual', 'unknown', '470', '580', '615', 'amd', 'intel')
                and all(re.fullmatch('[a-zA-Z0-9_-]{1,48}', card[k]) for k in ('driver', 'module')),
                'Некорректные данные видеокарты')
    if 'outputs' in baseline:
        diagnostics.check_outputs(cards, system['outputs'])


def scene(row, bits, api, system):
    """Reuse the live parser for ranges, calculated statistics and counter attribution."""
    if row['status'] != 'passed':
        if row['reason'] in ('loader32', 'probe32', 'probe64'):
            require(row['reason'].endswith(str(bits)), 'Причина пропуска не совпадает с разрядностью')
        require(same(row, frames.outcome(bits, api, row['reason'])), 'Не совпадает причина пропуска')
        return dict(status=row['status'], reason=row['reason'])
    require(isinstance(row['frame_ns'], list) and len(row['frame_ns']) == 120
            and row['sdl'] == 3004016 and row['video'] == 'x11', 'Неполный замер сцены')
    telemetry = 'nvml_sm_percent' in row
    ticks = 'drm_cycles' in row
    if ticks:
        require(not telemetry and same(system['helpers'], XE_HELPERS) and frames.counter(system, row),
                'Показания тактов Xe не соответствуют модулю проверки или сцене')
    tag = 'scene3' if ticks else 'scene2' if telemetry else 'scene1'
    values = [tag, bits, api, row['sdl'], row['video'], row['renderer'],
              row['version'], row['class'], row['pci'] or '-', row['driver'] or '-', row['engine_ns'],
              row['input'], row['vsync'], row['first_us'], row['cpu_us'], row['wall_ns'],
              ','.join(map(str, row['frame_ns']))]
    if ticks:
        values.extend(row['drm_cycles'][k] for k in ('busy', 'total', 'capacity'))
    elif telemetry:
        values.append(row['nvml_sm_percent'])
    parsed = frames.parse('\t'.join(map(str, values)) + '\n', 0, bits, api, True, system)
    require(same(row, parsed), 'Измерения, режим или статистика кадров не согласуются')
    result = {k: parsed[k] for k in ('status', 'mode', 'pci', 'driver', 'input', 'first_us', 'p95_ns', 'cpu_percent')}
    if parsed['mode'] == 'observed':
        if frames.on_nvidia(parsed):
            require(system['nvidia_module'] != '-', 'Нет модуля NVIDIA для измеренного ускорения')
        result['evidence'] = 'DRM Xe' if ticks else 'NVML' if telemetry else 'DRM'
    return result


def problem(case, prime):
    """Distinguish a measured frame from counters on the requested adapter."""
    if case['status'] != 'passed':
        return case['reason']
    if case['mode'] != 'observed':
        return case['mode']
    if prime and not frames.on_nvidia(case):
        return 'other-gpu'
    return None


def next_step(reason, bits, api):
    if reason in ('loader32', 'probe32', 'probe64', 'not-executable'):
        return f'Проверьте модуль теста и загрузчик для {bits} бит в образе Live GPU.'
    if reason in ('sdl-library', 'sdl-symbols', 'sdl-version'):
        return f'Проверьте библиотеку SDL3 для {bits} бит в образе Live GPU.'
    if reason in ('renderer', 'gl-context', 'vk-device', 'vk-properties'):
        return f'Проверьте драйвер {frames.APIS[api]} и его библиотеки для {bits} бит.'
    if reason in ('input-timeout', 'inject'):
        return 'Повторите тест и нажмите пробел в окне сцены.'
    if reason in ('window', 'display', 'resize-timeout', 'size', 'resize', 'initial-size', 'size-changed'):
        return 'Верните обычный масштаб, освободите место для окна и повторите тест.'
    if reason in ('pixels', 'readback', 'present', 'draw'):
        return 'Ошибка проверки кадра. Повторите на прежней сборке и сравните этот режим.'
    if reason in ('adapter-changed', 'backend-changed', 'changed'):
        return 'Конфигурация изменилась. Повторите обе серии без переключения экрана.'
    return {
        'software': f'Кадры рисует CPU. Проверьте драйвер и библиотеки для {bits} бит.',
        'unknown': 'Нет подтверждения по счётчику процесса. Проверьте драйвер и повторите замер.',
        'virtual': 'Для проверки ускорения загрузите Live GPU на самом компьютере.',
        'cancelled': 'Проверка отменена. Запустите её ещё раз.',
        'prime-card': 'Проверьте, видна ли NVIDIA в списке видеокарт.',
        'prime-driver': 'Проверьте загрузку модуля NVIDIA и совпадение версии с nvidia-utils.',
        'prime-tool': 'Проверьте prime-run из пакета nvidia-prime.',
        'prime-abi': 'Сверьте версии nvidia-utils и lib32-nvidia-utils.',
        'other-gpu': 'Сцена выбрала другую карту. Проверьте PRIME и повторите запуск.',
    }.get(reason, 'Повторите тест. Если сбой повторится, сохраните отчёт с кодом ошибки.')


def feedback(system, runs):
    """Only make suggestions for the selected report. Never infer a physical test."""
    counts = {}
    problems = []
    for key in ('auto', 'nvidia-prime'):
        count = 0
        for bits, api in frames.CASES:
            reason = problem(runs[key][api + str(bits)], key == 'nvidia-prime')
            if reason is None:
                count += 1
            else:
                problems.append(dict(run=key, bits=bits, api=api, reason=reason))
        counts[key] = count
    prefix = f"По счётчикам процесса · автовыбор {counts['auto']}/4 · NVIDIA PRIME {counts['nvidia-prime']}/4."
    if system['environment'] == 'unknown':
        action = 'Среда не определена. Повторите тест при прямой загрузке Live GPU.'
    elif frames.prime_blocker(system) == 'prime-guest':
        action = 'В виртуальной среде PRIME не проверяется. Загрузите Live GPU на самом компьютере.'
    elif problems:
        first = problems[0]
        api, bits, reason = first['api'], first['bits'], first['reason']
        if reason == 'prime-card' and system['complete'] and not any(
                c['pci'].startswith('10de:') for c in system['cards']):
            action = 'NVIDIA не обнаружена. Запрос PRIME для неё недоступен.'
        else:
            mode = 'Автовыбор' if first['run'] == 'auto' else 'PRIME'
            action = f'{mode} · {frames.APIS[api]} {bits}. ' + next_step(reason, bits, api)
    elif not system.get('outputs', {}).get('complete'):
        action = 'Подключение экрана не определено. Повторите замер в Live GPU с проверкой выходов.'
    elif not any(p['state'] == 'active' for p in system['outputs']['ports']):
        action = 'Активный выход не найден. Проверьте экран и повторите тест.'
    else:
        action = 'Повторите автовыбор после PRIME и сравните карты по каждому режиму.'
    return dict(auto_observed=counts['auto'], prime_observed=counts['nvidia-prime'],
                problems=problems, summary=f'{prefix} {action}')


def compare(data, ref):
    if ref is None:
        # Never construct a reference path from the untrusted USB file.
        for path in REFERENCES:
            trusted = reference(path)
            if same(data['build'], trusted['stamp']):
                ref = trusted
                break
        require(ref is not None, 'Неизвестная сборка Live GPU')
    require(set(data) == {'kind', 'schema', 'build', 'runs', 'physical_verified'} and data['kind'] == 'neko-gpu'
            and same(data['schema'], 1) and data['physical_verified'] is False
            and same(data['build'], ref['stamp']), 'Нужен сохранённый отчёт именно этой сборки Live GPU')
    runs = data['runs']
    require(set(runs) == {'auto', 'nvidia-prime'}, 'Проведите обе проверки в одном окне и сохраните заново')
    system = runs['auto']['system']
    identity(system, ref['system'])
    results = {}
    for key in ('auto', 'nvidia-prime'):
        run = runs[key]
        prime = key == 'nvidia-prime'
        expected = dict(schema=1, interactive=True, physical_verified=False, system=system, cases=run['cases'])
        if prime:
            expected['requested'] = key
        require(isinstance(run['cases'], list) and same(run, expected), 'Смешаны разные режимы или конфигурации')
        reason = frames.prime_blocker(system) if prime else None
        results[key] = {}
        for (bits, api), row in zip(frames.CASES, run['cases'], strict=True):
            block = row.get('reason')
            if reason:
                require(block in (reason, 'cancelled'), 'Невозможный результат PRIME в этой среде')
            elif block in frames.PRIME_ERRORS:
                require(prime and block == 'prime-tool', 'Пропуск PRIME не соответствует среде')
            results[key][api + str(bits)] = scene(row, bits, api, system)
    output = diagnostics.output_label(system['outputs']) if 'outputs' in system else None
    return dict(commit=ref['stamp']['commit'], environment=system['environment'], physical_verified=False, output=output,
                runs=results, **feedback(system, results))


def describe(value):
    if value['status'] != 'passed':
        return REASONS.get(value['reason'], value['reason'])
    text = MODES[value['mode']]
    if 'evidence' in value:
        vendor = {'8086': 'Intel', '1002': 'AMD', '10de': 'NVIDIA'}[value['pci'][:4]]
        text = f"{vendor} {value['pci']} {value['driver']} ({value['evidence']})"
    return f"{text} · {value['p95_ns']/1e6:.2f} мс"


def stream_export(stream, ref):
    # The Windows picker owns the file handle. No host paths in the Linux command.
    limit = 256 * 1024
    raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, 'Отчёт должен занимать от 1 байта до 256 КиБ')
    return replay_bytes(raw, lambda data: compare(data, ref))


def main():
    parser = argparse.ArgumentParser(description='Сравнение двух серий из окна Live GPU', allow_abbrev=False)
    parser.add_argument('file', type=Path, help='JSON из Live GPU или - для чтения из стандартного ввода')
    parser.add_argument('--reference', type=Path, help='Полный отчёт проверки ISO с --gpu и --disks')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    ref = reference(args.reference) if args.reference else None
    if args.file == Path('-'):
        result = stream_export(sys.stdin.buffer, ref)
    else:
        result = replay(args.file, lambda d: compare(d, ref), None, False)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print('Live GPU ·', result['commit'][:10], '·', result['environment'])
        if result['output']:
            print(result['output'])
        print('Режим      Автоматически                                  NVIDIA PRIME')
        for bits, api in frames.CASES:
            key = api + str(bits)
            auto = describe(result['runs']['auto'][key])
            prime = describe(result['runs']['nvidia-prime'][key])
            print(f"{frames.APIS[api]:6} {bits}  {auto:45}  {prime}")
        print(result['summary'])
        print('Время указано для 95% кадров. По файлу нельзя подтвердить физический запуск.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f'NEKO_GPU_REPORT_FAILED: {error}')
