"""Non-graphical smoke tests of the trusted document broker, in private scratch files."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import resource
import select
import signal
import subprocess
import tempfile


def require(value, message):
    if not value:
        raise RuntimeError(message)


def limited_write():
    # Test the child's write failure, never limit the parent, shell or user files.
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))


def response(proc, expected, command=None):
    if command is not None:
        proc.stdin.write((command + '\n').encode())
        proc.stdin.flush()
    require(select.select([proc.stdout], [], [], 10)[0], 'No reply from document broker')
    actual = proc.stdout.readline(128).decode('ascii').strip()
    require(actual == expected, 'Expected ' + expected + ', got ' + actual)


@contextlib.contextmanager
def broker(binary, source, work, *, limit=False):
    with subprocess.Popen([binary, source, work], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          bufsize=0, preexec_fn=limited_write if limit else None) as proc:
        try:
            response(proc, 'selected')
            yield proc
            proc.stdin.close()
            require(proc.wait(timeout=10) in (0, -signal.SIGKILL), 'Unexpected exit from document broker')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def exercise(binary, tiny=None):
    require(os.getuid() == os.geteuid() != 0, 'Use an unprivileged account')
    results = []
    cases = ['cancel', 'read', 'project', 'direct', 'replace', 'locked', 'locked-posix',
             'conflict', 'link', 'revoked', 'crash', 'limited']
    if tiny is not None:
        # The guest test prepares a dedicated small tmpfs on a disposable disk.
        # This command never fills the filesystem. Only its synthetic draft
        # can exceed the remaining free bytes of this separate volume.
        require(tiny.is_mount() and not tiny.is_symlink() and tiny.stat().st_uid == os.getuid()
                and os.statvfs(tiny).f_blocks * os.statvfs(tiny).f_frsize <= 512 * 1024,
                'Expected a separate QA volume at most 512 KiB')
        cases.append('enospc')
    for case in cases:
        with tempfile.TemporaryDirectory(prefix='neko-document-') as scratch, contextlib.ExitStack() as stack:
            root = Path(scratch)
            origin = root / 'original'
            if case == 'enospc':
                origin = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=tiny)))
            else:
                origin.mkdir(mode=0o700)
            source = origin / 'Письмо 1.TxT'
            neighbor = origin / 'Личное.txt'
            work = root / 'work'
            work.mkdir(mode=0o700)
            draft = work / source.name
            source.write_bytes(b'old')
            neighbor.write_bytes(b'other')
            expect = b'old'
            expected_draft = b'new'
            with broker(binary, source, work, limit=case == 'limited') as proc:
                require(not any(work.iterdir()), 'Selection already exposed a document')
                if case == 'cancel':
                    response(proc, 'cancelled', 'cancel')
                    require(not any(work.iterdir()), 'Cancelled document was exposed')
                elif case in ('read', 'project'):
                    response(proc, 'ready', case)
                    require((work / neighbor.name).exists() == (case == 'project'), 'Wrong project access')
                    response(proc, 'denied', 'save')
                else:
                    response(proc, 'ready', 'edit')
                    require(list(work.iterdir()) == [draft] and draft.read_bytes() == b'old', 'Unexpected grant')
                    if case == 'replace':
                        saved = work / 'temp.txt'
                        saved.write_bytes(expected_draft)
                        saved.replace(draft)
                    else:
                        if case in ('limited', 'enospc'):
                            expected_draft = b'x' * (800 * 1024)
                        draft.write_bytes(expected_draft)
                    if case == 'crash':
                        proc.kill()
                        require(proc.wait(timeout=5) == -signal.SIGKILL, 'No forced broker exit')
                    elif case == 'revoked':
                        response(proc, 'revoked', 'revoke')
                    elif case in ('locked', 'locked-posix'):
                        with source.open('r+b') as handle:
                            lock = fcntl.flock if case == 'locked' else fcntl.lockf
                            lock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            response(proc, 'busy', 'save')
                            require(source.read_bytes() == b'old', 'Locked file changed')
                        response(proc, 'saved', 'retry')
                        expect = expected_draft
                    elif case == 'link':
                        source.unlink()
                        source.symlink_to(neighbor)
                        response(proc, 'denied', 'save')
                        require(source.is_symlink(), 'Symlink replaced by automatic save')
                        expect = b'other'
                    elif case == 'conflict':
                        expect = b'Linux'
                        source.write_bytes(expect)
                        response(proc, 'conflict', 'save')
                        response(proc, 'conflict', 'copy личное.TXT')
                        draft.write_bytes(b'subsequent edit')
                        response(proc, 'copied', 'copy Восстановлено.txt')
                        require((origin / 'Восстановлено.txt').read_bytes() == expected_draft, 'Wrong conflict bytes')
                        expected_draft = b'subsequent edit'
                    elif case in ('limited', 'enospc'):
                        response(proc, 'no-space', 'save')
                    else:
                        response(proc, 'saved', 'save')
                        expect = expected_draft
                    require(draft.read_bytes() == expected_draft, 'Draft lost')
            require(source.read_bytes() == expect and neighbor.read_bytes() == b'other', 'Wrong source bytes')
            require(not any(origin.glob('.neko-stage-*')), 'Orphan sibling')
            results.append(case)
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    args = parser.parse_args()
    print(json.dumps({'cases': exercise(args.binary), 'result': 'passed'}))
