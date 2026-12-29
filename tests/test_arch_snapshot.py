"""Cold build repository selection and repeatable local database refreshes."""
import base64
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier, Event, Lock
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_snapshot as snapshot


PRIMARY = 'https://primary.invalid'
SECONDARY = 'https://fallback.invalid'


def digest(data):
    return hashlib.sha256(data).hexdigest()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.target = self.root / 'core.db'
        self.routes = []

    def transport(self, responses):
        def result(command, **kwargs):
            self.assertEqual(command[0:2], ['curl', '-q'])
            self.assertEqual(command[command.index('--proto') + 1], '=https')
            self.assertEqual(command[command.index('--proto-redir') + 1], '=https')
            self.routes.append(command[-1])
            status, code, payload = responses[len(self.routes) - 1]
            Path(command[command.index('--output') + 1]).write_bytes(payload)
            return subprocess.CompletedProcess(command, code, status)
        return patch.object(subprocess, 'run', side_effect=result)

    def test_slow_package_does_not_block_the_next_group(self):
        reached = Event()
        gate = Lock()
        first = Barrier(4, timeout=8)
        active, peak, seen = 0, 0, []

        def stage(number):
            nonlocal active, peak
            with gate:
                active += 1
                peak = max(peak, active)
                seen.append(number)
            if number < 4:
                first.wait()
            if number == 0:
                self.assertTrue(reached.wait(8), 'The following group waited for package zero')
            elif number == 16:
                reached.set()
            with gate:
                active -= 1

        snapshot.stage_packages(iter(range(37)), stage)
        self.assertEqual((peak, active), (4, 0))
        self.assertEqual(sorted(seen), list(range(37)))

    def test_bad_first_package_stops_the_queue_and_waits_for_inflight_cleanup(self):
        first = Barrier(4, timeout=8)
        stop, lock = Event(), Lock()
        started, finished = [], []

        def stage(number):
            with lock:
                started.append(number)
            self.assertLess(number, 4)
            first.wait()
            if not number:
                raise RuntimeError('Invalid package')
            self.assertTrue(stop.wait(8))
            with lock:
                finished.append(number)

        with patch.object(snapshot, 'Event', return_value=stop), self.assertRaisesRegex(RuntimeError, 'Invalid package'):
            snapshot.stage_packages(range(64), stage)
        self.assertEqual(sorted(started), list(range(4)))
        self.assertEqual(sorted(finished), [1, 2, 3])

    def test_interrupted_and_empty_package_plans(self):
        def source():
            yield 'first'
            raise RuntimeError('Interrupted package plan')
        seen = []
        with self.assertRaisesRegex(RuntimeError, 'Interrupted package plan'):
            snapshot.stage_packages(source(), seen.append)
        self.assertEqual(seen, ['first'])
        snapshot.stage_packages((), seen.append)
        self.assertEqual(seen, ['first'])

    def test_partial_or_missing_first_file_does_not_poison_cache(self):
        with self.transport([('200', 18, b'partial'), ('200', 0, b'correct')]):
            snapshot.fetch(self.target, [PRIMARY, SECONDARY], digest(b'correct'), 32)
            snapshot.fetch(self.target, [PRIMARY, SECONDARY], digest(b'correct'), 32)
        self.assertEqual(self.routes, [PRIMARY, SECONDARY])
        self.assertEqual(self.target.read_bytes(), b'correct')
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_bad_bytes_or_certificate_do_not_try_second_route(self):
        for reply in [('200', 0, b'tampered'), ('000', 60, b''), ('200', 0, b'oversize' * 8)]:
            self.routes.clear()
            with self.transport([reply]), self.assertRaises(RuntimeError):
                snapshot.fetch(self.target, [PRIMARY, SECONDARY], digest(b'correct'), 32)
            self.assertEqual(self.routes, [PRIMARY])
            self.assertEqual(list(self.root.iterdir()), [])

    def test_two_outages_preserve_the_old_artifact_and_do_not_create_a_database(self):
        old = self.root / 'image'
        old.write_bytes(b'old')
        with self.transport([('404', 22, b''), ('000', 7, b'')]), self.assertRaisesRegex(RuntimeError, 'All archive'):
            snapshot.fetch(self.target, [PRIMARY, SECONDARY], digest(b'correct'), 32)
        self.assertEqual(old.read_bytes(), b'old')
        self.assertFalse(self.target.exists())

    def test_unsafe_or_broken_local_cache_never_triggers_transport(self):
        self.target.symlink_to(self.root / 'missing')
        with self.transport([]), self.assertRaises(RuntimeError):
            snapshot.fetch(self.target, [PRIMARY], digest(b'correct'), 32)
        self.target.unlink()
        self.target.write_bytes(b'bad')
        with self.transport([]), self.assertRaises(RuntimeError):
            snapshot.fetch(self.target, [PRIMARY], digest(b'correct'), 32)
        self.assertEqual(self.target.read_bytes(), b'bad')

    def test_plan_rejects_paths_unknown_repositories_and_duplicates(self):
        line = f'NEKO_PLAN|demo|demo-1.0-1-any.pkg.tar.zst|{digest(b"pkg")}|core|c2ln'
        for record in ('', line.replace('|core|', '|other|'), line.replace('demo-', 'demo-../bad/'),
                       line.replace('demo-', 'other-'), line + '\n' + line):
            with self.assertRaises(RuntimeError):
                snapshot.package_plan(record)

    def test_live_runner_and_empty_root_refresh_only_pinned_local_databases(self):
        cache = self.root / 'var/cache/pacman/pkg'
        cache.mkdir(parents=True)
        (self.root / 'run').mkdir()
        calls = []

        def resolver(command, **kwargs):
            calls.append(command)
            self.assertEqual(command[:3], ['chroot', str(self.root), '/usr/bin/pacman'])
            self.assertIn('/run/neko-archive/pacman.conf', command)
            if '-Syy' in command:
                return subprocess.CompletedProcess(command, 0)
            name = 'guest' if '--dbpath' in command else 'runner'
            signature = base64.b64encode(b'sig').decode()
            return f'NEKO_PLAN|{name}|{name}-1-any.pkg.tar.zst|{digest(b"pkg")}|core|{signature}\n'

        def retrieve(path, urls, checksum, limit):
            self.assertEqual(len(urls), 2 if path.suffix == '.db' else 4)
            self.assertIn('/repos/2026/09/29/', urls[0])
            path.write_bytes(b'local-db' if path.suffix == '.db' else b'pkg')
            snapshot.verify_file(path, checksum, limit)

        with patch.object(snapshot, 'fetch', side_effect=retrieve), \
                patch.object(subprocess, 'run', side_effect=resolver), \
                patch.object(subprocess, 'check_output', side_effect=resolver):
            snapshot.prepare(self.root, (PRIMARY, SECONDARY), '2026/09/29',
                             dict.fromkeys(('core', 'extra'), digest(b'local-db')), 'live', ['base'])
        self.assertEqual(sum('-Syy' in call for call in calls), 2)
        self.assertEqual(sum('--dbpath' in call for call in calls), 2)
        settings = (self.root / 'run/neko-archive/pacman.conf').read_text()
        self.assertEqual(settings.count('Server = file:///run/neko-archive/'), 2)
        self.assertNotIn('https://', settings)
        self.assertIn('SigLevel = Required TrustedOnly DatabaseOptional', settings)
        self.assertIn('LocalFileSigLevel = Required', settings)
        for name in ('runner', 'guest'):
            self.assertEqual((cache / f'{name}-1-any.pkg.tar.zst.sig').read_bytes(), b'sig')
