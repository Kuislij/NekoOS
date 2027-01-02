"""Disposable KVM desktop on a private X server with an explicit VirGL backend."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import time
import uuid

import arch_graphics_test as ui
import arch_render_test as render
from arch_report import replay, require, same, verify_blob
import arch_update as update
import arch_video_test as video
import arch_vm as vm
import arch_wsl_display as display
import arch_wsl_report as wsl

ROOT = vm.ROOT
HOST = ('qemu-system-x86', 'qemu-system-gui', 'libvirglrenderer1', 'libgl1-mesa-dri',
        'libsdl2-2.0-0', 'xvfb', 'bubblewrap')
TOOLS = ('qemu-system-x86_64', 'qemu-img', 'Xvfb', 'bwrap', 'xauth')
SOURCES = tuple(dict.fromkeys((*render.report.SOURCES, 'tools/arch_virgl.py',
                               'tools/arch_wsl_display.py', 'tools/arch_wsl_report.py',
                               'tools/arch_video_test.py', 'tools/arch_video_report.py',
                               'tools/arch_gpu_report.py', 'tools/windows_wind_pixels.py',
                               'tools/arch_report.py', 'scripts/arch.sh')))
PROFILE = dict(machine='q35', display='sdl,gl=on', device='virtio-vga-gl', accelerator='kvm',
               memory_mb=2048, vcpus=2, screen=list(display.SIZE), network=False, physical_linux=False,
               host_desktop=False, audio='none')


def template_root(*, games):
    require(type(games) is bool, 'Select one system profile')
    return ROOT / 'build/arch' / ('games/rootfs' if games else 'rootfs')


def preflight(*, games=False):
    require(sys.platform == 'linux' and os.geteuid() and os.uname().machine == 'x86_64'
            and 'microsoft-standard-WSL2' in os.uname().release and ROOT.resolve() == ROOT
            and not str(ROOT).startswith('/mnt/'), 'Run as a user on WSL2 Linux storage')
    for device in ('/dev/kvm', '/dev/dxg'):
        require(stat.S_ISCHR(os.stat(device, follow_symlinks=False).st_mode)
                and os.access(device, os.R_OK | os.W_OK), 'Need access to ' + device)
    folder = vm.safe_directory(ROOT / 'build/arch')
    root = vm.safe_directory(template_root(games=games))
    require(root.stat().st_uid == 0 and not root.stat().st_mode & 0o022, 'Expected a system template')
    require(shutil.disk_usage(folder).free >= 4 * 1024**3, 'Need 4 GiB under build/arch')
    return folder, root


def host():
    versions = sp.check_output(['dpkg-query', '-W', '-f=${Package} ${Version}\n', *HOST],
                               text=True, timeout=10)
    packages = dict(line.split() for line in versions.splitlines())
    require(set(packages) == set(HOST), 'Unknown QEMU or Mesa package')
    tools = {}
    for name in TOOLS:
        path = shutil.which(name)
        require(path is not None and Path(path).resolve(strict=True) == Path('/usr/bin', name).resolve(strict=True),
                'Use the system ' + name)
        tools[name] = vm.sha256_file(Path(path).resolve(strict=True))
    bridge = {name: vm.sha256_file(Path('/usr/lib/wsl/lib') / name) for name in wsl.BRIDGE}
    return dict(kernel=os.uname().release, packages=packages, bridge=bridge, tools=tools)


def verify_host(record):
    require(set(record) == {'kernel', 'packages', 'bridge', 'tools'}
            and re.fullmatch(r'[0-9.]+-microsoft-standard-WSL2', record['kernel'])
            and set(record['packages']) == set(HOST)
            and all(re.fullmatch(r'[a-zA-Z0-9.:+~-]{1,80}', v) for v in record['packages'].values())
            and record['packages']['qemu-system-x86'] == record['packages']['qemu-system-gui'],
            'Unexpected WSL virtualization stack')
    ui.digests(record['bridge'], wsl.BRIDGE)
    ui.digests(record['tools'], TOOLS)


def selection(gpu):
    require(gpu in ('cpu', 'intel', 'nvidia'), 'Choose a known VirGL backend')
    env = wsl.selection(gpu)
    if gpu != 'cpu':
        # Limit the workaround to the host GL context. Never set options inside the guest.
        env['GALLIUM_THREAD'] = '0'
    return env


def private_host(screen, gpu, mounts, cwd):
    """Common isolated QEMU environment. Callers verify the precise temporary mounts."""
    env = selection(gpu)
    host_cmd = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
                '--ro-bind', '/usr', '/usr', '--ro-bind', '/etc/fonts', '/etc/fonts',
                '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib',
                '--symlink', 'usr/lib64', '/lib64', '--dev', '/dev', '--proc', '/proc',
                '--tmpfs', '/tmp', '--tmpfs', '/run', '--dev-bind', '/dev/kvm', '/dev/kvm',
                *mounts, '--chdir', cwd,
                '--clearenv', '--setenv', 'PATH', '/usr/bin', '--setenv', 'HOME', '/tmp',
                '--setenv', 'LC_ALL', 'C', '--setenv', 'SDL_VIDEODRIVER', 'x11',
                '--setenv', 'SDL_AUDIODRIVER', 'dummy', '--setenv', 'SDL_VIDEO_WINDOW_POS', '0,0',
                '--setenv', 'MESA_SHADER_CACHE_DISABLE', 'true', *screen.client()]
    if gpu != 'cpu':
        host_cmd += ['--dev-bind', '/dev/dxg', '/dev/dxg', '--setenv', 'LD_LIBRARY_PATH', '/usr/lib/wsl/lib']
    for name, value in env.items():
        host_cmd += ['--setenv', name, value]
    return host_cmd


def command(screen, gpu, disk, base, socket, token, medium=None):
    """Expose the current temporary overlay, immutable backing, and this trial's sockets only."""
    require(re.fullmatch(r'[a-f0-9]{32}', token), 'Invalid trial identifier')
    work = disk.parent
    require(work.is_relative_to(ROOT / 'build/arch') and work.resolve() == work
            and disk.name == 'test.qcow2' and socket == work / 'q.sock'
            and not os.path.lexists(socket) and base == ROOT / 'out/arch/images/system-template.img',
            'Unexpected graphics VM paths')
    vm.safe_regular(disk, writable=True)
    vm.safe_regular(base)
    host_cmd = private_host(screen, gpu, ['--bind', work, work, '--ro-bind', base, base], work)
    qemu = vm.qemu_command(disk, 'grub', headless=True, qmp_path=socket, offline=True, no_reboot=True)
    for key, value in (('-accel', 'kvm'), ('-display', 'none'), ('-smp', '2'), ('-m', '2048M'),
                       ('-nic', 'none'), ('-machine', 'q35')):
        require(qemu.count(key) == 1 and qemu[qemu.index(key)+1] == value, 'Unexpected QEMU ' + key)
    require(qemu.count('virtio-vga') == 1, 'Unexpected display device')
    qemu[qemu.index('-display') + 1] = PROFILE['display']
    qemu[qemu.index('virtio-vga')] = PROFILE['device']
    qemu += ['-no-user-config', '-smbios', 'type=1,product=NekoRenderQA,serial=' + token]
    if medium is not None:
        require(medium == work.parent / 'render.iso', 'Unexpected trial medium')
        vm.safe_regular(medium)
        qemu = render.attach_kit(qemu, medium)
        host_cmd += ['--ro-bind', medium, medium]
    return [*host_cmd, '--', *qemu]


