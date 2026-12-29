"""Recompute storage peaks without access to WSL, user disks, or a running VM."""
import json
import re

import arch_footprint as space
import arch_measure as measure
import arch_release as catalog
from arch_report import replay, require, same, verify_blob

INPUTS = ('tools/arch_measure.py', 'tools/arch_footprint.py')
LIVE = ('bios-cd', 'uefi-cd', 'bios-usb', 'uefi-usb')
REVIEW = ('baseline', 'damaged', 'candidate', 'restored')
PREVIEW_UPGRADE = ('baseline', 'interrupted', 'damaged', 'candidate', 'restored')


def guest_boots(job):
    """Each tuple is one boot. Device counters reset between boots."""
    if job in ('iso-test', 'iso-test-disks'):
        return [(mode + '-desktop', mode + '-end') for mode in LIVE]
    if job == 'test-windows-update':
        return [(stage + '-before', stage + '-after') for stage in REVIEW]
    if job == 'test-windows-preview-upgrade':
        return [(stage + '-before', stage + '-after') for stage in PREVIEW_UPGRADE]
    if job in ('test-windows-preview', 'test-windows-preview-local'):
        return [('bios-desktop', 'bios-media', 'bios-installed', 'bios-used'),
                ('uefi-desktop', 'uefi-used', 'uefi-removed', 'uefi-reinstalled', 'uefi-final')]
    if job == 'test-cache':
        return [('cold-before',), ('cut-before',), ('retry-before', 'retry-after')]
    if job in ('test-update', 'test-update-compact'):
        return [(stage,) for stage in ('data-before', 'activated', 'rollback', 'rollback-repeat')]
    if job == 'test-apps':
        return [('bios-before', 'bios-after'), ('retry-before', 'retry-after'),
                ('uefi-before', 'uefi-opened', 'uefi-after')]
    raise ValueError('У этой операции нет гостевых измерений')


def integer(n, allow_negative=False):
    return type(n) is int and (-2**63 if allow_negative else 0) <= n < 2**63


def guest_points(data, host):
    job = host['job']
    boots = guest_boots(job)
    require(data['result'] == 'passed', 'Нужен успешный гостевой сценарий')
    if job == 'test-windows-preview-upgrade':
        records = data['records']
        require(set(records) == set(PREVIEW_UPGRADE) and all(len(row['guest_storage']) == 2 for row in records.values()),
                'Неполная проверка обновления компонента')
        samples = [s for name in PREVIEW_UPGRADE for s in records[name]['guest_storage']]
    elif job == 'test-windows-update':
        events = data['events']
        require([e['stage'] for e in events] == list(REVIEW)
                and len({e['boot'] for e in events}) == len(REVIEW)
                and all(len(e['guest_storage']) == 2 for e in events), 'Неполная проверка смены Wine')
        samples = [s for event in events for s in event['guest_storage']]
    else:
        samples = data['guest_storage']
    if job.startswith('iso-test'):
        require(data['boot_modes'] == list(LIVE) and ('internal_gpt' in data) == (job == 'iso-test-disks'),
                'Гостевой отчёт от другого режима Live')
    if job == 'test-apps':
        require(data['installed_client'] is True, 'Нужен предустановленный клиент')
    if job in ('test-windows-preview', 'test-windows-preview-local'):
        require(('local' in data) == job.endswith('-local') and ('games' in data) != job.endswith('-local'),
                'Другой сценарий Windows')
    require([s['stage'] for s in samples] == [stage for boot in boots for stage in boot],
            'Пропущена или переставлена контрольная точка')
    start = host['execution_start_unix_ms']
    previous_ms = 0
    points = []
    for boot in boots:
        original = prior = None
        for stage in boot:
            row = samples[len(points)]
            require(all(integer(row[k]) for k in ('observed_unix_ms', 'collection_ms', 'uptime_ms',
                        'block_devices', 'root_bytes', 'root_free_bytes', 'home_bytes', 'home_free_bytes')),
                    'Неверный счётчик гостя')
            elapsed = row['observed_unix_ms'] - start
            require(previous_ms <= elapsed <= host['duration_ms'], 'Время гостя не совпадает с заданием')
            previous_ms = elapsed
            shared = row['shared_volume']
            if job.startswith('test-windows-preview'):
                require(shared is (job != 'test-windows-preview-upgrade' or stage.startswith('baseline-')),
                        'Неверное расположение профилей Windows')
            require(type(shared) is bool and (not shared or row['root_bytes'] == row['home_bytes'])
                    and not (shared and job in ('test-update', 'test-update-compact')) and all(row[name + '_bytes'] > 0 and
                    row[name + '_bytes'] >= row[name + '_free_bytes'] for name in ('root', 'home')),
                    'Неверная ёмкость или расположение HOME')
            for key in ('read_bytes', 'written_bytes'):
                n = row[key]
                require((integer(n) and not n % 512) if row['block_devices'] else n is None,
                        'Неверные показания блочных устройств')
            if prior is not None:
                require(all(row[k] == prior[k] for k in ('block_devices', 'root_bytes', 'home_bytes', 'shared_volume'))
                        and row['uptime_ms'] >= prior['uptime_ms'] and all(row[k] is None or row[k] >= prior[k]
                        for k in ('read_bytes', 'written_bytes')), 'В рамках одной загрузки изменился диск или счётчик')
            else:
                original = row
            written = row['written_bytes']
            points.append(dict(stage=stage, elapsed_ms=elapsed, root_free_bytes=row['root_free_bytes'],
                               home_free_bytes=None if shared else row['home_free_bytes'], shared_volume=shared,
                               written_since_first_bytes=(written - original['written_bytes']
                                                          if written is not None and prior is not None else None)))
            prior = row
    return dict(points=points)


