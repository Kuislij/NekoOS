"""Run in the read-only NekoOS userspace with a private /tmp, never in the user's session."""
from array import array
import hashlib
import json
from pathlib import Path
import re
import resource
import subprocess as sp
import sys
import tempfile
import threading
import time

SMI = '/usr/lib/wsl/lib/nvidia-smi'
PROGRAM = '/usr/local/lib/nekoos/graphics'
CANCEL = threading.Event()
FF = ['ffmpeg', '-v', 'warning', '-nostdin', '-xerror', '-threads', '2', '-filter_threads', '1']
HW = ('h264', 'hevc', 'av1')
PIXELS = {'h264': 'nv12', 'hevc': 'p010le', 'av1': 'nv12', 'high10': 'p010le'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args, refusal=None, timeout=100):
    run = sp.run(args, stdin=sp.DEVNULL, capture_output=True, timeout=timeout)
    if refusal:
        # FFmpeg emits the specific NVENC capability failure at warning
        # level, then reports only a generic device error at error level.
        check(run.returncode > 0 and not run.stdout and refusal.encode() in run.stderr,
              'Expected the codec to refuse this specific profile')
        return refusal
    check(not run.returncode, f'{args[0]} failed: {run.stderr[-480:].decode(errors="replace")}')
    return run.stdout


def sensor(field, factor, limit):
    # Some WSL drivers report intermittent "Unknown Error" readings.
    # An unavailable sensor must never become a measurement of zero.
    if not re.fullmatch(r'[0-9]{1,4}(?:\.[0-9]{1,6})?', field.strip()):
        return None
    value = float(field)
    return round(value * factor) if 0 <= value <= limit else None


def parse_sample(line):
    fields = line.rstrip().split(',')
    if len(fields) != 4:
        return None
    return [sensor(f, factor, limit) for f, factor, limit in
            zip(fields, (1, 1, 1000, 1000), (100, 100, 1000, 150))]


