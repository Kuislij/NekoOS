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
SUPPORT = 'org.nekoos.FlatpakSupport'
TESTING = apps.TESTING_SNAPSHOT
# sha256sum of LC_ALL=C pacman -Q, indexed by optional packages only.
# An unrecognised inventory needs a fresh review before we predict a change.
INVENTORIES = {
    base.SNAPSHOT: {
        (): base.BASE,
        ('ristretto',): '0840808c8fd7915bf376203207c8c6b38d1ad38a5e997cca5f4bcc60e3fbffd6',
        ('librewolf',): 'd6800dc593b3d54980470fc88868d9ad66becd70e24558bf7dd2d62b206df9cd',
        ('librewolf', 'ristretto'): '288144d192cb71848a668f54c4f0bcbf457f40865a70889856286a7107b7d888',
    },
    TESTING: {
        (): 'a98da50b6bc8810b4431e6b5b380b14efd8a74473c1199720bb4bee092970f69',
        ('ristretto',): '482739f31667d8c37afb2528bd2645de10295e796998431f7efda782950c15ba',
        ('librewolf',): '64ed92d82281d70afe827b18a2b71ea4c2bd15c09a18821a18037693ed836869',
        ('librewolf', 'ristretto'): '84eed44a3c4ea0b883f80413cca17588ca9ec829d9453612788886d033c2f347',
        ('flatpak',): '7db5cd387bed501681be7dda08b2026350524b21b2d7dec012966f7386e17e30',
        ('flatpak', 'ristretto'): '83f88fcf7241b3e42e49bf51e636c335c126ce25da6e9f694129ed4f75f2f96e',
        ('flatpak', 'librewolf'): '9db03612658b00e1795fe1dfb1b0e23f70d5831cf51a4b2b19e76909fef60b67',
        ('flatpak', 'librewolf', 'ristretto'): 'c8453012a998a980b5ce3b0aa8f2e8ba783ce5ebc0d1edd622270728799d96c8',
    },
}
BEFORE_VIDEO = {
    base.SNAPSHOT: {
        (): base.BEFORE_VIDEO,
        ('ristretto',): 'f9896a33670af85845cf11e5be21948abdba26a54b7df4ee907577edc48468bf',
        ('librewolf',): '6df32ec654b3a7a12b93b5fd174b8c8748ad8cf06c7613ddf00001cd71ff6beb',
        ('librewolf', 'ristretto'): '33f31599a94b73f36090a91e0cd93f592b9957340a8a2ee8611618a41e04f8ac',
    },
    TESTING: {
        (): '03dfd0d8cde9d4b5c0ffe68462561773383d34fc45865b69679d392191a010e9',
        ('ristretto',): '0c39e565111fbe2742752ad445d270c3b4787195f34fe1637040fe6f07c59aba',
        ('librewolf',): '9243cb8ba63e3e959088c2bc290019c1aec60deb84c7624c507bf6ad87ea71e6',
        ('librewolf', 'ristretto'): 'daa4d214f19e62aff76ddf56589baea11b0f193432de3f769aaa15bd8dbad34b',
        ('flatpak',): '07039ac7c624e2de803cdb58f85a46a809d691d329fe6797e9e7f1f0bafc7551',
        ('flatpak', 'ristretto'): '26aab72a1be52ae7277f14c06dfb6fe20dacb5ad0c2975e1ce992f76f4fc97d5',
        ('flatpak', 'librewolf'): 'e298be5939eb9ec7b902b09c36d21bdd65cc1fd9f574e2e5410e6de5006e4f71',
        ('flatpak', 'librewolf', 'ristretto'): '70111baacdd72f73cca71d7bb6bc88bb3e1dc3ac5587525e1c5bd273623e609f',
    },
}
BEFORE_LOCK = {
    base.SNAPSHOT: {
        (): base.BEFORE_LOCK,
        ('ristretto',): 'b871df4b605cf52685667857ae8a54372d06ed6e71726ee061da46a856376881',
        ('librewolf',): '794d1afb7b5f7c62ec73478075df26cc6ccf9e94a8d82ba9333871ccd866730d',
        ('librewolf', 'ristretto'): '5ce7d2d56d486d46cf9dc8e6839cd49731fc5ecf2856e66d33b3efd27f66255b',
    },
    TESTING: {
        (): 'dff4711c2185f4cfe05ffa55f20ab1c926b8a338c8352db29e8d83c1189ff3bc',
        ('ristretto',): '21f8f29d1ea9c8fbd07d001025781a7861754f6d180c205db3ee90eba9d1ae11',
        ('librewolf',): 'ecd993b51f2ebe51d18296152a29dc26d4a4036867d95d824202e4de5999614b',
        ('librewolf', 'ristretto'): '7b1de27dd16ec901d55bd68ba3b68dde6aa94fbfaac9f868f9091ffa0db5a001',
        ('flatpak',): 'd3af8684f6fcb5446682b33c242bc719bb9cdc74683a13ec73b681b03056f178',
        ('flatpak', 'ristretto'): 'f4ce278fee6b9a3d92bba38d6ac8c60f86209f90260beb1bfda48b42b956a281',
        ('flatpak', 'librewolf'): 'dc4651bd8a2ded5349fde5597f951d6b6413853d321a3d2b7da6008aa3afd31b',
        ('flatpak', 'librewolf', 'ristretto'): '35ccb2163c73bf2b48687d180e6055fcfcc47c7f487ec51eb7ee829bfc91c2c9',
    },
}
BEFORE_AUDIO = {
    base.SNAPSHOT: {
        (): base.BEFORE_AUDIO,
        ('ristretto',): '87dd0a808e0a6301f4252b82a6766d0736d18901c562dbe58c80ca31737884f0',
        ('librewolf',): '8629238f8067d5a8bf555b63d8a44a7e01c2f36430b8ad2d70a3386169584b5f',
        ('librewolf', 'ristretto'): 'f4b263e9c9809afb938cc41d86e68da2094fe88a7d79e50729c38a036f7f4f53',
    },
    TESTING: {
        (): '65addf49d101ae0cc628085757b7b15baff6a5963d5c4810df685ea4f66352b3',
        ('ristretto',): 'c1982804b88e3e4474d3efbd003ba06c5ea45f0cdd00764561c6f5add3888f83',
        ('librewolf',): 'b80326ff11e1466e0555cf56833be8532da3904dbd3e62540b058c174c2b9915',
        ('librewolf', 'ristretto'): 'e3c3a5f1760995acc9e9399fbb8b3bf694a8e3d5d21f636e5048a459a77f0212',
        ('flatpak',): '21757d3768b4972e902caaea86d0d7d313931e34bbb733e1ebef32c4d7830159',
        ('flatpak', 'ristretto'): '32bb918cdbeafd62b47bf6f5317f8b6963256d00af18519587987c21e1062ad7',
        ('flatpak', 'librewolf'): 'a479cf5a2d480f2f3ccac77689d7f0d88bd78b0ef65adaa91efed0af5fd4a3dd',
        ('flatpak', 'librewolf', 'ristretto'): 'eaa3c9821b9c3a4430b1aab257dbb921df636b7ca7633a2609561fe80df5f89f',
    },
}
# The older disk and its fallback must keep their exact package family.
# Never strip individual archive packages when matching an unknown root.
BEFORE_ARCHIVES = {
    base.SNAPSHOT: {
        (): base.BEFORE_ARCHIVES,
        ('ristretto',): '4f6eb442a7f82dadbe233502181cf79b0a6ea35922c43bb94138ff320e7f13e1',
        ('librewolf',): '7a730d35689a295e7b2df99efc8236b145daf0599f0ec5c927a168d2ae93d39a',
        ('librewolf', 'ristretto'): '128f338d44bf8aacd0428a04c0763eb0a2dcc32392e2d3ed80621584d988fe20',
    },
    TESTING: {
        (): '5eb49b45f96077f0c430f9372c9507c1ad9ab2d9b767e934332d1102bb7cd1a6',
        ('ristretto',): '4f6bf831827d6b57de295cb2d7a99aa4c5e3acc9b56f6e938b9ecc05a9cc1cdf',
        ('librewolf',): '88b9217e407219d0e5a5b25da9737bd67647f387f4de55caa0bb8a13daff4446',
        ('librewolf', 'ristretto'): 'a43167cfb965417d4e8a380135ea493a7e41a9b066620c08eb502ac2332e8a4d',
        ('flatpak',): 'e26e963c995f699af4de0b5ca8e84724c823467bdf8ba3eed40ddc2ab287a48a',
        ('flatpak', 'ristretto'): '8aad69784034465498c88b2959bf5cc57146c0d61a7e8c954e4013c257281407',
        ('flatpak', 'librewolf'): 'c626742155813e13c26610768ed4a28e069d520f0cbf8ca992114c75c4c15c84',
        ('flatpak', 'librewolf', 'ristretto'): 'f3a22308ffc60576f05dde44276d69486e214314e411f677e63683032fa37726',
    },
}
# (pacman version, archive bytes, installed bytes, archive SHA-256)
WOLF = {
    base.SNAPSHOT: ('156.0.1_1-1', 102321020, 451545186,
                    '131729e586f71560f3dbd76d0ace6132ce7a6f6c46781c857e661b6cb05cf63d'),
    TESTING: ('157.0.0_1-1', 102821625, 454688805,
              '085638da291d7bf9a525cc69ea62447bfe6f313a435a891a2544dbf60641573a'),
}
OLDER_UPDATES = ['firefox', 'firefox-i18n-ru', 'gdb', 'gdb-common', 'libpng', 'llvm-libs',
                 'mesa', 'openssl', 'pam', 'pcre2', 'tzdata']