def source_set(inputs, required):
    require(required in inputs and len(inputs) <= 256
            and all(re.fullmatch('[a-zA-Z0-9._/-]{1,200}', path) and not path.startswith('/')
                    and not {'.', '..', ''}.intersection(path.split('/')) and re.fullmatch('[0-9a-f]{64}', digest)
                    for path, digest in inputs.items()), 'Неполный список исходных файлов')
    return inputs


def check_copy(data, compact):
    if not compact and 'system_copy' not in data:
        return  # The first plain-disk trials predate the image map.
    disk = data.get('system_copy')
    require(isinstance(disk, dict) and disk['method'] == ('zstd' if compact else 'plain')
            and all(integer(disk[k]) for k in ('virtual_bytes', 'allocated_bytes', 'compressed_logical_bytes'))
            and disk['allocated_bytes'] > 0 and disk['allocated_bytes'] % 512 == 0
            and disk['virtual_bytes'] >= disk['compressed_logical_bytes'] and disk['virtual_bytes'] > 0
            and bool(disk['compressed_logical_bytes']) == compact, 'Неверные данные о сжатии копии')


def managed_guest(job, data):
    """Reconcile the reported savings or rollback before printing its disk readings."""
    digest = measure.vm.valid_digest
    if job == 'test-cache':
        cold, cut, retry = (data['trials'][name] for name in ('cold', 'cut', 'retry'))
        stored = cut['stored']
        saved = data['bytes_saved_on_retry']
        require(bool(stored) and all(integer(n) and n > 0 for n in stored.values())
                and 'firefox' not in stored and 'firefox' in retry['verified']
                and integer(cut['received_at_cut']) and cut['received_at_cut'] > 0
                and not cold['reused'] and retry['reused'] == sorted(stored)
                and cold['verified'] == retry['verified'] and all(digest(v) for v in retry['verified'].values())
                and cut['verified'] == {key: retry['verified'][key] for key in stored}
                and all(integer(t['completed_file_bytes']) and t['completed_file_bytes'] > 0 for t in (cold, cut, retry))
                and integer(saved) and saved == sum(stored.values()) == cut['completed_file_bytes']
                and cold['completed_file_bytes'] - retry['completed_file_bytes'] == saved,
                'Не подтверждён объём повторно использованных пакетов')
        plan, done = data['cache_preview'], data['cleaned']
        require(plan['can_clean'] is True and plan['blocked_by_candidate'] is False
                and plan['blocked_by_trial'] is False and digest(plan['confirmation'])
                and integer(plan['owner_uid']) and plan['owner_uid'] > 0
                and same(plan['owner_uid'], done['owner_uid']) and plan['file'] == done['removed']
                and integer(plan['allocated_bytes']) and plan['allocated_bytes'] > 0
                and plan['estimated_reclaim_bytes'] == plan['allocated_bytes'] == done['allocated_bytes']
                and retry['cache_after_bytes'] == plan['allocated_bytes']
                and integer(done['linux_free_change_bytes'], True)
                and data['refused_missing_and_wrong_confirmation'] is True and data['retry_bios_uefi'] is True
                and all(digest(data['unchanged_sha256'][name]) for name in ('home', 'active')),
                'Очистка или повтор обновления не соответствуют плану')
        return source_set(data['inputs_sha256'], 'tools/arch_cache_test.py')
    require(job in ('test-update', 'test-update-compact'), 'Неизвестный сценарий обновления')
    check_copy(data, job == 'test-update-compact')
    flags = ('offline_preserved_active', 'both_archives_down_preserved_active', 'primary_archive_outage_updated',
             'interrupted_alpm_preserved_active', 'wrong_database_pin_preserved_active', 'candidate_bios_uefi',
             'home_survived_update_and_rollback', 'post_update_gui_file_survived_rollback')
    hashes = ('unchanged_active_sha256_after_failures', 'unchanged_home_sha256_after_failures',
              'persistent_test_file_sha256')
    old, new = data['source_packages'], data['updated_packages']
    states = data['guarded_manual_rollback']
    require(all(data[flag] is True for flag in flags) and all(digest(data[key]) for key in hashes)
            and all(digest(row['PACKAGES']) for row in (old, new)) and old['PACKAGES'] != new['PACKAGES']
            and set(states) == {'bios', 'uefi'} and states['bios']['selected'] == states['uefi']['selected']
            and all(row['facts'] == old and row['confirmed'] is True and row['both_files_verified'] is True
                    for row in states.values()), 'Не подтверждён возврат системы с обоими файлами')
    return source_set(data['validation_inputs_sha256'], 'tools/arch_update.py')


