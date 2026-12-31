#!/usr/bin/env python3
"""Measure a Vulkan scene on DZN and lavapipe in a read-only NekoOS template on WSL2."""
import argparse
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_audit as audit
import arch_render_kit as kit
from arch_report import replay, require
import arch_snapshot as snapshot
import arch_update as update
import arch_video_test as video
import arch_vm as vm
import arch_wsl_display as display
import arch_wsl_frames as lab
import arch_wsl_vulkan_report as report

FILES = {
    'xcb-util-keysyms': ('usr/lib/libxcb-keysyms.so.1.0.0',),
    'vulkan-mesa-implicit-layers': ('usr/lib/libVkLayer_MESA_device_select.so',
                                    'usr/share/vulkan/implicit_layer.d/VkLayer_MESA_device_select.json'),
    'vulkan-dzn': ('usr/lib/libvulkan_dzn.so', 'usr/lib/libspirv_to_dxil.so', 'usr/share/vulkan/icd.d/dzn_icd.json'),
    'vulkan-swrast': ('usr/lib/libvulkan_lvp.so', 'usr/share/vulkan/icd.d/lvp_icd.json'),
    'vulkan-tools': ('usr/bin/vulkaninfo',),
}


def packages(root, folder, cache):
    config, repos = audit.pins(root)
    stamp = config['REPOSITORY_SNAPSHOT']
    mirrors = [config['PRIMARY'], config['SECONDARY']]
    lines = audit.sandbox(root, folder, 'pacman', '-Sp', '--noconfirm', '--needed', '--print-format', audit.FORMAT,
                          'vulkan-dzn', 'vulkan-swrast', 'vulkan-tools')
    rows = kit.package_rows(lines.decode(), 32 * 1024**2)
    require(set(rows) == set(FILES), 'Unexpected Vulkan runtime dependencies')
    for name, (entry, signature) in rows.items():
        urls = snapshot.package_routes(mirrors, stamp, entry['repo'], name, entry['filename'])
        kit.stage(folder / name, urls, entry['sha256'], entry['download'],
                  kit.cached_archive(cache, name, entry['filename']))
        members = audit.inspect(root, folder, name, entry, signature)
        require(set(FILES[name]) <= members, 'Missing Vulkan files')
    plan = dict(snapshot=stamp, repos=repos, packages={k: v[0] for k, v in rows.items()})
    report.check_plan(plan)
    return plan


def stage(root, folder, layer):
    """No package scripts, extraction paths or changes to the existing loader configuration."""
    for name, paths in FILES.items():
        for rel in paths:
            require(not os.path.lexists(root / rel), 'Refusing to shadow ' + rel)
            dest = layer / rel
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            data = audit.sandbox(root, folder, 'bsdtar', '-xOf', name, rel)
            require(0 < len(data) < 16 * 1024**2, 'Unexpected file size')
            with dest.open('xb') as f:
                f.write(data)
            if rel == 'usr/bin/vulkaninfo':
                dest.chmod(0o755)
    link = 'usr/lib/libxcb-keysyms.so.1'
    require(not os.path.lexists(root / link), 'Unexpected xcb keysyms in template')
    (layer / link).symlink_to('libxcb-keysyms.so.1.0.0')


def inspect(base, key):
    command = list(base)
    for k, v in report.selection(key).items():
        command.extend(['--setenv', k, v])
    p = sp.run([*command, '--', 'vulkaninfo'], stdin=sp.DEVNULL, capture_output=True, timeout=40, check=True)
    return report.inventory(p.stdout, p.stderr)


def run(cache):
    folder, root, logs, previews = lab.preflight()
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='wsl-vk-', dir=folder) as temp:
        data = lab.snapshot(folder, root, suite=report.SUITE, sources=report.SOURCES)
        work = Path(temp)
        archives = work / 'packages'
        archives.mkdir(mode=0o700)
        plan = packages(root, archives, cache)
        base = video.lab(root, work, wsl_gpu=True)
        stage(root, archives, work / 'mounts')
        with display.private(work) as screen:
            access = screen.client()
            controls = [*video.lab(root, work, wsl_gpu=False), *access]
            base += ['--perms', '0700', '--dir', '/run/xdg', '--setenv', 'XDG_RUNTIME_DIR', '/run/xdg',
                     '--setenv', 'SDL_VIDEODRIVER', 'x11', '--setenv', 'MESA_SHADER_CACHE_DISABLE', 'true', *access]
            inventory = {key: inspect(base, key) for key in report.PROFILES}
            report.check_inventory(inventory)
            runs = []
            for index, name in enumerate(report.RUNS):
                selectors = report.selection(name)
                key = 'keyboard' if index % 2 == 0 else 'pointer'
                traced = index < len(report.PROFILES)
                raw, activity, capture, frame = lab.interactive(screen, base, controls, 'vulkan', selectors, key, traced)
                if index == 0:
                    with (work / 'wsl-vulkan.png').open('xb') as f:
                        f.write(lab.png(frame))
                runs.append(dict(request=name, selectors=selectors, display=capture, raw=raw, post_input=activity))
                print('NEKO_WSL_VK', index + 1, name, key, activity if traced else 'untraced', flush=True)
        require(lab.snapshot(folder, root, suite=report.SUITE, sources=report.SOURCES) == data,
                'Sources, tools or runtime changed during measurement')
        data.update(overlay=plan, inventory=inventory, runs=runs)
        summary = report.validate(data)
        target = previews / 'wsl-vulkan.png'
        if os.path.lexists(target):
            vm.safe_regular(target, writable=True)
        os.replace(work / target.name, target)
        output = logs / 'arch-wsl-vulkan.json'
        update.atomic_json(output, data)
        return dict(report_sha256=vm.sha256_file(output), **summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path, help='Read a report offline')
    mode.add_argument('--packages', type=Path, help='Use a directory containing packages/ instead of downloading')
    mode.add_argument('--download', action='store_true', help='Fetch the five signed Arch packages')
    parser.add_argument('--commit', help='Check Git inputs in a saved measurement')
    args = parser.parse_args()
    if args.verify:
        result = replay(args.verify, report.validate, lambda d: report.source_check(d, args.commit),
                        args.commit is not None)
    else:
        if args.commit is not None:
            parser.error('--commit only applies to --verify')
        cache = vm.safe_directory(args.packages.absolute()) if args.packages else None
        result = run(cache)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, sp.SubprocessError) as error:
        sys.exit(f'NEKO_WSL_VK_FAILED: {error}')