SYSTEM_UPDATES = sorted(OLDER_UPDATES + ['libwireplumber', 'pangomm-2.48', 'wireplumber'])
SYSTEM_DOWNLOAD = 165775792
# All dependencies in the signed 2026/10/01 databases. The staging helper
# checks pacman's exact ordered plan, including filenames, versions and hashes.
OLDER_DEPS = (
    'accountsservice appstream cfitsio composefs gobject-introspection-runtime graphene '
    'gst-plugins-base-libs gstreamer hdf5 hwloc imath libaec libblake3 libcgif libfyaml '
    'libgirepository libimagequant libmalcontent libmatio libpipewire libraw libvips libxmlb '
    'onetbb openexr openjph orc ostree pipewire python-gobject xdg-dbus-proxy '
    'xdg-desktop-portal xdg-desktop-portal-gtk xdg-utils').split()
AUDIO_DEPS = sorted(set(OLDER_DEPS) - {
    'graphene', 'gst-plugins-base-libs', 'gstreamer', 'libpipewire', 'orc', 'pipewire',
    'xdg-desktop-portal', 'xdg-desktop-portal-gtk',
})
SUPPORT_DEPS = sorted(set(AUDIO_DEPS) - {'gobject-introspection-runtime', 'libgirepository', 'python-gobject'})
SUPPORT_DOWNLOAD = 21060667
SUPPORT_SIZE = 102369164
SUPPORT_SELECTION = 'db87026b09ac7898388fd34251687cf145df83fb420988b90dee6fc76df7928e'
AUDIO_SELECTION = 'cb6b24575a51ae659cd2a9aa765d072e66719794435e918783990a60d34f1c7f'
OLDER_SELECTION = 'cd44e26de01044c5004cae4c4c9a00c7917ba2a743c9ff041cf3b6ea945de3fa'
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