def scenario(job, data):
    """Keep pass/fail checks distinct from measurements of guest block I/O."""
    compact = job == 'test-space-compact'
    if compact:
        job = 'test-space'
    required = {
        'test-managed-apps': ('kept_documents_across_rollback_and_removal', 'menu_launch_verified',
                              'profile_sentinels_after_removal', 'busy_candidate_refused', 'bios_uefi_staging'),
        'test-managed-center': ('firefox_pin_blocked', 'host_cli_matched', 'document_reopened',
                                'guest_request_verified', 'cancelled_request'),
        'test-managed-window': ('guest_request_verified', 'cancelled_before_copy', 'replacement_declined_first',
                                'documents_reopened', 'default_browser_preserved'),
        'test-flatpak': ('offline_first_attempt', 'cancelled_before_install', 'profiles_preserved', 'files_preserved'),
        'test-space': ('preflight_refused', 'activation_refused', 'fallback_removal_refused',
                       'busy_discard_refused', 'copy_retry_matches'),
        'test-disks': ('busy_discard_refused', 'discard_after_shutdown', 'stale_after_etc_edit_refused',
                       'home_only_edit_visible_uefi', 'confirmed_run_read_file_with_damaged_candidate',
                       'confirmed_run_read_file_with_damaged_previous'),
        'test-packages': (),
    }
    script = {
        'test-managed-apps': 'managed_apps', 'test-managed-center': 'center', 'test-managed-window': 'update_window',
        'test-flatpak': 'flatpak', 'test-space': 'space', 'test-disks': 'disk', 'test-packages': 'package',
    }[job]
    inputs = source_set(data['inputs_sha256'], f'tools/arch_{script}_test.py')
    require(data['result'] == 'passed' and all(data[flag] is True for flag in required[job]),
            'Неполный результат функциональной проверки')
    if job.startswith('test-managed-') or job == 'test-flatpak':
        require(re.fullmatch('[0-9a-f]{64}', data['base_sha256']), 'Неизвестный исходный диск')
    if job == 'test-managed-apps':
        require(data['installed'] == data['after_rollback'] and data['updated'] == data['after_return']
                and data['installed_version'] == data['rolled_back_version'] != data['updated_version']
                and data['generations'] == ['A', 'B', 'A', 'B'], 'Не подтверждён возврат к исходной версии')
    elif job == 'test-managed-center':
        require(data['offline_desktop'] == ['bios', 'uefi']
                and data['observed_plans']['install']['after_sha256'] == data['updated']['PACKAGES']
                and data['observed_plans']['update']['change'] is False, 'Сменился план установки')
    elif job == 'test-managed-window':
        require(data['automatic_recovery'] == 'desktop_not_ready' and data['installed'] == data['after_rollback']
                and data['updated'] == data['return'], 'Не подтверждено восстановление через окно')
    elif job == 'test-flatpak':
        editor = data['editor']
        viewer = data['viewer']
        require(editor['writes'] == ['arch', 'flatpak-0.7.0', 'flatpak-0.7.1', 'arch']
                and editor['portal'] == dict(file='read-write', neighbour='denied', revoked='denied',
                                             network_interfaces=['lo'])
                and viewer['menu_after_rollback_and_return'] is True, 'Не подтверждена смена источника')
        revisions = [editor['before'], editor['after'], viewer['before'], viewer['after'],
                     viewer['russian_before'], viewer['russian_after']]
        require(viewer['version'] == '0.14.1' and viewer['id'] == 'org.xfce.ristretto'
                and editor['id'] == 'org.xfce.mousepad' and len(set(revisions)) == len(revisions)
                and all(re.fullmatch('[a-f0-9]{64}', value) for value in revisions),
                'Не подтверждена смена сборки Flatpak и русского перевода')
    elif job == 'test-space':
        check_copy(data, compact)
        original = data['confirmed_unchanged_sha256']
        require(data['errno'] == 'ENOSPC' and data['phase'] == 'failed' and data['filesystem'] == 'tmpfs'
                and set(original) == {'active', 'previous', 'document'}
                and all(measure.vm.valid_digest(v) for v in original.values()) and len(set(original.values())) == 3
                and all(integer(data[key]) and data[key] > 0 for key in
                        ('partial_bytes', 'discard_free_change_bytes', 'after_failure_free_bytes', 'copy_budget_bytes'))
                and data['partial_bytes'] == data['discard_free_change_bytes']
                and data['after_failure_free_bytes'] + data['partial_bytes'] <= data['copy_budget_bytes'],
                'Не подтверждено восстановление после заполнения диска')
    elif job == 'test-packages':
        from arch_package_test import CASES, FIXTURE
        require({FIXTURE, catalog.CATALOG, catalog.APPROVAL, catalog.POLICY, 'tools/arch_update.py',
                 'arch/airootfs/usr/local/lib/nekoos/packages.sh'} <= inputs.keys(),
                'Нет источника для проверки подписей или обновления')
        try:
            catalog.release_record(data['release'])
        except RuntimeError as error:
            raise ValueError('Неизвестный выпуск в отчёте о пакетах') from error
        protected = data['unchanged_sha256_each_trial']
        require(set(protected) == {'active', 'home'} and all(measure.vm.valid_digest(v) for v in protected.values())
                and protected['active'] != protected['home'], 'Не подтверждены контрольные суммы системы и HOME')
        cases = data['cases']
        require(set(cases) == set(CASES), 'Неполный набор отказов пакетов')
        before = cases['valid']['before']
        require(isinstance(before, str) and re.fullmatch(r'tzdata \S+', before), 'Неизвестная версия до проверки')
        for key, (reason, routes) in CASES.items():
            trial = cases[key]
            require(routes == trial['routes'] and trial['before'] == before
                    and (before == trial['after']) == bool(reason),
                    'Не совпадает маршрут или состояние пакетов')
            if reason:
                require(trial['rejected'] == reason and trial['activation_refused'] is True,
                        'Не подтверждён отказ установки')
            else:
                require(isinstance(trial['after'], str) and re.fullmatch(r'tzdata \S+', trial['after'])
                        and measure.vm.valid_digest(trial['verified_sha256'])
                        and all(trial[k] is True for k in ('pacman_key_verified', 'libalpm_trusted_install',
                                                           'candidate_bios_uefi')), 'Пакет не проверен')
        return dict(inputs=inputs, release=data['release'])
    return dict(inputs=inputs)


