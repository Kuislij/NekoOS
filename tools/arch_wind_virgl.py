"""Run the Windows reference scenes through WineD3D on disposable WSL/VirGL desktops."""
from pathlib import Path
import tempfile
import time

import arch_graphics_test as ui
from arch_report import require
import arch_update as update
import arch_virgl as vg
import arch_virgl_game as game
import arch_vm as vm
import arch_wind_kit as kit
import arch_wind_report as wind
import arch_wind_virgl_report as report
import arch_wind_vm as bench
import windows_wind_pixels as colors
import windows_wind_report as ref


def command(screen, gpu, disk, base, socket, token, medium):
    """Keep the original Wind guard, signed offline kit and output-only audio device."""
    require(gpu in report.GPUS and medium == disk.parent.parent.parent / 'wind.iso', 'Wrong Wind trial')
    vm.safe_regular(medium)
    cmd = vg.command(screen, gpu, disk, base, socket, token)
    arg = cmd.index('-smbios') + 1
    require(cmd[arg] == 'type=1,product=NekoRenderQA,serial=' + token, 'Unexpected test identity')
    cmd[arg] = 'type=1,product=NekoWindQA,serial=' + token
    sep = cmd.index('--')
    cmd[sep:sep] = ['--ro-bind', medium, medium]
    return bench.render.attach_kit(cmd + vm.audio_device('none'), medium)


class Monitor:
    def __init__(self, screen, gpu, previews):
        self.screen = screen.screen
        self.gpu = gpu
        self.previews = previews
        self.owners = {}
        self.png = {}

    def observed(self, guest, key, stage, raw):
        if stage in ('window', 'full', 'again', 'control'):
            self.owners[stage] = vg.process(guest)
        if stage in ('window', 'full', 'control'):
            path = self.previews / f'wind-{self.gpu}-{key}-{stage}.png'
            game.write(path, raw)
            self.png[stage] = vm.sha256_file(path)


def exercise(guest, work, screen, gpu, key, baseline, media, previews):
    monitor = Monitor(screen, gpu, previews)
    row = dict(key=key, owners=monitor.owners, png=monitor.png, control=None, runs=[])
    print('NEKO_WIND_DEVICE', gpu, key, flush=True)
    entry = bench.observe(guest, 'play-gl', key, 1)
    view = bench.observe(guest, 'active', key, 1, 'window')
    if 'early' in view:
        require(set(view) == {'early'}, 'Unexpected early exit')
        stopped = bench.observe(guest, 'interrupted', key, 1)
        require(stopped['exit'] == view['early'], 'Mismatched exit data')
        row['control'] = dict(entry=entry, stopped=stopped, view=None)
        return row

    # A failure must match the complete sRGB transfer curve in the displayed frame AND
    # a correct back buffer. Never attach a workaround to an arbitrary rendering error.
    time.sleep(.45)
    raw = monitor.screen()
    frame = colors.sample(raw, view['area'])
    original = wind.original(baseline, key, 'window')
    route = 'play-gl'
    if gpu == 'intel' and key.endswith('-9') and report.linearized(frame, original):
        monitor.observed(guest, key, 'control', raw)
        guest.qmp.key('esc')
        stopped = bench.observe(guest, 'interrupted', key, 1)
        control = dict(entry=entry, stopped=stopped, view=dict(view, screen=frame))
        report.check_control(control, gpu, key, baseline, media)
        row['control'] = control
        route = 'play-linear'
        print('NEKO_WIND_LINEAR_RETRY', gpu, key, flush=True)
        entry = bench.observe(guest, route, key, 1)
    for n in (1, 2):
        if n == 2:
            entry = bench.observe(guest, route, key, n)
        trial = bench.run_launch(guest, work, gpu, key, n, baseline, {}, monitor=monitor, started=entry)
        row['runs'].append(dict(trial=trial, graphics=bench.observe(guest, 'driver', key, n)))
    return row


def environment(guest):
    raw = ui.line(guest, 'NEKO_SYSTEM', r'''observed="$(uname -r) $(LC_ALL=C pacman -Q | sha256sum | cut -d' ' -f1)"''')
    kernel, packages = raw.split()
    return dict(kernel=kernel, packages=packages)


def close_seat(guest, token):
    """Stop only this disposable desktop before powering off. Never signal QEMU or the host display."""
    ui.check(guest, bench.guard(token) + r'''systemctl is-active --quiet lightdm.service
printf 'neko\n' | sudo -k -S -p '' /usr/bin/systemctl stop lightdm.service
sudo -k
test "$(systemctl show -p ActiveState --value lightdm.service)" = inactive
! pgrep -x Xorg >/dev/null || exit 8
test "$(ls /sys/class/net)" = lo''')


def run(args):
    folder, root = vg.preflight()
    logs = vm.safe_directory(vm.ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(vm.ROOT / 'out/previews', create=True)
    output = logs / 'arch-wind-virgl.json'
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='wind-', dir=folder) as temp:
        update.atomic_json(output, {'result': 'incomplete'})
        work = Path(temp)
        images, hashes, mode = vm.verify_images()
        require(mode == 'grub' and hashes['packages.lock'] == wind.BASE, 'Need reviewed GRUB desktop')
        baseline = wind.windows()
        sources = {path: vm.sha256_file(vm.ROOT / path) for path in report.SOURCES}
        medium, media = kit.prepare(work, root, args.guest.absolute(), args.packages.absolute(), args.download)
        wind.medium(media, sources, baseline)
        data = dict(schema=1, suite=report.SUITE, result='incomplete', host=vg.host(), profile=report.PROFILE,
                    sources=sources, images=hashes, kit=media, boots=[])
        for gpu in report.GPUS:
            with tempfile.TemporaryDirectory(prefix=gpu + '-', dir=work) as trial:
                disk = vg.start(Path(trial), images)
                log = logs / f'arch-wind-virgl-{gpu}.log'
                with vg.boot(disk, gpu, log, args.timeout, sources, medium, launcher=command,
                             guard=bench.guard) as (guest, screen, token, boot):
                    boot['kit'] = vm.sha256_file(medium)
                    require(boot['kit'] == media['sha256'], 'Changed Wind kit')
                    boot['initial_system'] = environment(guest)
                    bench.install(guest, token, media)
                    boot['system'] = environment(guest)
                    boot['installed'] = ui.fingerprint(guest)
                    boot['guest'] = bench.observe(guest, 'initialize')
                    boot['cases'] = []
                    for key in report.CASES:
                        row = exercise(guest, disk.parent, screen, gpu, key, baseline, media, previews)
                        boot['cases'].append(row)
                        report.check_case(row, gpu, key, baseline, media, boot['guest'])
                    require(environment(guest) == boot['system'], 'Changed package set or kernel')
                    close_seat(guest, token)
                    boot['seat_stopped'] = True
                data['boots'].append(boot)
                update.atomic_json(output, data)
        data.update(after=vm.verify_images()[1], kit_after=vm.sha256_file(medium))
        ref.verify_kit(args.guest.absolute())
        require(data['host'] == vg.host() and all(vm.sha256_file(vm.ROOT / p) == d for p, d in sources.items()),
                'Changed graphics suite or host')
        data['result'] = 'passed'
        summary = report.validate(data)
        update.atomic_json(output, data)
        return dict(report_sha256=vm.sha256_file(output), **summary)
