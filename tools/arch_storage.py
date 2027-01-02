"""Report staging capacity on Linux and, where discoverable, the Windows WSL volume."""
import base64
import os
from pathlib import Path
import re
import shutil
import subprocess


GIB = 1024 ** 3


def windows_volume():
    """Resolve the actual distro registration. /mnt/c is not necessarily the host volume."""
    distro = os.environ.get('WSL_DISTRO_NAME')
    if not distro:
        return None
    shell = shutil.which('powershell.exe')
    if not shell:
        return None
    # Pass the distro name as data, including when it contains spaces or quotes.
    name = base64.b64encode(distro.encode('utf-8')).decode('ascii')
    command = r'''
$ErrorActionPreference = 'Stop'
$name = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('DISTRO_DATA'))
$item = @(Get-ChildItem 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' |
    Get-ItemProperty | Where-Object { $_.DistributionName -eq $name })
if ($item.Count -ne 1) { exit 1 }
$path = $item[0].BasePath -replace '^\\\\\?\\', ''
if ($path -notmatch '^[A-Za-z]:\\') { exit 1 }
$drive = [IO.DriveInfo]::new($path.Substring(0, 3))
Write-Output ($path.Substring(0, 2) + ' ' + $drive.AvailableFreeSpace)
'''.replace('DISTRO_DATA', name)
    try:
        result = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', command],
                                capture_output=True, timeout=12, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.fullmatch(rb'([A-Za-z]:) ([0-9]+)', result.stdout.strip())
    return {'volume': match[1].decode(), 'free_bytes': int(match[2])} if match else None


def required_bytes(root_bytes=12 * GIB, home_bytes=8 * GIB, cache_bytes=0):
    """Include fully populated sparse images, qcow2 metadata and host headroom."""
    return max(24 * GIB, root_bytes + home_bytes + cache_bytes + 4 * GIB)


def estimate(directory, root_bytes=12 * GIB, home_bytes=8 * GIB, cache_bytes=0):
    free = shutil.disk_usage(Path(directory)).free
    windows = windows_volume()
    temporary = root_bytes + home_bytes
    required = required_bytes(root_bytes, home_bytes, cache_bytes)
    constraints = []
    if free < required:
        constraints.append('Linux')
    if windows is not None and windows['free_bytes'] < required:
        constraints.append('Windows ' + windows['volume'])
    return {'candidate_capacity_bytes': root_bytes, 'private_home_capacity_bytes': home_bytes,
            'temporary_capacity_bytes': temporary, 'download_cache_capacity_bytes': cache_bytes,
            'required_free_bytes': required,
            'linux_free_bytes': free, 'windows': windows,
            'windows_unavailable': bool(os.environ.get('WSL_DISTRO_NAME') and windows is None),
            'insufficient_space': constraints}


class InsufficientSpace(RuntimeError):
    def __init__(self, estimate):
        self.required_gib = estimate['required_free_bytes'] / GIB
        self.linux = 'Linux' in estimate['insufficient_space']
        self.windows = any(v.startswith('Windows ') for v in estimate['insufficient_space'])
        volumes = ', '.join(estimate['insufficient_space'])
        super().__init__(f'At least {self.required_gib:g} GiB of free space is required before staging on {volumes}')


def require(estimate):
    if estimate['insufficient_space']:
        raise InsufficientSpace(estimate)


def describe(plan):
    space = plan['storage']

    def size(value):
        return f'{value / GIB:.2f} ГиБ'

    result = [f"Активная система — {plan['active_snapshot']}",
              f"Следующий снимок — {plan['target_snapshot'] or 'недоступен'}",
              f"Дополнительные диски — до {size(space['temporary_capacity_bytes'])} без запаса",
              f"Требуется с запасом — {size(space['required_free_bytes'])}",
              f"Свободно в Linux — {size(space['linux_free_bytes'])}"]
    compact = plan.get('requested_system_copy') == 'zstd'
    if compact:
        result.append('Для новой системной копии выбрано сжатие Zstandard. '
                      'Копирование займёт больше времени. Запас места тот же, HOME не сжимается.')
    if plan.get('application'):
        request = plan['application']
        result.append(f"Приложение — {request['operation']} {request['id']}")
    if plan.get('approval'):
        approval = plan['approval']
        result.append(f"Подпись testing №{approval['sequence']} — {approval['key_id']}, "
                      f"действует до {approval['expires_utc']}")
    if space.get('download_cache_capacity_bytes'):
        result.append(f"Лимит кэша пакетов — {size(space['download_cache_capacity_bytes'])}")
    if space['windows']:
        host = space['windows']
        result.append(f"Свободно на томе Windows {host['volume']} — {size(host['free_bytes'])}")
    elif space['windows_unavailable']:
        result.append('Не удалось узнать свободное место на томе Windows. Проверьте его перед подготовкой.')
    if plan['previous']:
        result.append(f"Резерв сохранён — {plan['previous']} ({size(plan['previous_allocated_bytes'])})")
    messages = {'unconfirmed_boot': 'Сначала подтвердите первую загрузку через verify.',
                'release_unavailable': 'Нет доступного проверенного выпуска.',
                'already_active': 'Снимок уже установлен.',
                'older_snapshot': 'Предлагаемый снимок старше активной системы.',
                'insufficient_space': 'Недостаточно места на ' + ', '.join(space['insufficient_space']) + '.',
                'untracked_images': 'Сохраните и проверьте образы вне учёта — ' + ', '.join(plan['untracked_images'])}
    result.extend(messages[key] for key in plan['prepare_blockers'] if key in messages)
    if plan.get('release_error'):
        result.append(plan['release_error'])
    if plan['can_prepare']:
        command = 'prepare' + (' --compact' if compact else '')
        if not space.get('download_cache_capacity_bytes'):
            command += ' --no-cache'
        result.append(f'Можно запустить {command}. Резерв останется доступен.')
    if plan.get('can_activate'):
        result.append('Команда включения — ' + plan['activation'])
        if plan['previous']:
            result.append('Она удалит самый старый резерв после переключения. Текущая система станет новым резервом.')
    elif plan.get('pending_phase'):
        result.append('Кандидат не готов или устарел. Проверьте status перед discard и повторным prepare.')
    return '\n'.join(result)