def attach_scenario(host, path):
    expected = host.get('scenario_sha256')
    require(expected, 'В этом ряду отсутствует ссылка на функциональную проверку')
    receipt = replay(path, lambda v: scenario(host['job'], v), None, False)
    require(receipt['report_sha256'] == expected, 'Функциональная проверка относится к другому запуску')
    if host['checked_git']:
        for name, digest in receipt['inputs'].items():
            raw = verify_blob(host['commit'], name, digest)
            if host['job'] == 'test-packages' and name == catalog.CATALOG:
                require(same(json.loads(raw), receipt['release']), 'В отчёте о пакетах другой выпуск')
    host['scenario_inputs'] = len(receipt['inputs'])


def attach_guest(host, path):
    digest = host.get('guest_summary_sha256')
    require(digest, 'Укажите один замер с сохранённой суммой гостевого отчёта')
    def validate_summary(data):
        points = guest_points(data, host)
        if host['job'] in ('test-cache', 'test-update', 'test-update-compact'):
            inputs = managed_guest(host['job'], data)
            if host['checked_git']:
                for name, value in inputs.items():
                    verify_blob(host['commit'], name, value)
        if host['job'].startswith('test-windows-preview'):
            if host['job'] == 'test-windows-preview-upgrade':
                import windows_preview_upgrade_report as policy
                components = list(data['components'].values())
            else:
                import windows_preview_report as policy
                components = [data['component']]
            policy.summary(data)
            if host['checked_git']:
                manifests = [data['inputs'], *(row['inputs'] for row in components)]
                if host['job'] == 'test-windows-preview-local':
                    manifests.append(data['local']['inputs'])
                for hashes in manifests:
                    for name, value in hashes.items():
                        verify_blob(host['commit'], name, value)
        if host['job'] == 'iso-test-disks':
            import arch_live_report
            points['live'] = arch_live_report.validate(data)
            if host['checked_git']:
                arch_live_report.sources(data, host['commit'])
        return points

    guest = replay(path, validate_summary, None, False)
    require(digest == guest['report_sha256'], 'Гостевой отчёт изменился или относится к другой серии')
    host['guest_points'] = guest['points']
    if 'live' in guest:
        host['live'] = guest['live']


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
    require(same(data['format'], 2) and data['command'] == measure.peak_command(job, data.get('guest_timeout_seconds'))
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
    linkage = {}
    if 'scenario_sha256' in data:
        require(job in measure.SCENARIO_SUMMARIES and re.fullmatch('[a-f0-9]{64}', data['scenario_sha256']),
                'Неверная ссылка на функциональную проверку')
        linkage = dict(scenario_sha256=data['scenario_sha256'])
    if 'guest_summary_sha256' in data:
        require(job in measure.GUEST_SUMMARIES and re.fullmatch('[a-f0-9]{64}', data['guest_summary_sha256'])
                and integer(data['execution_start_unix_ms']) and data['execution_start_unix_ms'] > 0,
                'Неверная ссылка на измерения гостя')
        linkage = dict(guest_summary_sha256=data['guest_summary_sha256'],
                       execution_start_unix_ms=data['execution_start_unix_ms'])
    return dict(job=job, tag=data['tag'], commit=data['commit'], duration_ms=times[-1], peak_at_ms=peak[0], **linkage,
                peak_extra_bytes=peak[1], linux_delta_bytes=linux[-1][1], written_bytes=written,
                received_bytes=received, sent_bytes=sent, windows_delta=windows, **breakdown(data['timeline'], times))


def verify_sources(data):
    for name in INPUTS:
        verify_blob(data['commit'], name, data['inputs_sha256'][name])


def main(args):
    reports = [replay(path, validate, verify_sources, args.check_sources) for path in args.reports]
    if args.guest:
        require(len(reports) == 1, 'Для --guest нужен ровно один ряд хоста')
        attach_guest(reports[0], args.guest)
    if args.scenario:
        require(len(reports) == 1, 'Для --scenario нужен ровно один ряд хоста')
        attach_scenario(reports[0], args.scenario)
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
        if 'scenario_inputs' in row:
            print(f"  Подтверждена функциональная проверка. Входных файлов — {row['scenario_inputs']}.")
        if 'guest_points' in row:
            print('  Гость · с от старта · МиБ (свободно в / и HOME, записано с первой точки этой загрузки)')
            for point in row['guest_points']:
                home, written = point['home_free_bytes'], point['written_since_first_bytes']
                print(f"  {point['stage']} · {point['elapsed_ms']/1000:.2f} · {point['root_free_bytes']/2**20:.2f} · "
                      + ('общий раздел' if home is None else f'{home/2**20:.2f}') + ' · '
                      + ('н/д' if written is None else f'{written/2**20:.2f}'))
    return 0
