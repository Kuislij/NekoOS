"""Generate and play a private clip. Record what mpv actually uses, independent of OpenGL or Vulkan."""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
SOURCES = {
    'rgb': (41472000, '33d26f79c611667529859d64b2b85e9f867cd5e75c5ea2eb0d089ff46c52b3dd'),
    'pcm': (1536000, '325faa0b858900a65d6699d8078de92f4d246dd85dde1f1ee0f35b70887e01e6'),
}
TITLES = {'h264': 'H.264 High', 'high10': 'H.264 High 10', 'hevc': 'HEVC Main 10', 'av1': 'AV1 Main'}
VIDEO = {
    'h264': ('h264', 'High', 'yuv420p'),
    'high10': ('h264', 'High 10', 'yuv420p10le'),
    'hevc': ('hevc', 'Main 10', 'yuv420p10le'),
    'av1': ('av1', 'Main', 'yuv420p'),
}
X264 = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '15', '-bf', '0']
ENCODERS = {
    'h264': X264, 'high10': X264,
    'hevc': ['-c:v', 'libx265', '-preset', 'ultrafast', '-crf', '17', '-x265-params',
             'pools=2:frame-threads=1:log-level=error', '-tag:v', 'hvc1'],
    # Faster SVT-AV1 presets can reuse a previous block where the low
    # frame-number bits change. Verify all 240 codes after compression.
    'av1': ['-c:v', 'libsvtav1', '-preset', '8', '-crf', '16', '-svtav1-params', 'lp=2'],
}
PROPERTIES = ('hwdec-current', 'current-vo', 'current-ao', 'video-format', 'audio-codec-name',
              'frame-drop-count', 'decoder-frame-drop-count', 'avsync', 'time-pos', 'audio-pts',
              'fullscreen', 'pause', 'video-dec-params/pixelformat')
STATUS = {
    'space': 'Недостаточно места для проверки. Нужно 64 МиБ во временной папке.',
    'source': 'Не удалось подготовить контрольные кадры и звук.',
    'encode': 'FFmpeg не смог создать видео для проверки.',
    'open': 'Проигрыватель mpv не смог открыть ролик.',
    'stopped': 'Воспроизведение остановлено.',
    'timeout': 'Время проверки истекло.',
    'cancelled': 'Проверка остановлена.',
    'unavailable': 'Проверьте установку mpv, FFmpeg и компонентов графики.',
}


class Failure(RuntimeError):
    pass


def check(value, code):
    if not value:
        raise Failure(code)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=2)
        except sp.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def run(args, timeout, cancel, code, out=sp.DEVNULL):
    end = time.monotonic() + timeout
    check(not cancel.is_set(), 'cancelled')
    with sp.Popen(args, stdin=sp.DEVNULL, stdout=out, stderr=sp.DEVNULL) as child:
        try:
            while child.poll() is None:
                check(not cancel.wait(.08), 'cancelled')
                check(time.monotonic() < end, 'timeout')
            check(child.returncode == 0, code)
        finally:
            stop(child)


def raw(directory, cancel):
    check(shutil.disk_usage(directory).free >= 64 * 1024**2, 'space')
    for kind, (length, expected) in SOURCES.items():
        path = directory / ('clip.' + kind)
        with path.open('xb') as f:
            run([HERE / 'probe', '--clip-' + kind], 30, cancel, 'source', f)
        check(path.stat().st_size == length and digest(path) == expected, 'source')


