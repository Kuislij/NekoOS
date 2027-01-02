#!/usr/bin/env python3
"""Exercise real Vulkan windows over an isolated, single-queue Venus and DZN connection in WSL2."""
import base64
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_input as controls
import arch_render_kit as extension
import arch_render_test as render
from arch_report import require
import arch_venus as upstream
import arch_venus_build as build
import arch_venus_kit as kit
import arch_venus_window_report as report
import arch_virgl as vg
import arch_vm as vm
import arch_wsl_frames as lab
from windows_wind_pixels import png, ppm


def prepare(work, root, args, kind):
    source, output, root, cache = extension.directories(work, root, args.packages)
    names, count, size, digest = report.KITS[kind]

    def parse(lines):
        rows = extension.package_rows(lines, 100*1024**2)
        require(set(names) <= rows.keys() and len(rows) == count
                and sum(item['download'] for item, _ in rows.values()) == size, 'Unexpected guest packages')
        return rows

    def check(plan):
        require(kit.digest(plan) == digest, 'Unexpected Arch versions or signing keys')

    plan = extension.multilib_packages(root, source, cache, names, parse, check)
    helper = None
    if kind == 'window':
        helper = extension.compile_helper(output, args.toolchain32)
        require(helper == report.HELPER, 'Unexpected i686 Vulkan probe')
    medium, info = extension.pack(work, source, output, plan)

    signed = work / 'bridge-packages'
    signed.mkdir(mode=0o700)
    bridge = kit.dzn.packages(root, signed, cache)
    kit.dzn.stage(root, signed, work / 'driver')
    build.build(work, cache / 'ubuntu' if cache else None)
    data = dict(sha256=vm.sha256_file(medium), size=info.st_size, plan=plan, helper=helper,
                bridge=bridge, build=build.BUILD)
    report.check_kit(data, kind)
    return medium, data


def command(screen, mode, disk, base, socket, token, medium, *, observer, tracer):
    cmd = upstream.command(screen, 'dzn', disk, base, socket, token, medium, observer=observer, tracer=tracer)
    server = disk.parent.parent / 'virgl_render_server'
    build.verify(server)
    opts = ['--ro-bind', str(server), str(upstream.SERVER)]
    if mode != 'disabled':
        opts.extend(['--setenv', 'NEKO_VKR_STAGING', report.backend(mode)['NEKO_VKR_STAGING']])
    index = cmd.index('--')
    cmd[index:index] = opts
    return cmd


TOTALS = re.compile(rb'virgl_render_server\[\d+\]: vkr: NEKO stage (roundtrip|selective) gpu=([0-9a-f]{4}:[0-9a-f]{4})'
                    rb' submits=(\d+) up=(\d+) down=(\d+) skip=(\d+) up_ns=(\d+) down_ns=(\d+)')


def totals(raw):
    keys = ('submits', 'up', 'down', 'skip', 'up_ns', 'down_ns')
    return [dict(mode=mode.decode(), gpu=gpu.decode(), **dict(zip(keys, map(int, fields), strict=True)))
            for mode, gpu, *fields in TOTALS.findall(raw)]


@contextmanager
def boot(disk, mode, log, timeout, sources, medium):
    path = shutil.which('strace')
    require(path is not None, 'Need strace in PATH to observe the test renderer')
    tracer = Path(path).resolve(strict=True)
    server = disk.parent.parent / 'virgl_render_server'

    def tools():
        build.verify(server)
        return dict(upstream.tools(tracer), server=vm.sha256_file(server))

    before = tools()
    with tempfile.TemporaryDirectory(prefix='neko-venus-window-', dir='/dev/shm') as tmp:
        observer = Path(tmp)

        def launch(*args):
            return command(*args, observer=observer, tracer=tracer)

        with vg.boot(disk, mode, log, timeout, sources, medium, launcher=launch,
                     selectors=report.backend) as (guest, screen, token, record):
            record['tools'] = before
            yield guest, (screen, observer / 'log', log), token, record
        require(before == tools(), 'Renderer or tracer changed')
        measured = totals(log.read_bytes())
        if mode == 'disabled':
            require(not measured, 'Unexpected staging in the control')
        else:
            require(len(measured) == len(record['runs']), 'Missing per-device copy totals')
            for item, info in zip(record['runs'], measured, strict=True):
                item['transport'] = info