def align(screen, work, *, games=False):
    """SDL may center its original small boot window before the guest switches modes."""
    tool = [*video.lab(template_root(games=games), work, wsl_gpu=False), *screen.client(), '--', 'xdotool']

    def run(*args):
        return sp.check_output([*tool, *args], text=True, timeout=8)

    ids = run('search', '--onlyvisible', '--name', 'QEMU').splitlines()
    require(len(ids) == 1 and ids[0].isdigit(), 'Expected one private QEMU window')
    run('windowmove', ids[0], '0', '0')
    for _ in range(20):
        time.sleep(.15)
        props = dict(line.split('=', 1) for line in run('getwindowgeometry', '--shell', ids[0]).splitlines())
        if all(props[key] == value for key, value in dict(X='0', Y='0', WIDTH='1280', HEIGHT='800').items()):
            return
    raise RuntimeError('The private monitor must show all 1280 × 800 pixels')


MONITOR = ((0, 0), (1264, 0), (0, 784), (1264, 784))


def corners(image):
    from windows_wind_pixels import ppm
    width, height, rgb = ppm(image)
    require((width, height) == display.SIZE, 'Unexpected monitor dimensions')
    return [hashlib.sha256(b''.join(
        rgb[3*(row*width+x):3*(row*width+x+16)] for row in range(y, y+16)
    )).hexdigest() for x, y in MONITOR]


def verify_screen(record):
    guest = record['guest']
    require(set(record) == {'guest', 'visible'} and same(guest, record['visible'])
            and len(guest) == 4 and len(set(guest)) > 1 and all(vm.valid_digest(h) for h in guest)
            and hashlib.sha256(bytes(768)).hexdigest() not in guest, 'Clipped, black or inconsistent desktop')


