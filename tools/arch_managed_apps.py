#!/usr/bin/env python3
"""The Arch provider on the host. A confirmation only builds a candidate."""
import argparse
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/apps'))
import arch_app as base
import neko_apps as apps

from neko_managed import (BROWSER, VIEWER, SUPPORT, TESTING, WOLF, INVENTORIES, SYSTEM_UPDATES, SYSTEM_DOWNLOAD,
                          OPERATIONS, current, match_inventory, support_plan, build, transaction, validate_request)


def validate_candidate(state):
    pending = state['pending']
    validate_request(pending['application'])
    if 'source' not in pending or 'approval_sha256' not in pending:
        raise RuntimeError('Missing source or approval for application transaction')
    target = state['generations'][pending['id']]
    source = state['generations'][state['active']]
    plan = transaction(source, pending['release'], pending['application'])
    if (not plan['change'] or target['snapshot'] != plan['generation_snapshot']
            or (pending['phase'] == 'ready' and target['facts']['PACKAGES'] != plan['after_sha256'])):
        raise RuntimeError('Application candidate does not match the reviewed package transaction')


def command(token, plan, release):
    if plan['operation'] not in ('install', 'remove') or not plan['change']:
        raise RuntimeError('A package operation cannot replace the complete release upgrade')
    db = base.DATABASES if plan['current_snapshot'] == base.SNAPSHOT else release['databases']
    args = ['sudo', '-n', '/run/neko-stage-app', token, plan['operation'], plan['current_snapshot'],
            db['core'], db['extra'], plan['package'], plan['version'], plan['sha256'], str(plan['archive_bytes'])]
    if plan['id'] == SUPPORT:
        source = {'snapshot': plan['current_snapshot'], 'facts': {'PACKAGES': plan['before_sha256']}}
        if transaction(source, release, {'id': SUPPORT, 'operation': 'install'}) != plan:
            raise RuntimeError('Flatpak selection does not match the reviewed source system')
        args.append(support_plan(match_inventory(source)[2])[3])
    return args


def explicit(plan):
    # Upgrades must preserve the reason even for the application itself.
    omit = '' if plan['full_upgrade'] else f'grep -Fxv -- {plan["package"]} | '
    if plan['id'] == SUPPORT:
        omit = 'grep -Fxv -e flatpak -e xdg-desktop-portal-gtk -e python-gobject | '
    return 'LC_ALL=C pacman -Qqe | ' + omit + 'LC_ALL=C sort'


def check_before(plan):
    """Run as the VM user, including preference reads from the private HOME."""
    ids = [] if plan['id'] == SUPPORT else [plan['id']]
    if plan['full_upgrade']:
        ids.append('org.mozilla.firefox')
    check_pin = f'''
import sys
sys.path.insert(0, '/usr/local/lib/nekoos/apps')
import neko_apps as client
catalog = client.catalog_for_snapshot({plan['target_snapshot']!r})
for identity in {ids!r}:
    selected = client.preference(catalog, identity, 'plan')['selected']
    if not selected or selected['provider'] != 'arch' or selected['reasons']:
        sys.exit('NEKO_APP_PIN_CONFLICT ' + identity)
'''
    return (f'test "$(LC_ALL=C pacman -Q | sha256sum | cut -d" " -f1)" = {plan["before_sha256"]}\n'
            'test "$(id -u)" = 1000\n'
            f'python3 -IB -c {shlex.quote(check_pin)}\n'
            f'{explicit(plan)} | '
            'sudo -n tee /run/neko-explicit-before >/dev/null\n')


def check_after(plan):
    package = plan['package']
    result = (f'test "$(LC_ALL=C pacman -Q | sha256sum | cut -d" " -f1)" = {plan["after_sha256"]}\n'
              f'{explicit(plan)} | '
              'cmp /run/neko-explicit-before -\n')
    if plan['operation'] == 'install':
        result += f'LC_ALL=C pacman -Qqe | grep -Fx -- {package}\n'
    return result


def health_check(plan):
    identity = plan['id']
    if identity == SUPPORT:
        return (f'test "$(pacman -Q -- flatpak)" = "flatpak {plan["version"]}"\n'
                'pacman -Qk -- flatpak xdg-desktop-portal xdg-desktop-portal-gtk python-gobject\n'
                'flatpak --version\n'
                'python3 -IB -c \'import gi; gi.require_version("Flatpak", "1.0"); '
                'from gi.repository import Flatpak; assert Flatpak.Transaction\'\n'
                'test -x /usr/lib/xdg-document-portal\n'
                'test -x /usr/lib/xdg-desktop-portal-gtk\n')
    package, launcher = apps.LAUNCHERS[identity]
    if plan['operation'] == 'remove':
        return (f'if pacman -Q -- {package} >/dev/null 2>&1; then false; fi\n'
                f'test ! -e /usr/share/applications/{launcher}\n')
    return (f'test "$(pacman -Q -- {package})" = "{package} {plan["version"]}"\n'
            f'pacman -Qk -- {package}\n'
            f'neko-apps plan {identity} --json | python3 -c '
            '\'import json,sys; p=json.load(sys.stdin); sys.exit(0 if p["can_open"] else 1)\'\n')


