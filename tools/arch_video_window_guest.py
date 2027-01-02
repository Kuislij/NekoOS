"""Runs only in the throwaway video lab. No audio devices, accounts or network."""
from contextlib import contextmanager
import ctypes as ct
import json
from pathlib import Path
import sys
import tempfile
import time

# Also used by the verifier. Do not initialize graphics or monitoring on import.
ORDER = (('h264', 'no'), ('h264', 'auto'), ('high10', 'auto'), ('h264', 'auto'))
OUTPUTS = ('--ao=null', '--vo=x11', '--autofit=1280x720', '--geometry=1280x720+0+40',
           '--no-osc', '--osd-level=0')


@contextmanager
def primary_context():
    # Keep one idle CUDA context for the entire controlled comparison. Without
    # a client, this WSL adapter can go to sleep during the CPU controls and
    # report no utilization data. Neither create a decoder nor change persistence.
    cuda = ct.CDLL('/usr/lib/wsl/lib/libcuda.so.1')
    device = ct.c_int()
    ctx = ct.c_void_p()
    cuda.cuInit.argtypes = [ct.c_uint]
    cuda.cuDeviceGet.argtypes = [ct.POINTER(ct.c_int), ct.c_int]
    cuda.cuDevicePrimaryCtxRetain.argtypes = [ct.POINTER(ct.c_void_p), ct.c_int]
    release = cuda.cuDevicePrimaryCtxRelease_v2
    release.argtypes = [ct.c_int]
    if (cuda.cuInit(0) or cuda.cuDeviceGet(ct.byref(device), 0)
            or cuda.cuDevicePrimaryCtxRetain(ct.byref(ctx), device)):
        raise ValueError('Could not retain the monitoring context on WSL')
    try:
        yield
    finally:
        if release(device):
            raise ValueError('Failed to release the WSL monitoring context')


def movie(video, bench, clip, method):
    # The observer reads only the X server private to this experiment.
    # Absolute monotonic times never leave the temporary observation step.
    start = time.monotonic_ns()
    player = video.play(clip, bench.CANCEL, method=method, outputs=OUTPUTS, timeout=30)
    return player, start, time.monotonic_ns()


def exercise(directory, video, bench):
    versions = dict(line.split() for line in bench.command(
        'pacman', '-Q', 'ffmpeg', 'mpv', 'x264', 'x265', 'svt-av1').decode().splitlines())
    video.raw(directory, bench.CANCEL)
    hashes = {ext: video.digest(directory / ('clip.' + ext)) for ext in ('pcm', 'rgb')}
    files, clips, runs = {}, {}, []
    with primary_context(), bench.Meter(True) as meter:
        for key in ('h264', 'high10'):
            path, timing = meter.run(lambda: video.encode(directory, key, bench.CANCEL))
            files[key] = path
            clips[key] = bench.source(path, 'libx264', timing)
        for key, method in ORDER:
            print('NEKO_VIDEO_WINDOW', key, method, file=sys.stderr, flush=True)
            result, timing = meter.run(lambda: movie(video, bench, files[key], method))
            player, start, end = result
            digest = video.digest(files[key])
            bench.check(digest == clips[key]['sha256'], 'Playback changed the clip')
            runs.append(dict(clip=key, sha256=digest, method=method, player=player, cost=timing,
                             interval=[start, end]))
    return dict(versions=versions, sources=hashes, device=meter.device, clips=clips, runs=runs)


if __name__ == '__main__':
    sys.path.insert(0, '/run')
    import arch_video_bench as bench
    sys.path.insert(0, bench.PROGRAM)
    import video
    with tempfile.TemporaryDirectory(prefix='video-window-', dir='/tmp') as tmp:
        report = exercise(Path(tmp), video, bench)
        print(json.dumps(report, allow_nan=False, separators=(',', ':')))