def counters(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
        info = os.fstat(f.fileno())
        require(os.path.samestat(info, vm.safe_regular(path, writable=True)) and info.st_size <= 24*1024**2,
                'Unexpected trace file')
        raw = f.read(info.st_size)
    return lab.counters(re.sub(rb'^\d+ +', b'', raw, flags=re.M))


def delta(start, end):
    return {name: end[name] - n for name, n in start.items()}


def capture(previews, raw):
    data = png(raw)
    digest = hashlib.sha256(data).hexdigest()
    path = previews / f'venus-{digest}.png'
    if not os.path.lexists(path):
        with path.open('xb') as f:
            f.write(data)
    require(vm.safe_regular(path).st_size == len(data) and vm.sha256_file(path) == digest, 'Changed capture')
    return digest


def start(guest, item, kind, mode, marker):
    env = ' '.join(k + '=' + shlex.quote(v) for k, v in item['env'].items())
    program = report.executable(kind, item['bits'])
    if kind == 'cube':
        args = f'--wsi xcb --width 448 --height 400 --c {report.CUBE_FRAMES}'
    else:
        args = '--render vulkan ' + ('--auto' if mode == 'disabled' else '--interactive')
    script = r'''ulimit -c 0
test "$(id -u)" = 1000 && test "$(ls /sys/class/net)" = lo
dir="$XDG_RUNTIME_DIR/@MARK@"
mkdir -m 700 "$dir"
nohup bash -c 'status=0
timeout --foreground -k 2 120 @PROGRAM@ @ARGUMENTS@ > "$1/out" @ERRORS@ || status=$?
printf "%d\n" "$status" > "$1/end"' -- "$dir" </dev/null >/dev/null 2>&1 &'''
    # Vulkan-Tools prints its selected GPU on stderr. The SDL probe uses stdout.
    script = script.replace('@ERRORS@', '2>&1' if kind == 'cube' else '2>"$1/log"')
    ui.check(guest, 'desktop_environment\nexport LC_ALL=C ' + env + '\n' +
             script.replace('@MARK@', marker).replace('@PROGRAM@', program).replace('@ARGUMENTS@', args))


def finish(guest, marker):
    raw = ui.line(guest, 'NEKO_VENUS_EXIT', r'''desktop_environment
dir="$XDG_RUNTIME_DIR/@MARK@"
for i in {1..500}; do
    if [[ -s "$dir/end" ]]; then break; fi
    sleep .25
done
test -s "$dir/end" && test "$(stat -c %s "$dir/out")" -le 4096
observed=$({ cat "$dir/end"; cat "$dir/out"; } | base64 -w0)'''.replace('@MARK@', marker))
    code, text = base64.b64decode(raw, validate=True).decode('ascii').split('\n', 1)
    return int(code), text


def process(guest, kind, bits):
    # XCB vkcube has no WM_PID on this X server. Match the owner supplied by XRes.
    identify = (r'''test "$(xdotool getwindowname "$win")" = 'Vkcube X11'
test "$(pgrep -u 1000 -x vkcube)" = "$pid"''' if kind == 'cube'
                else 'test "$(xdotool getwindowpid "$win")" = "$pid"')
    line = ui.line(guest, 'NEKO_VENUS_PID', r'''desktop_environment
win=$(xdotool getactivewindow)
# Query the local X server for the process owning this resource, even without WM_PID.
pid=$(python3 -IB - "$win" <<'PY'
import ctypes as c
import sys
class Spec(c.Structure):
    _fields_ = [('client', c.c_ulong), ('mask', c.c_uint)]
x, res = c.CDLL('libX11.so.6'), c.CDLL('libXRes.so.1')
ptr = c.c_void_p
x.XOpenDisplay.argtypes = [c.c_char_p]
x.XOpenDisplay.restype = ptr
x.XCloseDisplay.argtypes = [ptr]
res.XResQueryClientIds.argtypes = [ptr, c.c_long, c.POINTER(Spec), c.POINTER(c.c_long), c.POINTER(ptr)]
res.XResGetClientPid.argtypes = [ptr]
res.XResClientIdsDestroy.argtypes = [c.c_long, ptr]
res.XResClientIdsDestroy.restype = None
display = x.XOpenDisplay(None)
assert display
count, ids = c.c_long(), ptr()
try:
    spec = Spec(int(sys.argv[1]), 2)
    res.XResQueryClientIds(display, 1, c.byref(spec), c.byref(count), c.byref(ids))
    assert ids and count.value == 1
    print(res.XResGetClientPid(ids))
finally:
    if ids:
        res.XResClientIdsDestroy(count, ids)
    x.XCloseDisplay(display)
PY
)
[[ "$pid" =~ ^[1-9][0-9]{0,7}$ ]]
@IDENTIFY@
uid=$(stat -c %u "/proc/$pid")
exe=$(readlink "/proc/$pid/exe")
fds=$(for file in /proc/$pid/fd/*; do readlink "$file" || :; done |
    awk '/^\/dev\/dri\/(card|renderD)[0-9]+$/' | sort -u | xargs)
[[ "$fds" =~ ^/dev/dri/renderD[0-9]+$ ]]
driver=$(readlink -f "/sys/class/drm/$(basename "$fds")/device/driver")
maps=$(awk '$6 ~ /^\/usr\/lib(32)?\/libvulkan/ {print $6}' "/proc/$pid/maps" |sort -u|xargs)
rect=$(xdotool getwindowgeometry --shell "$win" | awk -F= '/^(X|Y|WIDTH|HEIGHT)=/{print $2}' | xargs)
test "$exe" = "$(readlink "/proc/$pid/exe")" && test "$win" = "$(xdotool getactivewindow)"
observed="$exe $uid $fds $driver $rect $maps"'''.replace('@IDENTIFY@', identify))
    exe, uid, node, driver, x, y, w, h, *libraries = line.split()
    info = dict(exe=exe, uid=int(uid), owner='XRes', render=node, driver=driver, x=int(x), y=int(y),
                width=int(w), height=int(h), libraries=libraries)
    report.process(info, kind, bits)
    return info


def ready(screen, kind):
    for _ in range(120):
        shot = screen.screen()
        if kind == 'window':
            if render.frame(shot):
                return shot
        else:
            width, height, rgb = ppm(shot)
            require((width, height) == (1280, 800), 'Unexpected viewport')
            # Only a readiness hint. The final samples must be inside the real client rectangle.
            if rgb.count(b'\x33\x33\x33' * 180) > 40:
                return shot
        time.sleep(.15)
    raise RuntimeError('No visible Vulkan scene')


def turn(screen, info, previews):
    frames = []
    for _ in range(3):
        w, h, rgb = ppm(shot := screen.screen())
        require((w, h) == (1280, 800), 'Screen size changed')
        grid = report.cube_grid(rgb, info['x'], info['y'])
        report.cube_sample(grid)
        frames.append(dict(grid=grid, sha256=capture(previews, shot)))
        time.sleep(.37)
    return frames


def interact(guest, shot, info, bits, previews):
    area, x, y = render.frame(shot)
    require(area == (1280, 800) and (info['x'], info['y']) == (x, y), 'Active window differs from visible scene')
    image = capture(previews, shot)
    if bits == 32:
        guest.qmp.key('spc')
    else:
        controls.pointer(guest.qmp, area, x+145, y+168)
        controls.click(guest.qmp)
    return dict(sha256=image, points=len(render.POINTS))


def run_one(guest, views, target, bits, kind, mode, previews):
    screen, trace, log = views
    item = dict(target=target, bits=bits, env=report.selection(target))
    marker = 'vws-' + uuid.uuid4().hex
    print('NEKO_VENUS_BEGIN', mode, target, bits, flush=True)
    offset = log.stat().st_size
    if mode != 'disabled':
        first = counters(trace) if trace.exists() else dict(submit=0, hardware_queue=0)
        time.sleep(.32)
        idle = counters(trace) if trace.exists() else first
    start(guest, item, kind, mode, marker)
    if mode == 'disabled':
        code, error = finish(guest, marker)
        with log.open('rb') as f:
            f.seek(offset)
            failures = f.read().count(b'vkr: NEKO forced-export result=-2')
        item.update(exit=code, error=error.rstrip('\n'), allocation_failures=failures)
        report.check_run(item, kind, target, bits, mode)
        print('NEKO_VENUS_CONTROL', target, failures, flush=True)
        return item

    shot = ready(screen, kind)
    info = process(guest, kind, bits)
    active = counters(trace)
    if kind == 'cube':
        display = turn(screen, info, previews)
    else:
        time.sleep(.32)
        # Exclude shader compilation, setup and initial window presentation from the active interval.
        paused = counters(trace)
        require(paused == active, 'Unexpected DZN work while waiting for input')
        display = interact(guest, shot, info, bits, previews)
    code, text = finish(guest, marker)
    end = counters(trace)
    time.sleep(.32)
    stopped = counters(trace)
    controls.pointer(guest.qmp, (1280, 800), 12, 72)
    activity = [delta(first, idle), delta(active, end), delta(end, stopped)]
    if kind == 'cube':
        require(text.strip() == report.cube_device(target), 'Unexpected vkcube device output')
    item.update(exit=code, process=info, output=text.strip() if kind == 'cube' else text,
                display=display, activity=activity)
    count = report.submissions(activity, target, kind == 'cube')
    if kind == 'window':
        row = report.scene(text, target, bits)
        print('NEKO_VENUS_VISIBLE', target, bits, count, round(120e9 / row['wall_ns'], 2), flush=True)
    else:
        print('NEKO_VENUS_CUBE', target, count, flush=True)
    return item


def exercise(guest, views, token, record, medium, work, previews, kind):
    if record['kit']:
        if kind == 'window':
            render.install(guest, medium, token)
        else:
            render.install_packages(guest, medium, token, report.KITS[kind][1])
    mode = record['gpu']
    record['runs'] = [run_one(guest, views, target, bits, kind, mode, previews)
                      for target, bits in report.matrix(kind, mode)]


if __name__ == '__main__':
    from functools import partial
    if len(sys.argv) < 2 or sys.argv[1] not in report.MODES:
        raise SystemExit('Specify window or cube via bash os arch test-render')
    kind = sys.argv.pop(1)
    vg.main(__doc__, 'venus-' + kind, report.MODES[kind], report.SOURCES,
            partial(prepare, kind=kind), partial(exercise, kind=kind), partial(report.validate, kind=kind),
            boot_vm=boot, profile=report.PROFILE)