def encode(directory, profile, cancel, *, nvenc=False):
    output = directory / (profile + '.mp4')
    check(profile in VIDEO and not os.path.lexists(output), 'encode')
    scale = 'scale=1280:720:flags=neighbor:out_color_matrix=bt709,setsar=1,format=' + VIDEO[profile][2]
    encoder = ENCODERS[profile]
    if nvenc:
        # Only the explicit hardware trial opts in. Keep software and
        # hardware inputs, colour conversion and audio timing identical.
        check(profile in ('h264', 'hevc'), 'encode')
        encoder = ['-c:v', profile + '_nvenc', '-pix_fmt', 'p010le' if profile == 'hevc' else 'yuv420p',
                   '-preset', 'p4', '-rc', 'constqp', '-qp', '16', '-bf', '0',
                   '-profile:v', 'main10' if profile == 'hevc' else 'high']
    args = ['/usr/bin/ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'error', '-xerror', '-nostats',
            '-filter_threads', '1', '-n', '-f', 'rawvideo', '-video_size', '320x180', '-pixel_format', 'rgb24',
            '-framerate', '30', '-i', directory / 'clip.rgb', '-f', 's16le', '-ar', '48000', '-ac', '2',
            '-i', directory / 'clip.pcm', '-map', '0:v:0', '-map', '1:a:0', '-map_metadata', '-1',
            '-c:a', 'aac', '-b:a', '128k', '-color_primaries', 'bt709', '-colorspace', 'bt709', '-color_trc', 'bt709',
            '-g', '30', '-threads:v', '2', '-movflags', '+faststart', '-vf', scale, *encoder, output]
    run(args, 150, cancel, 'encode')
    check(1000 < output.stat().st_size < 16 * 1024**2, 'encode')
    return output


class Observer:
    """Collect a bounded history via mpv's private, inherited socket. No IPC file or network port."""
    def __init__(self):
        self.last = {}
        self.paths = []
        self.end = None
        self.restart = self.seeks = 0
        self.sync = []
        self.seen_fullscreen = self.seen_pause = False
        self.frame_errors = self.decoder_errors = None
        self.video = self.audio = 0.0

    def event(self, row):
        event = row.get('event')
        if event == 'playback-restart':
            self.restart += 1
        elif event == 'seek':
            self.seeks += 1
        elif event == 'end-file':
            self.end = row.get('reason') or 'error'
        elif event == 'shutdown' and not self.end:
            self.end = 'quit'
        elif event == 'property-change' and row.get('name') in PROPERTIES and row.get('data') is not None:
            name, value = row['name'], row['data']
            if name in ('pause', 'fullscreen'):
                check(type(value) is bool, 'open')
                if name == 'fullscreen':
                    self.seen_fullscreen |= value
                else:
                    self.seen_pause |= value
            elif name in ('frame-drop-count', 'decoder-frame-drop-count'):
                check(type(value) is int and 0 <= value < 1000000, 'open')
                if name == 'frame-drop-count':
                    self.frame_errors = max(self.frame_errors or 0, value)
                else:
                    self.decoder_errors = max(self.decoder_errors or 0, value)
            elif name in ('time-pos', 'audio-pts', 'avsync'):
                check(type(value) in (float, int) and math.isfinite(value) and abs(value) <= 120, 'open')
                if name == 'time-pos':
                    self.video = max(self.video, value)
                elif name == 'audio-pts':
                    self.audio = max(self.audio, value)
                elif self.video >= .4 and not self.last.get('pause') and len(self.sync) < 4000:
                    self.sync.append(round(abs(value) * 1000, 3))
            else:
                check(isinstance(value, str) and value.isascii() and value.isprintable() and len(value) <= 80, 'open')
                if name == 'hwdec-current' and (not self.paths or value != self.paths[-1]):
                    check(len(self.paths) < 64, 'open')
                    self.paths.append(value)
            self.last[name] = value

    def result(self):
        check(self.end == 'eof', 'open' if self.end == 'error' else 'stopped')
        check(self.restart and self.video > 0 and self.paths and self.last.get('current-vo'), 'open')
        samples = sorted(self.sync)
        return dict(decoders=self.paths, vo=self.last['current-vo'], ao=self.last.get('current-ao'),
                    codec=self.last.get('video-format'), pixel=self.last.get('video-dec-params/pixelformat'),
                    audio=self.last.get('audio-codec-name'), frame_drops=self.frame_errors,
                    decoder_drops=self.decoder_errors, sync_samples=len(samples),
                    sync_p95_ms=samples[math.ceil(.95 * len(samples)) - 1] if samples else None,
                    movie_ms=round(self.video * 1000), sound_ms=round(self.audio * 1000),
                    fullscreen=self.seen_fullscreen, paused=self.seen_pause, seeks=self.seeks, end=self.end)


