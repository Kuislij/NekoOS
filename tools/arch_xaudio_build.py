"""Build the two XAudio2 2.8 DLLs for a disposable Wine trial. No system installation."""
import argparse
import json
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_harbor_build as wine

PATCH = 'compat/windows/media/0003-xaudio-mastering-voice.patch'
SHA = '64db40601a38f8e06b6854c108716ee2168ba0e1c0544bde3549e06fef40a5f0'
PARTS = ('i386-windows/xaudio2_8.dll', 'x86_64-windows/xaudio2_8.dll')
PAIR = wine.Pair('xaudio', PARTS, {'patch': (PATCH, SHA)}, {
    'control': {
        PARTS[0]: 'e293f4aed315407162d56267220430d797bbca17da17ef5b0b4791d3a1b1dce7',
        PARTS[1]: '93a2cfa80088ccf9328dbb4dd217507d87dab1cd07396fcfde389f1465e9f5d3',
    },
    'neko': {
        PARTS[0]: '4c11709e02949ffd7d5f7dc617231cc82ebbafc1bdea6ee372b0f624ab053d78',
        PARTS[1]: '17b76bd705cb6f17f1345a77d4c21a672be1ce8c93277c1591e44ea094013579',
    },
})


SOURCE = 'compat/windows/probes/xaudio/output.c'
SOURCE_SHA = '1bce561e6abd2ba0d3b88a2e018df0e06c274161868cae98822cdecaafdba5f9'
PROBES = {
    'x64': '4bb40fb6071487f4a1b7800872d26f634a29097d494835756aadd2e5f75dad63',
    'x86': '8b81a9486731ba1ec7b915ca9a467e30f8d54e43aa393008b74c90a13c6af177',
}


def verify_probes(folder):
    base = wine.vm.safe_directory(folder)
    for name, sha in PROBES.items():
        wine.snapshot.verify_file(base / (name + '.exe'), sha, 65536)


def build_probes(dest, cache, download):
    import os
    import shutil
    import tempfile

    vm = wine.vm
    folder = vm.safe_directory(dest.absolute().parent)
    cache = vm.safe_directory(cache)
    dest = folder / dest.name
    wine.require(sys.platform == 'linux' and os.geteuid() and cache.stat().st_uid == os.getuid()
                 and not cache.stat().st_mode & 0o077 and not os.path.lexists(dest)
                 and all(p.resolve() == p and not str(p).startswith('/mnt/')
                         for p in (vm.ROOT, folder, cache)), 'Need private Linux storage and new output')
    arch = vm.safe_directory(vm.ROOT / 'build/arch')
    root = vm.safe_directory(arch / 'rootfs')
    logs = vm.safe_directory(vm.ROOT / 'build/logs', create=True)
    with vm.file_lock(arch / '.test.lock'), vm.file_lock(arch / '.build.lock', shared=True), \
            vm.open_guarded_log(logs / 'arch-xaudio-probe.log') as log, \
            tempfile.TemporaryDirectory(prefix='.xaudio-', dir=folder) as temp:
        work = Path(temp)
        packages, _ = wine.compiler(root, work, cache, download)
        cc = work / 'cc'
        cc.mkdir()
        wine.extract_compiler(root, cc, packages, log)
        source = work / 'output.c'
        shutil.copyfile(vm.ROOT / SOURCE, source, follow_symlinks=False)
        wine.snapshot.verify_file(source, SOURCE_SHA, 65536)
        out = work / 'bin'
        out.mkdir(mode=0o700)
        mounts = [(cc, '/cc', False), (source, '/output.c', False), (out, '/out', True)]
        for tag, arch in (('x64', 'x86_64'), ('x86', 'i686')):
            wine.run_box(root, mounts, '/out', arch + '-w64-mingw32-gcc', '-std=c11', '-O2',
                         '-Wall', '-Wextra', '-Werror', '-s', '-Wl,--no-insert-timestamp',
                         '/output.c', '-lxaudio2_8', '-lole32', '-o', tag + '.exe', log=log)
        verify_probes(out)
        wine.require(not os.path.lexists(dest), 'Output already exists')
        out.rename(dest)
    return PROBES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--build', type=Path, help='new private directory on the Linux filesystem')
    mode.add_argument('--probes', type=Path, help='new directory for two silent Windows tests')
    mode.add_argument('--verify', type=Path, help='already built directory')
    parser.add_argument('--cache', type=Path, default=wine.vm.ROOT / 'build/harbor-cache')
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    if args.probes:
        result = build_probes(args.probes, args.cache.absolute(), args.download)
    elif args.verify:
        if args.download:
            parser.error('--verify is offline')
        result = wine.published(args.verify.absolute(), pair=PAIR)['modules']
    else:
        result = wine.publish(args.build, args.cache.absolute(), args.download, pair=PAIR)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
