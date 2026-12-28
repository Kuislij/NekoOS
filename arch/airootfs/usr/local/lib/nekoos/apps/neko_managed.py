"""Shared package calculations. Only the host can approve or stage a release."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import arch_app as base
import neko_apps as apps
import neko_session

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
PORT = 'org.nekoos.update.1'
SENT = Path(f'/run/user/{os.getuid()}/nekoos-update-sent')


def ticket(generation, plan):
    """A fixed-size hint for one specific plan, never authorization or a command."""
    if not neko_session.ID.fullmatch(generation) or not plan['full_upgrade'] or plan['id'] != BROWSER:
        raise ValueError('Нет полного плана обновления LibreWolf.')
    data = json.dumps([PORT, generation, plan], sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode('ascii')).hexdigest()


def update_port():
    try:
        path = (Path('/dev/virtio-ports') / PORT).resolve(strict=True)
        if (path.parent == Path('/dev') and re.fullmatch(r'vport[0-9]+p[0-9]+', path.name)
                and path.is_char_device() and os.access(path, os.W_OK)):
            return path
    except OSError:
        pass
    return None


def send_request(reviewed):
    # Re-read pacman and both pins after the dialog. No update, sudo or shutdown in the guest.
    updates = apps.overview(apps.local_catalog())['updates']
    port = update_port()
    if not reviewed or reviewed != updates.get('ticket') or port is None:
        raise RuntimeError('План изменился или менеджер недоступен. Обновите сведения клавишей F5.')
    fd = os.open(port, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY)
    try:
        if not stat.S_ISCHR(os.fstat(fd).st_mode):
            raise RuntimeError('Канал менеджера недоступен.')
        # A second click or a second window must not send a second frame.
        with SENT.open('xb') as marker:
            try:
                marker.write(reviewed.encode('ascii'))
                marker.flush()
                if os.write(fd, reviewed.encode('ascii')) != 64:
                    raise RuntimeError('Запрос передан не полностью. Запустите VM заново.')
            except BaseException:
                SENT.unlink(missing_ok=True)
                raise
    finally:
        os.close(fd)
    return {'operation': 'request-update', 'sent': True}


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


def update_preview(snapshot, listing):
    """Match the exact installed generation; never use the guest as release authority."""
    def unavailable(reason):
        return {'status': 'unavailable', 'summary': reason, 'transaction': None, 'blocked_by': []}

    if os.path.lexists(base.DB_LOCK):
        return unavailable('База пакетов занята. После завершения операции нажмите F5.')
    source = {'snapshot': snapshot, 'facts': {'PACKAGES': hashlib.sha256(listing.encode()).hexdigest()}}
    try:
        plan = transaction(source, {'snapshot': TESTING}, {'operation': 'update', 'id': BROWSER})
    except (ValueError, RuntimeError, OSError):
        return unavailable('Состав пакетов отличается от проверенного. Откройте менеджер NekoOS на хосте.')
    if not plan['change']:
        return {'status': 'unchanged', 'transaction': plan, 'blocked_by': [],
                'summary': 'В локальном каталоге testing нет более новой проверенной версии LibreWolf.'}
    try:
        target = apps.catalog_for_snapshot(plan['target_snapshot'])
        blocked = []
        for identity in (BROWSER, 'org.mozilla.firefox'):
            selected = apps.preference(target, identity, 'plan')['selected']
            if not selected or selected['provider'] != 'arch' or selected['reasons']:
                blocked.append(apps.lookup(target, identity)['name'])
    except (OSError, ValueError, RuntimeError):
        return unavailable('Не удалось проверить закреплённые версии. Проверьте карточки LibreWolf и Firefox.')
    summary = [
        f"LibreWolf   {plan['installed_version']} → {plan['version']}  ·  Arch / extra",
        f"Весь снимок   {plan['current_snapshot']} → {plan['target_snapshot']}  ·  testing",
        f"Загрузка без кэша   {plan['download_bytes'] / 2**20:.1f} МиБ"
        f"   ·   из них браузер {plan['application_download_bytes'] / 2**20:.1f} МиБ",
        'Также обновятся — ' + ', '.join(plan['extra_packages']) + '.',
        '',
    ]
    result = {'status': 'blocked' if blocked else 'preview', 'transaction': plan, 'blocked_by': blocked}
    if blocked:
        summary.append('Мешает закрепление — ' + ', '.join(blocked) + '. Проверьте карточку программы.')
    elif update_port() is not None and (generation := neko_session.active()):
        if os.path.lexists(SENT):
            summary.append('Запрос уже отправлен. Сохраните работу и выключите NekoOS через меню Xfce. '
                           'В окне менеджера на хосте проверьте план и подтвердите подготовку.')
        else:
            result['ticket'] = ticket(generation, plan)
            summary.append('Передайте план менеджеру. Подготовку копии нужно подтвердить на хосте '
                           'после выключения NekoOS через меню Xfce.')
    else:
        summary.append('Предварительный расчёт. Выключите VM и откройте менеджер NekoOS на хосте.')
    summary.append('Хост проверит подпись выпуска, место для копии и возможность возврата. '
                   'Документы останутся в общей домашней папке.')
    return {**result, 'summary': '\n'.join(summary)}