def exchange(channel, path, cancel, observer, timeout):
    # Subscribe before loading the file. One client, one fixed set of commands,
    # no external controllers or properties that return user paths.
    channel.settimeout(.18)
    commands = [['observe_property', index, name] for index, name in enumerate(PROPERTIES, start=1)]
    commands.append(['loadfile', str(path)])
    channel.sendall(b''.join(json.dumps(dict(command=cmd, request_id=i)).encode('ascii') + b'\n'
                             for i, cmd in enumerate(commands, start=1)))
    deadline = time.monotonic() + timeout
    pending = b''
    while not observer.end:
        check(not cancel.is_set(), 'cancelled')
        check(time.monotonic() < deadline, 'timeout')
        try:
            part = channel.recv(8192)
        except socket.timeout:
            continue
        check(part and len(pending) + len(part) < 65536, 'stopped')
        packets = (pending + part).split(b'\n')
        pending = packets.pop()
        for packet in packets:
            message = json.loads(packet)
            check(isinstance(message, dict) and message.get('error', 'success') == 'success', 'open')
            observer.event(message)
            if observer.end:
                break


def play(path, cancel, *, method='auto', outputs=(), timeout=120):
    check(method in ('auto', 'no', 'nvdec-copy') and path.is_absolute() and path.is_file()
          and path.suffix == '.mp4' and path.stem in VIDEO, 'open')
    observer = Observer()
    parent, client = socket.socketpair()
    with parent, client:
        cmd = ['/usr/bin/mpv', '--no-config', '--idle=yes', '--no-terminal', '--no-input-terminal', '--no-ytdl',
               '--load-scripts=no', '--no-audio-display', '--audio-fallback-to-null=yes', '--vd-lavc-threads=2',
               '--vo=gpu-next,gpu,x11,',
               '--hwdec=' + method, '--volume=60', '--autofit=78%x76%', '--title=Маяк   ·   ' + TITLES[path.stem],
               '--input-ipc-client=fd://' + str(client.fileno()), *outputs]
        check(not cancel.is_set(), 'cancelled')
        with sp.Popen(cmd, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL,
                      pass_fds=(client.fileno(),)) as child:
            client.close()
            try:
                exchange(parent, path, cancel, observer, timeout)
                if child.poll() is None:
                    try:
                        parent.sendall(b'{"command":["quit"]}\n')
                        child.wait(timeout=3)
                    except (OSError, sp.TimeoutExpired):
                        pass
            finally:
                stop(child)
    return observer.result()


def measure(profile='h264', cancel=None, progress=None, *, method='auto'):
    if cancel is None:
        cancel = threading.Event()
    check(profile in VIDEO and method in ('auto', 'no'), 'encode')
    data = dict(schema=2, profile=profile, size=[1280, 720], seconds=8, frames=240, audio_hz=48000,
                encoder=ENCODERS[profile][1], requested=method,
                hardware_encoding_tested=False, physical_verified=False)
    try:
        # Keep the source, sound and temporary output in a private directory.
        with tempfile.TemporaryDirectory(prefix='neko-video-', dir='/tmp') as temp:
            path = Path(temp)
            raw(path, cancel)
            clip = encode(path, profile, cancel)
            data['sha256'] = digest(clip)
            if progress:
                progress()
            data['player'] = play(clip, cancel, method=method)
            data['status'] = 'played'
    except Failure as err:
        data.update(status='stopped' if str(err) in ('cancelled', 'stopped') else 'failed', reason=str(err))
    except (OSError, sp.SubprocessError, ValueError, TypeError):
        data.update(status='failed', reason='unavailable')
    return data