def screen_check(guest, screen):
    # A perfectly readable scene at the center does not prove that the corners made it to the monitor.
    sample = r'''desktop_environment
observed=$(python3 -IB - <<'PY'
import gi, hashlib
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk
root = Gdk.get_default_root_window()
assert (root.get_width(), root.get_height()) == (1280, 800)
for x, y in @CORNERS@:
    img = Gdk.pixbuf_get_from_window(root, x, y, 16, 16)
    assert img.get_n_channels() == 3 and img.get_rowstride() == 48
    print(hashlib.sha256(img.get_pixels()).hexdigest())
PY
)
observed=$(echo "$observed" | xargs)'''.replace('@CORNERS@', repr(MONITOR))
    for _ in range(4):
        hashes = ui.line(guest, 'NEKO_EDGES', sample).split()
        time.sleep(.15)
        result = dict(guest=hashes, visible=corners(screen.screen()))
        if hashes == result['visible']:
            break
    verify_screen(result)
    return result


def process(guest):
    """Match the visible X11 window to the loaded Mesa libraries in the test user process."""
    raw = ui.line(guest, 'NEKO_DRI', r'''desktop_environment
pid=$(xdotool getactivewindow getwindowpid)
[[ $pid =~ ^[1-9][0-9]{0,7}$ ]]
test "$(stat -c %u /proc/$pid)" = 1000
exe=$(readlink "/proc/$pid/exe")
fds=$(for file in /proc/$pid/fd/*; do readlink "$file" || :; done |
    awk '/^\/dev\/dri\/(card|renderD)[0-9]+$/' | sort -u | xargs)
links=$(for f in $fds; do readlink -f "/sys/class/drm/$(basename "$f")/device/driver"; done | sort -u | xargs)
maps=$(awk '$6 ~ /^\/usr\/lib(32)?\/lib(gallium|GLX_mesa|vulkan_lvp)/ {print $6}' /proc/$pid/maps |
    sort -u | xargs)
test "$exe" = "$(readlink "/proc/$pid/exe")"
test "$pid" = "$(xdotool getactivewindow getwindowpid)"
observed="$exe | $fds | $links | $maps"''')
    exe, nodes, drivers, libraries = raw.split(' | ')
    return dict(exe=exe, nodes=nodes.split(), drivers=drivers.split(), libraries=sorted(libraries.split()))


def verify_process(row, executable, api, bits):
    root = '/usr/lib32/' if bits == 32 else '/usr/lib/'
    names = (('libGLX_mesa.so.0.0.0', 'libgallium-26.2.3-arch1.1.so') if api == 'opengl'
             else ('libvulkan_lvp.so',))
    expected = dict(exe=executable, nodes=[], drivers=[], libraries=[root + name for name in names])
    if api == 'opengl':
        require(len(row['nodes']) == 1 and re.fullmatch('/dev/dri/card[0-9]{1,2}', row['nodes'][0]),
                'No unique VirGL card in the foreground process')
        expected.update(nodes=row['nodes'], drivers=['/sys/bus/pci/drivers/virtio-pci'])
    require(same(row, expected), 'Wrong game or probe process, DRM node, loader or bitness')


def start(work, images):
    directory = work / 'vm'
    directory.mkdir(mode=0o700)
    disk = directory / 'test.qcow2'
    vm.create_qcow(disk, images / 'system-template.img')
    return disk


