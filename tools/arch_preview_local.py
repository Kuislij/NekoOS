"""Replay the unseen-program scenario using only the installed Windows package.

The application files and the clipboard witness live on the QA medium.
Nothing here is a component of the installed launcher.
"""
import shutil

import arch_vm as vm
import arch_windows_local as local
import windows_desktop_build as build
from windows_desktop_build import require

OBSERVERS = {name: path for name, path in local.HELPERS.items() if name != 'session.py'}
WITNESS = 'compat/windows/probes/boundary.c'
SCENARIO = ('tools/arch_preview_local.py', 'tools/arch_windows_local.py', WITNESS,
            'compat/windows/probes/local/notebook.wxs', *OBSERVERS.values())
SHOTS = [name for stage in local.SHOTS.values() for name in stage]

COPY = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test ! -e /usr/local/share/nekoos/windows-qa
test ! -e /usr/local/bin/neko
test -x /usr/local/lib/nekoos/windows/neko
test ! -e "$HOME/.preview-local"
mkdir -m 0700 "$HOME/.preview-local"
cp /mnt/center/probes/*.py /mnt/center/local/fixture.json /mnt/center/probes/clipboard "$HOME/.preview-local/"
chmod 0700 "$HOME/.preview-local/clipboard"
'''
DOCUMENTS = r'''
test ! -e /dev/vdb
test ! -e /dev/vdc
test ! -e /usr/local/lib/nekoos/windows/neko
python3 -IB "$HOME/.preview-local/local.py" documents
'''


def sources(root):
    return {path: vm.sha256_file(root / path) for path in SCENARIO}


def prepare(root, folder, anchor, work):
    # Reuse the exact #83 kit and its separate Windows reference. The
    # packaged worker must not be a QA runner with an application table.
    require(folder.resolve() == folder.absolute() and not str(folder.resolve()).startswith('/mnt/'),
            'Use a local Linux test kit')
    inputs = sources(root)
    info = local.prepare_images(folder, anchor, root)
    (anchor / 'local/fixture.json').write_bytes(build.encode(info))
    binaries = info['fixture']['binaries']
    markers = [h for files in binaries.values() for h in files.values()]
    markers += ['Leaf.exe', 'Wizard.exe', 'Notebook.msi', 'book.txt', 'LeafPage', 'neko-local-1']
    for name in build.INPUTS:
        payload = build.regular(root / name).lower()
        require(not any(marker.lower().encode() in payload for marker in markers), f'Fixture rule in {name}')
    probes = anchor / 'probes'
    probes.mkdir()
    for name, path in OBSERVERS.items():
        shutil.copyfile(root / path, probes / name)
        require(vm.sha256_file(probes / name) == inputs[path], 'Observer changed')
    source = work / 'observer-source'
    source.mkdir()
    shutil.copyfile(root / WITNESS, source / 'boundary.c')
    require(vm.sha256_file(source / 'boundary.c') == inputs[WITNESS], 'Clipboard witness source changed')
    build.arch(root / 'build/arch/rootfs', source, probes, r'''
cc -std=c17 -O2 -Wall -Wextra -Werror -fPIE -pie -Wl,-z,relro,-z,now \
   -o clipboard /tmp/input/boundary.c $(pkg-config --cflags --libs gtk+-3.0)
''')
    return dict(inputs=inputs, build=info['build'], binaries=binaries, events=[], captures={},
                fixture=vm.sha256_file(anchor / 'local/fixture.json'), clipboard=vm.sha256_file(probes / 'clipboard'))


def exercise(guest, stage, previews, record):
    if stage == 'install':
        guest.check(COPY, 'NEKO_PREVIEW_LOCAL_OBSERVERS')
    verify_files = []
    for name, digest in [('fixture.json', record['fixture']), ('clipboard', record['clipboard']),
                         *((name, record['inputs'][path]) for name, path in OBSERVERS.items())]:
        verify_files.append(f'echo "{digest}  $HOME/.preview-local/{name}" | sha256sum -c -')
    guest.check('\n'.join(verify_files), 'NEKO_PREVIEW_TOOLS_' + stage.upper())
    events = local.collect(guest, stage, previews, packaged=True)
    record['events'].extend(events)
    for name in events[0]['previews']:
        record['captures'][name] = vm.sha256_file(previews / f'arch-preview-local-{name}.png')


def verify(record, root=vm.ROOT, *, current=False):
    require(set(record) == {'inputs', 'build', 'binaries', 'events', 'captures', 'fixture', 'clipboard'},
            'Incomplete local preview')
    provenance = record['build']
    pinned = local.pinned_inputs(root, provenance['controller'])
    reference = dict(fixture=pinned['fixture'], build=provenance)
    require(pinned['pinned_at'] == provenance['pinned_at'] and pinned['fixture']['binaries'] == record['binaries']
            and record['fixture'] == build.sha(build.encode(reference))
            and provenance['msi_source'] == record['inputs']['compat/windows/probes/local/notebook.wxs']
            and set(provenance['installers']) == {'x86', 'x64'}
            and len(set(provenance['installers'].values())) == 2, 'Different Windows kit or installation source')
    require(set(record['inputs']) == set(SCENARIO) and set(record['captures']) == set(SHOTS)
            and len(set(record['captures'].values())) == len(SHOTS)
            and all(vm.valid_digest(h) for h in [record['clipboard'], *record['inputs'].values(),
                                                 *provenance['installers'].values(), *record['captures'].values()]),
            'Missing observer checksums')
    if current:
        require(record['inputs'] == sources(root) and pinned == local.approved(root), 'Local test sources changed')
    local.verify_events(record, packaged=True)
    return dict(edits=sum(len(row['edits']) for row in record['events']),
                checks=sum(len(row['checks']) for row in record['events']),
                refusals=sum(len(row['refusals']) for row in record['events']))