def inventory(record):
    snapshot, installed = current(record)
    catalog = apps.catalog_for_snapshot(snapshot)
    rows = []
    for app in catalog['applications']:
        identity = app['id']
        selected = apps.plan(catalog, identity, source='arch')['selected']
        if selected and (identity not in (VIEWER, BROWSER) or selected['package'] in installed):
            rows.append({'id': identity, 'name': app['name'], 'package': selected['package'],
                         'version': selected['package_version']})
    if 'flatpak' in installed:
        rows.append({'id': SUPPORT, 'name': 'Поддержка Flatpak', 'package': 'flatpak',
                     'version': build(snapshot, SUPPORT)[1]})
    return {'snapshot': snapshot, 'installed': rows, 'evidence': 'last_verified_generation'}


def application_plan(manager, state, release, approval, request):
    source = state['generations'][state['active']]
    item = transaction(source, release, request)
    stage = manager.staging_plan(state, release, use_cache=item['full_upgrade'], application=item)
    item.update(prepared=False, approval_sha256=approval['sha256'], active=state['active'],
                blockers=stage['prepare_blockers'], previous=stage['previous'],
                storage=stage['storage'], activation_requires_replace_previous=bool(state['previous']))
    return item


def execute(manager, action, identity=None, confirm=False):
    state = manager.load()
    source = state['generations'][state['active']]
    if action == 'list':
        return inventory(source)
    if action in ('search', 'show', 'plan'):
        snapshot, _ = current(source)
        catalog = apps.catalog_for_snapshot(snapshot)
        if action == 'search':
            return {'target': catalog['target'], 'results': apps.search(catalog, identity or '')}
        return (apps.card(catalog, identity) if action == 'show' else
                apps.plan(catalog, identity, source='arch'))
    release, approval = manager.approved_release()
    request = {'operation': action, 'id': identity}
    item = application_plan(manager, state, release, approval, request)
    if confirm and item['change']:
        if item['blockers']:
            raise RuntimeError('Подготовка заблокирована — ' + ', '.join(item['blockers']))
        with redirect_stdout(sys.stderr):
            manager.prepare(application=request, reviewed_approval=item['approval_sha256'])
        pending = manager.load()['pending']
        if pending['phase'] != 'ready' or pending.get('application') != request:
            raise RuntimeError('Кандидат не подтверждён.')
        item.update(prepared=True, candidate=pending['id'])
    return item


def describe(item):
    if 'installed' in item:
        return '\n'.join(['Последняя проверка поколения · ' + item['snapshot']] +
                         [f"{i['name']}  {i['version']}  {i['id']}" for i in item['installed']])
    if 'operation' not in item:
        return apps.describe(item)
    title = {'install': 'Установка', 'remove': 'Удаление', 'update': 'Обновление'}[item['operation']]
    result = [f"{title} · Arch extra · {item['package']} {item['version']} · {item['target_snapshot']}"]
    if not item['change']:
        return '\n'.join(result + ['Изменения не нужны.'])
    if item['full_upgrade']:
        result.append(f"Сейчас установлена версия {item['installed_version']}. Вместе с ней обновится система.")
    if item['extra_packages']:
        result.append('Другие пакеты — ' + ', '.join(item['extra_packages']))
    if item['id'] == SUPPORT:
        result.append(f"Вместе с зависимостями потребуется {item['installed_bytes_including_dependencies']} байт.")
    result.extend([f"Архивы пакетов до учёта кэша — {item['download_bytes']} байт.",
                   f"Размер приложения изменится на {item['application_delta_bytes']:+d} байт.",
                   f"Для подготовки нужно {item['storage']['required_free_bytes'] / 1024**3:g} ГиБ свободного места."])
    if item['prepared']:
        result.append('Кандидат проверен. Активная система не переключалась. Проверьте bash os arch update plan --summary.')
    elif item['blockers']:
        result.append('Подготовка заблокирована — ' + ', '.join(item['blockers']))
    else:
        result.append('Только план. С --confirm создаётся проверочная копия системы и отдельная копия HOME.')
    if item['previous']:
        result.append('Для включения потребуется отдельно подтвердить замену самого старого резерва.')
    return '\n'.join(result)


def main(argv=None):
    import arch_update as update
    parser = argparse.ArgumentParser(prog='bash os arch apps --managed', description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest='action', required=True)
    for name in ('search', 'show', 'plan', 'list', *OPERATIONS):
        sub = actions.add_parser(name, allow_abbrev=False)
        if name != 'list':
            sub.add_argument('identity', nargs='?' if name == 'search' else None)
        if name in OPERATIONS:
            sub.add_argument('--confirm', action='store_true', help='prepare a candidate only')
            sub.add_argument('--timeout', type=int, help='seconds per guest boot during preparation')
        sub.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    limit = getattr(args, 'timeout', None)
    if limit is not None and limit < 1:
        parser.error('--timeout must be positive')
    if sys.platform != 'linux' or os.geteuid() == 0 or str(ROOT).startswith('/mnt/'):
        parser.error('use an ordinary user in the native Linux workspace')
    if not (ROOT / 'out/arch/managed/state.json').exists():
        raise RuntimeError('Сначала настройте управляемую VM через bash os arch update init.')
    with update.vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True), \
            update.vm.file_lock(ROOT / 'out/arch/.managed.lock'):
        manager = update.Manager() if limit is None else update.Manager(timeout=limit)
        item = execute(manager, args.action, getattr(args, 'identity', None),
                       getattr(args, 'confirm', False))
        print(json.dumps(item, ensure_ascii=False) if args.json else describe(item))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_MANAGED_APPS_FAILED: {error}')
