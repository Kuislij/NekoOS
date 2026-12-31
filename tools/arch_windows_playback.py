"""One-way PCM transport for an explicitly selected offline test. Not part of the installed package."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import stat
import subprocess

ALSA = b"""pcm.!default {
    type asym
    playback.pcm {
        type plug
        slave {
            pcm {
                type file
                slave.pcm { type null }
                file "/run/output"
                format "raw"
                truncate true
            }
            format S16_LE
            rate 48000
            channels 2
        }
    }
}
"""
CLIENT = ('/usr/bin/pacat', '--playback', '--raw', '--rate=48000', '--channels=2', '--format=s16le',
          '--latency-msec=45', '--client-name=NekoSoundQA', '--stream-name=OutputTest')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def attach(command, private):
    """Add one FIFO and the playback definition to an already isolated local-app command."""
    require(private.is_dir() and private.resolve(strict=True) == private and private.stat().st_uid == os.getuid()
            and stat.S_IMODE(private.stat().st_mode) == 0o700, 'Expected a private session')
    require(command[0] == '/usr/bin/bwrap' and command.count('--remount-ro') == 1
            and all(k in command for k in ('--unshare-all', '--disable-userns', '--clearenv', '--dev'))
            and not any(k in command for k in ('--dev-bind', '--dev-bind-try', '--share-net',
                                               '/run/output', '/etc/asound.conf')),
            'Unexpected base sandbox')
    pos = command.index('--remount-ro')
    require(command[pos+1:pos+3] == ['/', '--'], 'Expected final root seal')
    config, fifo = private / 'playback.conf', private / 'playback'
    with config.open('xb') as fd:
        os.fchmod(fd.fileno(), 0o400)
        fd.write(ALSA)
    os.mkfifo(fifo, 0o600)
    mounts = ['--ro-bind', str(config), '/etc/asound.conf', '--bind', str(fifo), '/run/output']
    return [*command[:pos], *mounts, *command[pos:]], fifo


@contextmanager
def endpoints(fifo):
    with ExitStack() as stack:
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        stack.callback(os.close, reader)
        require(stat.S_ISFIFO(os.fstat(reader).st_mode), 'Expected a playback pipe')
        # ALSA may close and re-open the output when changing formats. Keep a writer open
        # on the supervisor side so that the desktop player does not exit on a transient EOF.
        writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        keepalive = stack.enter_context(os.fdopen(writer, 'wb', buffering=0))
        require(os.path.samestat(os.fstat(reader), os.fstat(writer)), 'Changed playback pipe')
        os.set_blocking(reader, True)
        os.fchmod(writer, 0o200)
        yield reader, keepalive


@contextmanager
def playback(command, private, process, *, meter=None):
    """Only the outside player connects to the private desktop's local sound service."""
    runtime = Path('/run/user') / str(os.getuid())
    local = runtime / 'pulse/native'
    require(local.is_socket() and local.resolve(strict=True) == local
            and local.stat().st_uid == os.getuid(), 'Expected a local desktop server')
    sandbox, fifo = attach(command, private)
    env = dict(PATH='/usr/bin', LC_ALL='C.UTF-8', XDG_RUNTIME_DIR=str(runtime),
               PULSE_SERVER='unix:' + str(local))
    with endpoints(fifo) as (reader, keepalive), ExitStack() as stack:
        stream = reader if meter is None else stack.enter_context(meter(reader))
        player = stack.enter_context(process(CLIENT, stdin=stream, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, env=env))
        yield sandbox, player
        require(player.poll() is None, 'Player unexpectedly exited')
        # After the writer has exited let pacat drain buffered samples on EOF.
        # On an error or stall the surrounding process context still stops it.
        keepalive.close()
        require(player.wait(timeout=5) == 0, 'Playback failed to drain')