class Meter:
    """One long-lived sensor process, never reaped in the measured interval."""
    def __init__(self, hardware):
        self.hardware = hardware
        self.device = None
        self.samples = []
        self.ready = threading.Event()

    def __enter__(self):
        if not self.hardware:
            return self
        info = command(SMI, '--query-gpu=name,driver_version,pci.device_id',
                       '--format=csv,noheader,nounits', timeout=15).decode().strip()
        fields = [part.strip() for part in info.split(',')]
        check(len(fields) == 3 and fields[0] == 'NVIDIA GeForce RTX 3050 Laptop GPU'
              and fields[2].lower() == '0x25a210de', 'Expected the reviewed RTX 3050 Laptop device')
        self.device = dict(name=fields[0], driver=fields[1], pci=fields[2].lower())
        self.reader = sp.Popen(['stdbuf', '-oL', SMI,
                                '--query-gpu=utilization.encoder,utilization.decoder,power.draw,temperature.gpu',
                                '--format=csv,noheader,nounits', '-lms', '200'], text=True, bufsize=1,
                               stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
        self.thread = threading.Thread(target=self.observe, daemon=True)
        self.thread.start()
        if not self.ready.wait(15):
            self.__exit__()
            raise ValueError('No video engine samples')
        return self

    def observe(self):
        for line in self.reader.stdout:
            values = parse_sample(line)
            if values is not None:
                self.samples.append((time.monotonic_ns(), values))
                if None not in values[:2]:
                    self.ready.set()

    def __exit__(self, *_):
        if self.hardware:
            self.reader.terminate()
            try:
                self.reader.wait(timeout=4)
            except sp.TimeoutExpired:
                self.reader.kill()
                self.reader.wait()
            self.thread.join(timeout=3)
            self.reader.stdout.close()

    def run(self, action):
        if self.hardware:
            check(self.reader.poll() is None, 'GPU monitoring stopped')
            time.sleep(.65)
            check(not any((row[3] or 0) >= 85000 for _, row in self.samples[-3:]),
                  'Paused GPU trial due to current temperature')
        initial = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.monotonic_ns()
        value = action()
        end = time.monotonic_ns()
        final = resource.getrusage(resource.RUSAGE_CHILDREN)
        readings = [[(stamp - start) // 1000000, *values] for stamp, values in self.samples[:]
                    if start <= stamp <= end]
        return value, dict(wall_us=(end - start) // 1000,
                           cpu_us=round(1e6 * ((final.ru_utime - initial.ru_utime)
                                                + (final.ru_stime - initial.ru_stime))),
                           samples=readings)


def inspect_clip(path):
    fields = ('stream=codec_name,profile,width,height,sample_aspect_ratio,pix_fmt,color_space,'
              'r_frame_rate,start_time,duration,nb_frames,channels,sample_rate')
    rows = json.loads(command('ffprobe', '-v', 'error', '-show_entries', fields, '-of', 'json', path))['streams']
    check(len(rows) == 2, 'Expected one video and one audio track')
    return rows


def read_codes(path):
    rgb = command(*FF, '-i', path, '-an', '-vf', 'scale=320:180:flags=neighbor,format=rgb24',
                  '-threads:v', '1', '-fps_mode', 'passthrough', '-f', 'rawvideo', '-')
    check(len(rgb) == 240 * 320 * 180 * 3, 'Unexpected number of RGB frames')
    codes, lamp = [], []
    for pos in range(240):
        base = pos * 320 * 180 * 3
        value = sum((rgb[base + (173 * 320 + 15 + i * 8) * 3] > 170) << i for i in range(8))
        codes.append(value)
        if rgb[base + (48 * 320 + 244) * 3 + 1] > 200:
            lamp.append(pos)
    check(codes == list(range(240)), f'Unreadable frame counter in {path.name}')
    return bytes(codes).hex(), lamp


def read_pulses(path):
    pcm = array('h', command(*FF, '-i', path, '-vn', '-ac', '2', '-ar', '48000', '-f', 's16le', '-'))
    check(sys.byteorder == 'little' and len(pcm) == 2 * 48000 * 8, 'Wrong audio length')
    pulses = []
    for second in range(8):
        for channel in (0, 1):
            values = pcm[96000 * second + channel:96000 * (second + 1):2]
            hits = [n for n, value in enumerate(values) if abs(value) > 700]
            if hits:
                pulses.append([second, channel, hits[0], hits[-1], len(hits)])
    return pulses


def source(path, encoder, timing):
    codes, lamp = read_codes(path)
    return dict(encoder=encoder, cost=timing, bytes=path.stat().st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(), streams=inspect_clip(path),
                frame_numbers=codes, flashes=lamp, pulses=read_pulses(path))


def frame_hashes(output, pixel):
    lines = output.decode('ascii').splitlines()
    for header in ('#hash: SHA256', '#tb 0: 1/30', '#codec_id 0: rawvideo',
                   '#dimensions 0: 1280x720', '#sar 0: 1/1'):
        check(header in lines, 'Wrong framehash header')
    values = []
    size = 1280 * 720 * (3 if pixel == 'p010le' else 1.5)
    for line in lines:
        if line.startswith('#'):
            continue
        row = [v.strip() for v in line.split(',')]
        check(len(row) == 6 and list(map(int, row[:5])) == [0, len(values), len(values), 1, size]
              and re.fullmatch('[a-f0-9]{64}', row[5]), 'Missing, repeated or badly timed decoded frame')
        values.append(row[5])
    check(len(values) == 240 and len(set(values)) == 240, 'Repeated or missing decoded frames')
    return values


def decode(meter, path, key, hardware):
    codec = 'h264' if key == 'high10' else key
    pixel = PIXELS[key]
    decoder = codec + '_cuvid' if hardware else 'libdav1d' if codec == 'av1' else codec
    mode = ['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda'] if hardware else ['-hwaccel', 'none']
    convert = ('hwdownload,' if hardware else '') + 'format=' + pixel
    args = [*FF, *mode, '-c:v', decoder, '-i', path, '-an', '-vf', convert,
            '-fps_mode', 'passthrough', '-threads:v', '1']
    if hardware and key == 'high10':
        return command(*args, '-f', 'null', '-', refusal='Bit depth 10 with this chroma format is not supported.')
    raw, timing = meter.run(lambda: command(*args, '-f', 'framehash', '-'))
    return dict(decoder=decoder, pixel=pixel, timebase='1/30', cost=timing, hashes=frame_hashes(raw, pixel))


def playback(meter, path, method, video):
    result, cost = meter.run(lambda: video.play(path, CANCEL, method=method, outputs=('--vo=null', '--ao=null')))
    return dict(method=method, player=result, cost=cost)


def run(directory, hardware, video):
    tool_versions = dict(row.split() for row in
                         command('pacman', '-Q', 'ffmpeg', 'mpv', 'x264', 'x265', 'svt-av1').decode().splitlines())
    video.raw(directory, CANCEL)
    result = dict(versions=tool_versions, sources={kind: video.digest(directory / ('clip.' + kind))
                                                 for kind in ('pcm', 'rgb')},
                  software={}, hardware={}, av1_nvenc=None)
    with Meter(hardware) as meter:
        result['device'] = meter.device
        for key in ('h264', 'high10', 'hevc', 'av1'):
            print('NEKO_VIDEO_SOURCE', key, file=sys.stderr, flush=True)
            clip, timing = meter.run(lambda: video.encode(directory, key, CANCEL))
            item = source(clip, video.ENCODERS[key][1], timing)
            result['software'][key] = item
            item['cpu'] = decode(meter, clip, key, False)
            if hardware:
                item['cuda'] = decode(meter, clip, key, True)
                if key in HW:
                    check(item['cpu']['hashes'] == item['cuda']['hashes'], 'Different CPU and CUDA output')
            # Counterbalance order. Use exactly the same bytes and outputs for each comparison.
            methods = ['auto', 'no', 'nvdec-copy', 'nvdec-copy', 'no'] if hardware else ['no']
            item['playbacks'] = []
            for method in methods:
                entry = playback(meter, clip, method, video)
                print('NEKO_VIDEO_PLAY', key, method, entry['player']['decoders'], file=sys.stderr, flush=True)
                item['playbacks'].append(entry)
            check(video.digest(clip) == item['sha256'], 'Playback changed the clip')
        if hardware:
            sub = directory / 'accelerated'
            sub.mkdir()
            for suffix in ('rgb', 'pcm'):
                (sub / ('clip.' + suffix)).symlink_to(directory / ('clip.' + suffix))
            for key in ('h264', 'hevc'):
                print('NEKO_VIDEO_ENCODE', key, file=sys.stderr, flush=True)
                clip, timing = meter.run(lambda: video.encode(sub, key, CANCEL, nvenc=True))
                item = source(clip, key + '_nvenc', timing)
                result['hardware'][key] = item
                item['cpu'] = decode(meter, clip, key, False)
                item['cuda'] = decode(meter, clip, key, True)
                check(item['cpu']['hashes'] == item['cuda']['hashes'], 'Different NVENC round-trip outputs')
            result['av1_nvenc'] = command(*FF, '-i', directory / 'av1.mp4', '-an', '-frames:v', '8',
                                          '-c:v', 'av1_nvenc', '-f', 'null', '-', refusal='Codec not supported')
    return result


if __name__ == '__main__':
    sys.path.insert(0, PROGRAM)
    import video
    check(sys.argv[1:] in (['cpu'], ['wsl-rtx3050']), 'Select one local video trial')
    with tempfile.TemporaryDirectory(prefix='bench-', dir='/tmp') as tmp:
        result = run(Path(tmp), sys.argv[1] == 'wsl-rtx3050', video)
        print(json.dumps(result, allow_nan=False, separators=(',', ':')))
