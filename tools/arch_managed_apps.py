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

BROWSER = apps.LIBREWOLF
VIEWER = base.IDENTITY
TESTING = apps.TESTING_SNAPSHOT
# sha256sum of LC_ALL=C pacman -Q, indexed by optional packages only.
# An unrecognised inventory needs a fresh review before we predict a change.
INVENTORIES = {
    base.SNAPSHOT: {
        (): base.BASE,
        ('ristretto',): '4f6eb442a7f82dadbe233502181cf79b0a6ea35922c43bb94138ff320e7f13e1',
        ('librewolf',): '7a730d35689a295e7b2df99efc8236b145daf0599f0ec5c927a168d2ae93d39a',
        ('librewolf', 'ristretto'): '128f338d44bf8aacd0428a04c0763eb0a2dcc32392e2d3ed80621584d988fe20',
    },
    TESTING: {
        (): '5eb49b45f96077f0c430f9372c9507c1ad9ab2d9b767e934332d1102bb7cd1a6',
        ('ristretto',): '4f6bf831827d6b57de295cb2d7a99aa4c5e3acc9b56f6e938b9ecc05a9cc1cdf',
        ('librewolf',): '88b9217e407219d0e5a5b25da9737bd67647f387f4de55caa0bb8a13daff4446',
        ('librewolf', 'ristretto'): 'a43167cfb965417d4e8a380135ea493a7e41a9b066620c08eb502ac2332e8a4d',
    },
}
# (pacman version, archive bytes, installed bytes, archive SHA-256)
WOLF = {
    base.SNAPSHOT: ('156.0.1_1-1', 102321020, 451545186,
                    '131729e586f71560f3dbd76d0ace6132ce7a6f6c46781c857e661b6cb05cf63d'),
    TESTING: ('157.0.0_1-1', 102821625, 454688805,
              '085638da291d7bf9a525cc69ea62447bfe6f313a435a891a2544dbf60641573a'),
}
SYSTEM_UPDATES = ['firefox', 'firefox-i18n-ru', 'gdb', 'gdb-common', 'libpng', 'llvm-libs',
                  'mesa', 'openssl', 'pam', 'pcre2', 'tzdata']
SYSTEM_DOWNLOAD = 165021147
OPERATIONS = ('install', 'remove', 'update')


def current(record):
    snapshot = base.SNAPSHOT if record['snapshot'] == 'imported' else record['snapshot']
    for installed, packages in INVENTORIES.get(snapshot, {}).items():
        if record['facts']['PACKAGES'] == packages:
            return snapshot, set(installed)
    raise RuntimeError('Для состава этого поколения нет проверенного плана приложений.')


def build(snapshot, identity):
    version, size, installed, digest = (WOLF[snapshot] if identity == BROWSER else
                                         (base.VERSION, base.BYTES, base.INSTALLED_BYTES, base.SHA256))
    catalog = apps.catalog_for_snapshot(snapshot)
    selected = apps.plan(catalog, identity, source='arch', package_version=version)['selected']
    if (not selected or selected['reasons'] or selected['channel'] != 'extra'
            or selected['package'] != apps.LAUNCHERS[identity][0] or selected['architecture'] != 'x86_64'):
        raise RuntimeError('Нет проверенной сборки Arch extra для этого поколения.')
    return selected['package'], version, size, installed, digest


def validate_request(request):
    if (not isinstance(request, dict) or set(request) != {'operation', 'id'}
            or request['operation'] not in OPERATIONS or request['id'] not in (BROWSER, VIEWER)):
        raise RuntimeError('Недопустимая операция с приложением управляемой VM.')


def transaction(source, release, request):
    validate_request(request)
    identity, operation = request['id'], request['operation']
    snapshot, installed = current(source)
    if release['snapshot'] != TESTING:
        raise RuntimeError('Нет плана приложений для этого выпуска.')
    target = release['snapshot'] if operation == 'update' else snapshot
    package, version, size, footprint, digest = build(target, identity)
    present = package in installed
    previous = build(snapshot, identity) if present else None
    if operation == 'update' and not present:
        raise RuntimeError('Сначала установите приложение.')
    if operation == 'remove':
        installed.discard(package)
        changed = present
    else:
        installed.add(package)
        changed = not present or previous[1] != version
    # A no-op on an unchanged application must not schedule an unrelated OS update.
    upgrade = operation == 'update' and changed
    if not upgrade:
        target = snapshot
    download = size if changed and operation != 'remove' else 0
    return {'operation': operation, 'id': identity, 'package': package, 'source': 'arch',
            'channel': 'extra', 'current_snapshot': snapshot, 'target_snapshot': target,
            'generation_snapshot': target if upgrade else source['snapshot'],
            'installed_version': previous[1] if present else None, 'version': version,
            'change': changed, 'full_upgrade': upgrade, 'sha256': digest,
            'application_download_bytes': download, 'archive_bytes': size,
            'download_bytes': download + (SYSTEM_DOWNLOAD if upgrade else 0),
            'application_delta_bytes': (0 if operation == 'remove' else footprint) -
                                       (previous[3] if present else 0),
            'extra_packages': SYSTEM_UPDATES if upgrade else [],
            'before_sha256': source['facts']['PACKAGES'],
            'after_sha256': INVENTORIES[target][tuple(sorted(installed))]}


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
    return ['sudo', '-n', '/run/neko-stage-app', token, plan['operation'], plan['current_snapshot'],
            db['core'], db['extra'], plan['package'], plan['version'], plan['sha256'], str(plan['archive_bytes'])]


def explicit(plan):
    # Upgrades must preserve the reason even for the application itself.
    omit = '' if plan['full_upgrade'] else f'grep -Fxv -- {plan["package"]} | '
    return 'LC_ALL=C pacman -Qqe | ' + omit + 'LC_ALL=C sort'


def check_before(plan):
    """Run as the VM user, including preference reads from the private HOME."""
    ids = [plan['id']]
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
    return {'snapshot': snapshot, 'installed': rows, 'evidence': 'last_verified_generation'}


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
    item = transaction(source, release, request)
    stage = manager.staging_plan(state, release, use_cache=item['full_upgrade'], application=item)
    item.update(prepared=False, approval_sha256=approval['sha256'], active=state['active'],
                blockers=stage['prepare_blockers'], previous=stage['previous'],
                storage=stage['storage'], activation_requires_replace_previous=bool(state['previous']))
    if confirm and item['change']:
        if item['blockers']:
            raise RuntimeError('Подготовка заблокирована — ' + ', '.join(item['blockers']))
        with redirect_stdout(sys.stderr):
            manager.prepare(application=request)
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
        result.append('Другие пакеты — ' + ', '.join(item['extra_packages']))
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
        sub.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if sys.platform != 'linux' or os.geteuid() == 0 or str(ROOT).startswith('/mnt/'):
        parser.error('use an ordinary user in the native Linux workspace')
    if not (ROOT / 'out/arch/managed/state.json').exists():
        raise RuntimeError('Сначала настройте управляемую VM через bash os arch update init.')
    with update.vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True), \
            update.vm.file_lock(ROOT / 'out/arch/.managed.lock'):
        item = execute(update.Manager(), args.action, getattr(args, 'identity', None),
                       getattr(args, 'confirm', False))
        print(json.dumps(item, ensure_ascii=False) if args.json else describe(item))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_MANAGED_APPS_FAILED: {error}')
