"""Install only the selected QA release on a disposable disk and verify A -> B -> A."""
import re

import arch_vm as vm
from arch_windows_kit import ARCHES, require

STAGES = ('prepare', 'switch', 'return')
A = '11.17-1'
B = '11.18-1'
RELEASES = {'prepare': A, 'switch': B, 'return': A}
SETUP = r'''
export LC_ALL=C
test "$(ls -1 /sys/class/net)" = lo
test "$(cat /sys/block/vdb/ro)" = 1
pacman -Q | sort > "$HOME/before-runtime"
cfg=/run/neko-win-qa.conf
printf '[options]\nSigLevel = Required TrustedOnly\nLocalFileSigLevel = Required TrustedOnly\n' |
    sudo -n tee "$cfg" > /dev/null
sudo -n pacman --config "$cfg" --noconfirm -U -- @FILES@
test "$(pacman -Q wine)" = 'wine @VERSION@'
test "$(pacman -Q ntsync-autoload)" = 'ntsync-autoload 1-1'
pacman -Q | sort > "$HOME/after-runtime"
grep -vE '^(wine|ntsync-autoload) ' "$HOME/before-runtime" > "$HOME/expected-rest"
grep -vE '^(wine|ntsync-autoload) ' "$HOME/after-runtime" | cmp "$HOME/expected-rest" -
'''


def package_command(stage):
    version = RELEASES[stage]
    if stage == 'prepare':
        setup = "test ! -e /usr/bin/wine\ntest ! -e \"$HOME/.neko-windows\"\n"
        extra = '/mnt/ntsync-autoload-1-1-any.pkg.tar.zst '
    else:
        expected = A if stage == 'switch' else B
        setup = f"test \"$(pacman -Q wine)\" = 'wine {expected}'\n"
        extra = ''
    folder = '/mnt/older' if version == A else '/mnt'
    return setup + SETUP.replace('@VERSION@', version).replace(
        '@FILES@', extra + f'{folder}/wine-{version}-x86_64.pkg.tar.zst')


def collect(guest, stage, install, check):
    guest.check(package_command(stage), 'NEKO_PROFILE_PACKAGE')
    guest.check((install if stage == 'prepare' else '') + check, 'NEKO_PROFILE_RUNNER')
    guest.check('desktop_environment\npython3 -IBu /mnt/profiles.py ' + stage, 'NEKO_PROFILE_OK')
    return [dict(vm.parse_json(line.split(' ', 1)[1], 'Runtime event'), stage=stage)
            for line in guest.content().splitlines() if line.startswith('NEKO_WIN_EVENT ')]


def registry(item):
    return (isinstance(item, dict) and set(item) == {'system', 'user', 'canary'}
            and all(isinstance(s, str) and re.fullmatch('[a-f0-9]{64}', s) for s in item.values()))


def verify(events, ref, cases):
    markers = set()
    require(all(row.get('arch') in ARCHES and row.get('stage') in STAGES for row in events), 'Unknown profile')
    for arch in ARCHES:
        target = ref['samples'][arch]
        doc, save = target['document_sha256'], target['save_sha256']
        rows = [e for e in events if e['arch'] == arch]
        steps = [e for e in rows if 'selected' in e]
        require([e['stage'] for e in steps] == list(STAGES), 'Missing runtime switch or rollback')
        a, b, restored = steps
        require(a['previous'] is None and a['restored'] is None and a['shared'] is None
                and b['restored'] is None and b['previous'] == a['registry']
                and restored['previous'] == b['registry'] and restored['restored'] == a['registry'],
                'Inactive registry changed across boots')
        for step in steps:
            stage = step['stage']
            version = RELEASES[stage]
            other = B if version == A else A
            require(step['selected'] == 'wine-' + version and step['exact_exit'] == 4660
                    and step['unavailable'] == 'wine-' + other and step['mode'] == '0700'
                    and step['package'] == 'wine ' + version + '\nntsync-autoload 1-1'
                    and step['implementation'] == 'wine-' + version.rsplit('-', 1)[0]
                    and step['drives'] == {'C': 'per-version', 'Z': '/'} and step['font']
                    and step['user_locale'] == 'C.UTF-8' and registry(step['registry']),
                    'Missing runtime or profile facts')
            if stage != 'prepare':
                require(step['shared'] == dict(document=doc, game=save), 'Cross-version file mismatch')
            if stage != 'return':
                token = step['registry']['canary']
                require(token not in markers, 'Two programs shared a profile')
                markers.add(token)
        require(restored['registry']['canary'] == a['registry']['canary'], 'Lost settings on return')
        for version in (A, B):
            part = [e for e in rows if RELEASES[e['stage']] == version]
            sample = [e for e in part if 'case' in e]
            require([e['case'] for e in sample] == list(cases), 'Incomplete runtime comparison')
            for e in sample:
                expected = target['cases'][e['case']]
                require(e['observed'] == expected and e['shell'] == (expected['exit'] & 255),
                        'Runtime differs from Windows')
            docs = [e for e in part if 'document_sha256' in e]
            require(len(docs) == 3 and all(e['document_sha256'] == doc and e['save_sha256'] == save for e in docs),
                    'Document verification missing')
