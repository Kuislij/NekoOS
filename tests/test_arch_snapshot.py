"""Cold build repository selection and repeatable local database refreshes."""
import base64
import hashlib
import os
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
    def test_multilib_requires_both_opt_in_and_pin(self):
        pair = dict.fromkeys(('core', 'extra'), digest(b'db'))
        all_pins = dict(pair, multilib=digest(b'multilib'))
        for profile, pins in [('disk', all_pins), ('live', all_pins), ('live-gpu', pair),
                              ('live-gpu', dict(pair, multilib='')), ('games', pair),
                              ('games', dict(pair, multilib='not-a-pin')), ('unknown', pair)]:
            with self.subTest(profile=profile, pins=pins), self.assertRaisesRegex(RuntimeError, 'pins'):
                snapshot.prepare(self.root, (PRIMARY, SECONDARY), '2026/09/29', pins, profile, ['base'])
        row = 'NEKO_PLAN|lib32-x|lib32-x-1.pkg.tar.zst|' + digest(b'x') + '|multilib|c2ln\n'
        with self.assertRaisesRegex(RuntimeError, 'Invalid pinned package entry'):
            snapshot.package_plan(row)
        self.assertEqual(snapshot.package_plan(row, all_pins)['lib32-x-1.pkg.tar.zst'][2], 'multilib')
        with self.assertRaisesRegex(RuntimeError, 'Invalid pinned package entry'):
            snapshot.package_plan(row.replace('multilib', 'testing'), all_pins)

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

    def test_pinned_database_offline_reuse_and_new_snapshot(self):
        cache = self.root / 'cache'
        cache.mkdir()
        target = self.root / 'extra.db'
        urls = [PRIMARY + '/extra.db', SECONDARY + '/extra.db']
        with self.transport([('200', 0, b'first')]):
            snapshot.stage_database(target, cache, urls, digest(b'first'))
        self.assertEqual(self.routes, [urls[0]])
        prior = next(cache.iterdir())
        self.assertFalse(target.samefile(prior))
        self.assertFalse(target.is_symlink())
        target.unlink()
        with patch.object(snapshot, 'request', side_effect=AssertionError('unexpected network')):
            snapshot.stage_database(target, cache, urls, digest(b'first'))
        self.assertEqual(target.read_bytes(), b'first')
        self.assertFalse(target.samefile(prior))
        target.unlink()
        self.routes.clear()
        with self.transport([('503', 22, b''), ('200', 0, b'second')]):
            snapshot.stage_database(target, cache, urls, digest(b'second'))
        self.assertEqual(self.routes, urls)
        self.assertEqual({p.read_bytes() for p in cache.iterdir()}, {b'first', b'second'})
        self.assertEqual(target.read_bytes(), b'second')

    def test_cached_db_rejects_bad_bytes_and_links_before_pacman(self):
        cache = self.root / 'cache'
        cache.mkdir()
        pin = digest(b'clean')
        entry = cache / f'nekoos-{pin}-core.db'
        other = self.root / 'private'
        other.write_bytes(b'clean')

        def oversize():
            entry.touch()
            os.truncate(entry, 32 * 1024**2 + 1)

        for make in (lambda: entry.write_bytes(b''), lambda: entry.write_bytes(b'wrong'),
                     lambda: entry.symlink_to(other), lambda: entry.hardlink_to(other),
                     lambda: entry.mkdir(), lambda: os.mkfifo(entry),
                     oversize):
            make()
            with patch.object(snapshot, 'request', side_effect=AssertionError('network')), \
                    self.assertRaises(RuntimeError):
                snapshot.stage_database(self.target, cache, [PRIMARY], pin)
            self.assertFalse(self.target.exists())
            self.assertEqual(other.read_bytes(), b'clean')
            if entry.is_dir():
                entry.rmdir()
            else:
                entry.unlink()

    def test_fresh_download_is_rechecked_after_cache_publish(self):
        pin = digest(b'clean')
        cache = self.root / 'cache'
        cache.mkdir()

        def replace(path, *args):
            path.write_bytes(b'changed after initial verification')

        with patch.object(snapshot, 'fetch', side_effect=replace), self.assertRaisesRegex(RuntimeError, 'checksum'):
            snapshot.stage_database(self.target, cache, [PRIMARY], pin)
        self.assertFalse(self.target.exists())

    def test_independent_pacman_copy_and_no_replacement(self):
        pin = digest(b'clean')
        cache = self.root / 'cache'
        cache.mkdir()
        saved = cache / f'nekoos-{pin}-core.db'
        saved.write_bytes(b'clean')
        snapshot.stage_database(self.target, cache, [PRIMARY], pin)
        saved.write_bytes(b'bad')
        self.assertEqual(self.target.read_bytes(), b'clean')
        self.target.write_bytes(b'keep')
        saved.write_bytes(b'clean')
        with self.assertRaises(FileExistsError):
            snapshot.stage_database(self.target, cache, [PRIMARY], pin)
        self.assertEqual(self.target.read_bytes(), b'keep')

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

    def exercise_resume(self, steps, digest_value, limit=32):
        routes = [f'{PRIMARY}/{i}' for i in range(len(steps))]
        expected = list(steps)

        def transfer(command, **kwargs):
            route, offset, status, code, payload = expected.pop(0)
            self.assertEqual(command[-1], routes[route])
            self.assertEqual(command[:2], ['curl', '-q'])
            for flag in ('--proto', '--proto-redir'):
                self.assertEqual(command[command.index(flag)+1], '=https')
            self.assertEqual(command[command.index('--max-filesize')+1], str(limit - offset))
            dest = Path(command[command.index('--output')+1])
            self.assertFalse(self.target.exists())
            if offset:
                self.assertEqual(command[command.index('--continue-at')+1], str(offset))
                self.assertEqual(dest.stat().st_size, offset)
            else:
                self.assertNotIn('--continue-at', command)
                self.assertFalse(dest.exists())
            with dest.open('ab') as stream:
                stream.write(payload)
            return subprocess.CompletedProcess(command, code, status)
        with patch.object(snapshot, 'RESUME_MIN', 3), patch.object(subprocess, 'run', side_effect=transfer):
            try:
                snapshot.fetch(self.target, routes, digest_value, limit)
            finally:
                self.assertEqual(expected, [])
                self.assertFalse(list(self.root.glob('.fetch-*')))

    def test_partial_file_survives_timeout_missing_snapshot_and_another_disconnect(self):
        self.exercise_resume([(0, 0, '200', 28, b'big'), (1, 3, '404', 22, b''),
                              (2, 3, '206', 18, b'pk'), (3, 5, '206', 0, b'g')], digest(b'bigpkg'))
        self.assertEqual(self.target.read_bytes(), b'bigpkg')

    def test_unsupported_range_restarts_only_once_on_that_mirror(self):
        for reply, rc in (('200', 33), ('200', 63), ('416', 22)):
            self.exercise_resume([(0, 0, '200', 18, b'big'), (1, 3, reply, rc, b''),
                                  (1, 0, '200', 0, b'bigpkg')], digest(b'bigpkg'))
            self.assertEqual(self.target.read_bytes(), b'bigpkg')
            self.target.unlink()

    def test_only_pinned_success_bodies_are_used_for_resume(self):
        for result, pin in [(('200', 18), None), (('503', 22), digest(b'bigpkg')),
                            (('000', 28), digest(b'bigpkg'))]:
            self.exercise_resume([(0, 0, *result, b'bad'), (1, 0, '200', 0, b'bigpkg')], pin)
            self.assertEqual(self.target.read_bytes(), b'bigpkg')
            self.target.unlink()

    def test_reject_broken_continuation_without_further_downloads(self):
        for code, rc, payload in [('206', 0, b'bad'), ('206', 0, b''), ('206', 0, b'a'*33),
                                  ('200', 0, b'pkg'), ('206', 60, b'pkg'), ('000', 63, b''), ('206', 63, b'')]:
            with self.subTest(code=code, rc=rc), self.assertRaises(RuntimeError):
                self.exercise_resume([(0, 0, '200', 28, b'big'), (1, 3, code, rc, payload)], digest(b'bigpkg'))
            self.assertFalse(self.target.exists())

    def test_limit_on_the_restarted_whole_response_is_final(self):
        with self.assertRaisesRegex(RuntimeError, 'Archive request rejected'):
            self.exercise_resume([(0, 0, '200', 28, b'big'), (1, 3, '200', 63, b''),
                                  (1, 0, '200', 63, b'')], digest(b'bigpkg'))
        self.assertFalse(self.target.exists())

    def test_retry_ignores_truncated_prefix_and_rejects_bad_local_file(self):
        work = self.root / 'private'
        work.write_bytes(b'abc')
        self.assertEqual(snapshot.next_offset(work, digest(b'big'), 20, 5, '206', True), 0)
        self.target.symlink_to(work)
        with self.assertRaises(RuntimeError):
            snapshot.next_offset(self.target, digest(b'big'), 20, 3, '206', True)
        self.assertEqual(work.read_bytes(), b'abc')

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