@contextmanager
def boot(disk, gpu, log, timeout, sources, medium=None, *, launcher=command, selectors=selection,
         guard=render.isolated):
    """Yield after a normal desktop login. Count a boot only after clean guest and host shutdown."""
    work = disk.parent
    xm = work.parent / log.stem
    xm.mkdir(mode=0o700)
    socket = work / 'q.sock'
    token = uuid.uuid4().hex
    print('NEKO_VIRGL_BOOT', log.stem, gpu, flush=True)
    with display.private(xm) as screen:
        cmd = launcher(screen, gpu, disk, ROOT / 'out/arch/images/system-template.img', socket, token, medium)
        with vm.Guest(cmd, log, timeout=timeout) as guest:
            guest.wait_for_shell()
            guest.qmp = vm.QMP(socket)
            try:
                ui.check(guest, guard(token) + vm.DESKTOP_CHECK)
                ident = ui.line(guest, 'NEKO_ID', 'observed=$(cat /proc/sys/kernel/random/boot_id)')
                require(ui.inventory(guest)['firmware'] == 'bios', 'Wrong firmware')
                manifest = [f'{sources[ui.OVERLAY+path]}  {path}' for path in ui.GUEST]
                manifest.append(f'{wsl.PROBE}  {render.BASE}probe')
                ui.check(guest, "sha256sum -c - <<'FILES'\n" + '\n'.join(manifest) + '\nFILES')
                align(screen, work)
                record = dict(gpu=gpu, selectors=selectors(gpu), boot_id=ident,
                              edges=screen_check(guest, screen), before=ui.fingerprint(guest))
                yield guest, screen, token, record
                record['after'] = ui.fingerprint(guest)
                guest.qmp.close()
                guest.qmp = None
                before = time.monotonic_ns()
                try:
                    guest.poweroff(timeout=45)
                except RuntimeError as error:
                    if 'Power down' in guest.content() and guest.process.poll() is None:
                        raise RuntimeError(f'Guest shut down but the VirGL host did not exit. See {log}') from error
                    raise
                record.update(poweroff=True, exit_code=guest.process.returncode,
                              shutdown_ms=(time.monotonic_ns() - before) // 1_000_000)
            finally:
                if guest.qmp is not None:
                    guest.qmp.close()
                    guest.qmp = None


def verify_boot(record, gpu, ids, *, selectors=selection):
    ident = record['boot_id']
    require(record['gpu'] == gpu and same(record['selectors'], selectors(gpu))
            and re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', ident) and ident not in ids
            and record['poweroff'] is True and same(record['exit_code'], 0)
            and type(record['shutdown_ms']) is int and 0 < record['shutdown_ms'] <= 45000
            and all(vm.valid_digest(record[k]) for k in ('before', 'after')), 'No distinct, clean VM boot')
    verify_screen(record['edges'])
    ids.add(ident)


def run(args, suite, names, sources, prepare, exercise, validate, *, boot_vm=boot, profile=PROFILE):
    folder, root = preflight()
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='virgl-', dir=folder) as temp:
        output = logs / f'arch-{suite}.json'
        work = Path(temp)
        update.atomic_json(output, {'result': 'incomplete'})
        images, hashes, mode = vm.verify_images(ROOT)
        require(mode == 'grub' and hashes['packages.lock'] == wsl.video.BASE, 'Need the reviewed GRUB desktop')
        data = dict(schema=1, suite=suite, host=host(), profile=profile, images=hashes, result='incomplete',
                    sources={name: vm.sha256_file(ROOT / name) for name in sources}, boots=[])
        if suite == 'virgl':
            data['probe'] = wsl.PROBE
        medium, data['kit'] = prepare(work, root, args)
        disk = start(work, images)
        for index, gpu in enumerate(names):
            attached = medium if index == 0 else None
            log = logs / f'arch-{suite}-{gpu}.log'
            with boot_vm(disk, gpu, log, args.timeout, data['sources'], attached) as trial:
                guest, screen, token, record = trial
                record['kit'] = None
                if attached:
                    record['kit'] = vm.sha256_file(attached)
                    require(record['kit'] == data['kit']['sha256'], 'Changed package volume')
                else:
                    ui.check(guest, 'test ! -e /dev/vdb')
                exercise(guest, screen, token, record, data['kit'], work, previews)
            data['boots'].append(record)
            update.atomic_json(output, data)
        data['after'] = vm.verify_images(ROOT)[1]
        data['kit_after'] = vm.sha256_file(medium)
        require(data['host'] == host() and all(vm.sha256_file(ROOT / f) == h for f, h in data['sources'].items()),
                'QA environment changed')
        data['result'] = 'passed'
        summary = validate(data)
        update.atomic_json(output, data)
        return dict(report_sha256=vm.sha256_file(output), **summary)


def main(description, suite, names, sources, prepare, exercise, validate, *, boot_vm=boot, profile=PROFILE):
    """The verifier accepts data only. No path or command from a report enters a test VM."""
    compiler = suite in ('virgl', 'venus', 'venus-window')
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path, help='Read a saved report without launching a VM')
    mode.add_argument('--download', action='store_true', help='Fetch the signed trial packages')
    mode.add_argument('--packages', type=Path, help='Read a local offline package cache')
    if compiler:
        parser.add_argument('--toolchain32', type=Path, help='Private Ubuntu i386 compiler sysroot')
    parser.add_argument('--timeout', type=int, help='Maximum seconds per boot')
    parser.add_argument('--commit', help='Check source hashes against the full commit with --verify')
    args = parser.parse_args()

    def check_sources(data):
        for name in ui.window_inputs(data['sources'], sources):
            verify_blob(args.commit, name, data['sources'][name])

    try:
        if args.verify:
            if args.timeout is not None or getattr(args, 'toolchain32', None) is not None:
                parser.error('the offline verifier takes no compiler or VM options')
            result = replay(args.verify, validate, check_sources, args.commit is not None)
        else:
            if args.timeout is None:
                args.timeout = 600
            if args.commit is not None or not 30 <= args.timeout <= 3600:
                parser.error('use --commit only for a saved report, timeout range 30..3600 seconds')
            result = run(args, suite, names, sources, prepare, exercise, validate, boot_vm=boot_vm, profile=profile)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, sp.SubprocessError) as error:
        raise SystemExit('VirGL QA failed: ' + str(error))
    print('NEKO_' + suite.upper().replace('-', '_') + '_PASSED', json.dumps(result, sort_keys=True))
