"""Read-only replay of one four-boot Live ISO disk report. Never open a device named in the file."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

import arch_iso
import arch_live_disks as guards
from arch_report import replay, require, same, verify_blob

INPUTS = ('tools/arch_vm.py', 'tools/arch_iso.py', 'tools/arch_live_disks.py',
          'tools/arch_live_guest.py', 'scripts/arch-iso.sh')
PATTERNS = {'virtio': r'/dev/vd[a-z]+', 'sata': r'/dev/sd[a-z]+', 'nvme': r'/dev/nvme[0-9]+n[1-9][0-9]*'}
OPTIONAL = {'failed_unmap_operations', 'invalid_unmap_operations'}


def digest(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value)


def fixtures(records):
    require(set(records) == set(guards.BUSES), 'Нужны три диска с разными интерфейсами')
    labels, ids, hashes = {}, set(), {}
    for bus, record in records.items():
        parts = record['partitions']
        require(record['serial'] == 'nekoqa-' + bus and digest(record['before_sha256'])
                and len(parts) == len(guards.PARTS), 'Неверный образ ' + bus)
        hashes[bus] = record['before_sha256']
        labels[bus] = []
        for part, (_, _, name, fs, guid) in zip(parts, guards.PARTS, strict=True):
            label = 'NK' + bus[0].upper() + '_' + name
            require(part['fs'] == fs and part['guid'] == guid and part['label'] == label,
                    'Неверный тип или метка раздела ' + label)
            labels[bus].append(label)
            for field in ('partuuid', 'uuid'):
                value = part[field].lower()
                if fs == 'vfat' and field == 'uuid':
                    require(re.fullmatch('[0-9a-f]{4}-[0-9a-f]{4}', value), 'Неверный идентификатор FAT32')
                else:
                    require(str(uuid.UUID(value)) == value and uuid.UUID(value).int != 0, 'Неверный UUID')
                require(value not in ids, 'Повторяющийся идентификатор раздела')
                ids.add(value)
    require(len(set(hashes.values())) == len(hashes), 'Повторяющиеся образы дисков')
    return labels, hashes


def check_mode(sample, labels, hashes):
    require(same(sample['desktop'], sample['end']) and same(sample['after_sha256'], hashes)
            and all(set(sample[key]) == set(labels) for key in ('desktop', 'access', 'qmp')),
            'Изменился диск или пропущена одна из проверок')
    attempts = {}
    for bus, names in labels.items():
        dev = sample['desktop'][bus]
        drive = dev['drive']
        require(re.fullmatch(PATTERNS[bus], drive), 'Неверный тип устройства ' + bus)
        prefix = drive + ('p' if bus == 'nvme' else '')
        require(dev['partitions'] == {label: prefix + str(i) for i, label in enumerate(names, 1)},
                'Не совпадает состав разделов ' + bus)
        access = sample['access'][bus]
        require(access['thunar'] in ('volume-error', 'hidden-node-error') and
                all(access[name] == 'NotAuthorized' for name in names[:2]),
                'Нет подтверждения отказа в доступе ' + bus)
        attempts[bus] = access['thunar']
        stats = sample['qmp'][bus]
        keys = set(guards.COUNTERS)
        require(keys <= set(stats) <= keys | OPTIONAL and all(type(n) is int and n == 0 for n in stats.values()),
                'Есть попытка записи, сброса блоков или пропущен счётчик ' + bus)
    return attempts


def validate(data, *, require_graphics=False, require_build_info=False, require_gpu=False):
    gpu_profile = 'gpu_profile' in data or require_gpu
    require(data['result'] == 'passed' and data['boot_modes'] == list(arch_iso.MODES)
            and digest(data['iso_sha256']) and digest(data['internal_probe_sha256'])
            and data['internal_disk_unchanged'] is True and data['live_state_reset_between_boots'] is True,
            'Нужны четыре завершённые загрузки с чистым HOME и сохранным внутренним диском')
    gpt = data['internal_gpt']
    require(set(gpt['inputs_sha256']) == set(INPUTS) and all(digest(v) for v in gpt['inputs_sha256'].values())
            and set(gpt['modes']) == set(arch_iso.MODES) and
            gpt['negative_control'] == 'one byte changed, detected and restored on each fixture before first boot',
            'Нет полного набора исходников, режимов или отрицательного контроля')
    labels, hashes = fixtures(gpt['fixtures'])
    attempts = {mode: check_mode(gpt['modes'][mode], labels, hashes) for mode in arch_iso.MODES}
    build = {}
    if 'build_info' in data or require_build_info or gpu_profile:
        info = data.get('build_info')
        require(isinstance(info, dict) and set(info) == {'sources', 'modes', 'window_uefi_cd'}
                and digest(info['window_uefi_cd']) and set(info['sources']) == set(arch_iso.BUILD_INPUTS)
                and all(digest(v) for v in info['sources'].values())
                and set(info['modes']) == set(arch_iso.MODES), 'Нет четырёх проверок версии внутри Live')
        first = info['modes']['bios-cd']
        require(isinstance(first, dict) and set(first) == {'commit', 'sha256'} and digest(first['sha256'])
                and isinstance(first['commit'], str) and re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', first['commit'])
                and all(same(first, entry) for entry in info['modes'].values()), 'Версии сеансов Live различаются')
        build = dict(build_commit=first['commit'], build_sha256=first['sha256'])
    graphics_checks = 0
    if 'graphics' in data or require_graphics or gpu_profile:
        import arch_graphics_test as gpu
        record = data.get('graphics')
        require(isinstance(record, dict) and set(record) == {'sources', 'probe', 'overview_bios_usb', 'modes'}
                and digest(record['probe']) and digest(record['overview_bios_usb'])
                and set(record['modes']) == set(arch_iso.MODES), 'Нет полного отчёта о графике Live')
        gpu.digests(record['sources'], gpu.sources(record['sources']))
        for mode, row in record['modes'].items():
            gpu.validate_inventory(row, mode.split('-')[0], live=True)
            graphics_checks += 1
    if gpu_profile:
        import arch_live_gpu as laptop
        require(isinstance(data.get('gpu_profile'), dict), 'Нет проверок профиля Live GPU')
        build['gpu_profile'] = laptop.validate(data['gpu_profile'], record, first, arch_iso.MODES)
    return dict(iso_sha256=data['iso_sha256'], boot_modes=list(arch_iso.MODES), buses=list(guards.BUSES),
                disk_checks=len(attempts) * len(hashes), partition_checks=len(attempts)*sum(map(len, labels.values())),
                thunar=attempts, udisks_denials=2*len(attempts)*len(hashes), graphics_checks=graphics_checks, **build)


def sources(data, commit):
    if 'gpu_profile' in data:
        import arch_live_gpu as laptop
        for name in laptop.SOURCES:
            verify_blob(commit, name, data['gpu_profile']['sources'][name])
    if 'build_info' in data:
        stamp = data['build_info']
        require(stamp['modes']['bios-cd']['commit'] == commit, 'Коммит гостевой сборки не совпадает с запросом')
        for name in arch_iso.BUILD_INPUTS:
            verify_blob(commit, name, stamp['sources'][name])
    for name in INPUTS:
        verify_blob(commit, name, data['internal_gpt']['inputs_sha256'][name])
    if 'graphics' in data:
        import arch_graphics_test as gpu
        for name in gpu.sources(data['graphics']['sources']):
            verify_blob(commit, name, data['graphics']['sources'][name])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('report', type=Path)
    parser.add_argument('--commit', help='check the recorded scripts against this full Git commit')
    parser.add_argument('--check-artifact', action='store_true',
                        help='also verify the local ISO for publication, requires --commit')
    parser.add_argument('--require-graphics', action='store_true', help='require all four Live graphics checks')
    parser.add_argument('--require-build-info', action='store_true', help='require all four guest build stamps')
    parser.add_argument('--require-gpu', action='store_true', help='require Live GPU, both ABIs and recovery')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    if args.check_artifact and not args.commit:
        parser.error('--check-artifact requires --commit')
    result = replay(args.report, lambda d: validate(d, require_graphics=args.require_graphics,
                                                   require_build_info=args.require_build_info,
                                                   require_gpu=args.require_gpu),
                    lambda d: sources(d, args.commit), args.commit is not None)
    if args.check_artifact:
        arch_iso.verify_artifact(result['iso_sha256'], args.commit, build_sha256=result.get('build_sha256'),
                                 gpu='gpu_profile' in result)
        result['checked_artifact'] = True
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print('Live ISO · ' + result['iso_sha256'])
        if args.check_artifact:
            print('Образ проверен для публикации · ' + args.commit)
        if 'build_commit' in result:
            print('Коммит из четырёх сеансов · ' + result['build_commit'])
        print('Режимы · ' + ', '.join(result['boot_modes']))
        print('Сверок GPT-дисков после выключения ·', result['disk_checks'])
        print('Проверок разделов ·', result['partition_checks'])
        print('Отказов UDisks ·', result['udisks_denials'])
        if 'gpu_profile' in result:
            trial = result['gpu_profile']
            print('Live GPU · Сцен на CPU', trial['software_scenes'], '· Резервных загрузок', trial['recovery_boots'])
            print('Проверка физической видеокарты ожидает запуска на оборудовании.')
        if result['graphics_checks']:
            print('Проверок виртуальной графики ·', result['graphics_checks'])
        for mode, devices in result['thunar'].items():
            print('Thunar · ' + mode + ' · ' + ', '.join(k + ' ' + v for k, v in devices.items()))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f'NEKO_LIVE_REPORT_FAILED: {exc}')