def match_inventory(record):
    snapshot = base.SNAPSHOT if record['snapshot'] == 'imported' else record['snapshot']
    for family in (INVENTORIES, BEFORE_VIDEO, BEFORE_LOCK, BEFORE_AUDIO, BEFORE_ARCHIVES):
        for installed, packages in family.get(snapshot, {}).items():
            if record['facts']['PACKAGES'] == packages:
                return snapshot, set(installed), family
    raise RuntimeError('Для состава этого поколения нет проверенного плана приложений.')


def current(record):
    snapshot, installed, _ = match_inventory(record)
    return snapshot, installed


def system_plan(family):
    """System package changes depend on what the imported root already contains."""
    if family is INVENTORIES or family is BEFORE_VIDEO or family is BEFORE_LOCK:
        return SYSTEM_UPDATES, SYSTEM_DOWNLOAD
    if family is BEFORE_AUDIO or family is BEFORE_ARCHIVES:
        return OLDER_UPDATES, 165021147
    raise RuntimeError('Неизвестный состав исходной системы.')


def support_plan(family):
    """Pin each supported root's missing packages, sizes and exact archive selection."""
    if family is INVENTORIES or family is BEFORE_VIDEO:
        return SUPPORT_DEPS, SUPPORT_DOWNLOAD, SUPPORT_SIZE, SUPPORT_SELECTION
    if family is BEFORE_LOCK:
        return AUDIO_DEPS, 21575113, 105694740, AUDIO_SELECTION
    if family is BEFORE_AUDIO or family is BEFORE_ARCHIVES:
        return OLDER_DEPS, 29247539, 143989387, OLDER_SELECTION
    raise RuntimeError('Неизвестный состав исходной системы.')


def build(snapshot, identity):
    if identity == SUPPORT:
        if snapshot != TESTING:
            raise RuntimeError('Для Flatpak сначала обновите систему до проверенного выпуска testing.')
        return ('flatpak', '1:1.18.4-1', 2050038, 8468006,
                '63729404b9364110bae7248eb3e5e03f3775ab6973f9c695e1f4f16a70ee076c')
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
            or request['operation'] not in OPERATIONS or request['id'] not in (BROWSER, VIEWER, SUPPORT)
            or request['id'] == SUPPORT and request['operation'] != 'install'):
        raise RuntimeError('Недопустимая операция с приложением управляемой VM.')


def transaction(source, release, request):
    validate_request(request)
    identity, operation = request['id'], request['operation']
    snapshot, installed, family = match_inventory(source)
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
    enable = identity == SUPPORT and changed
    updates, system_bytes = system_plan(family)
    dependencies, support_bytes, support_size, _ = support_plan(family)
    return {'operation': operation, 'id': identity, 'package': package, 'source': 'arch',
            'channel': 'extra', 'current_snapshot': snapshot, 'target_snapshot': target,
            'generation_snapshot': target if upgrade else source['snapshot'],
            'installed_version': previous[1] if present else None, 'version': version,
            'change': changed, 'full_upgrade': upgrade, 'sha256': digest,
            'application_download_bytes': download, 'archive_bytes': size,
            'download_bytes': support_bytes if enable else download + (system_bytes if upgrade else 0),
            'application_delta_bytes': (0 if operation == 'remove' else footprint) -
                                       (previous[3] if present else 0),
            'extra_packages': dependencies if enable else updates if upgrade else [],
            **({'installed_bytes_including_dependencies': support_size} if enable else {}),
            'before_sha256': source['facts']['PACKAGES'],
            'after_sha256': family[target][tuple(sorted(installed))]}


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
