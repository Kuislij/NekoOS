"""Exercise real curl, TLS and range semantics on loopback only."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_snapshot as snapshot
import arch_windows_kit as kit
import measure_guest_resume as replay


SPLIT = 1024**2 + 3
DATA = bytes(range(256)) * 5000
SHA = hashlib.sha256(DATA).hexdigest()
LIBRARY = Path(__file__).resolve().parents[1] / 'arch/airootfs/usr/local/lib/nekoos/packages.sh'

# Substitute only the endpoint before passing the original options to
# curl. No external URL, network proxy or signature bypass in the helper.
GUEST = r'''
set -euo pipefail
source "$LIBRARY"
mkdir cache work
df() { printf 'Avail\n%s\n' "$((536870912+SIZE))"; }
pacman() { printf 'demo demo-1-x86_64.pkg.tar.zst %s core %s cHJvb2Y=\n' "$SHA" "$SIZE"; }
pacman-key() {
    [[ $1 == --verify && $(cat "$2") == proof ]]
    printf 'checked\n' >> keys
    [[ $SIGNATURE == good ]]
}
curl() {
    local url="${!#}" endpoint
    case "$url" in
        https://archive.archlinux.org/repos/*) endpoint=/drop ;;
        https://umea.archive.pkgbuild.com/repos/*) endpoint=$SECOND ;;
        https://umea.archive.pkgbuild.com/packages/*) endpoint=/range ;;
        *) return 2 ;;
    esac
    command curl "${@:1:$#-1}" "$BASE$endpoint"
}
if [[ $MODE == unpinned ]]; then
    neko_fetch_file 2026/10/01 core demo sample.sig work/signature "$SIZE"
else
    neko_package_plan conf 2026/10/01 cache work
fi
'''


class ManagedTransfer(unittest.TestCase):
    def test_real_install_still_checks_the_full_archive_before_rollback(self):
        folder = replay.ROOT / 'docs/validation'
        record = json.loads((folder / 'managed-librewolf-real-2026-12-29.json').read_bytes())
        self.assertEqual(record['simulated'], [])
        timeline = json.loads((folder / 'space-test-managed-apps-retry-2026-12-29.json').read_bytes())
        self.assertEqual(timeline['commit'], record['commit'])
        self.assertEqual(record['scenario'], 'space-test-managed-apps-retry-2026-12-29-result.json')
        data = (folder / record['scenario']).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), record['scenario_sha256'])
        self.assertEqual(timeline['scenario_sha256'], record['scenario_sha256'])
        scenario = json.loads(data)
        self.assertEqual((timeline['result'], scenario['result']), ('passed', 'passed'))
        self.assertEqual(scenario['after_rollback'], scenario['installed'])
        self.assertEqual(scenario['after_return'], scenario['updated'])
        self.assertTrue(scenario['kept_documents_across_rollback_and_removal'])
        self.assertTrue(scenario['profile_sentinels_after_removal'])
        low = record['install']
        high = record['update']
        prefix = low['retained_bytes']
        self.assertEqual((prefix, low['remaining_bytes'], high['retained_bytes']), (25755648, 76565372, 0))
        for item, size in [(low, 102321020), (high, 102821625)]:
            self.assertRegex(item['serial_sha256'], r'^[0-9a-f]{64}$')
            self.assertEqual(item['archive_bytes'], size)
            self.assertEqual(item['retained_bytes'] + item['remaining_bytes'], size)
        self.assertNotEqual(low['serial_sha256'], high['serial_sha256'])
        self.assertEqual(low['lines'], [
            f'NEKO_PACKAGE_ROUTE_FAILURE package=librewolf route=primary reason=network http=200 curl=28 bytes={prefix}',
            f'NEKO_PACKAGE_ROUTE_FAILURE package=librewolf route=secondary reason=http_unavailable http=503 curl=22 bytes={prefix}',
            f'NEKO_PACKAGE_FETCH package=librewolf route=packages http=206 bytes=102321020 file={replay.NAME} resumed={prefix}',
            f'NEKO_PACKAGE_VERIFIED package=librewolf source=download sha256={replay.PIN} signature=ok',
            'librewolf: 83 total files, 0 missing files'])
        self.assertEqual(high['lines'], [
            'NEKO_PACKAGE_FETCH package=librewolf route=primary http=200 bytes=102821625 '
            'file=librewolf-157.0.0_1-1-x86_64.pkg.tar.zst resumed=0',
            'NEKO_PACKAGE_STORED package=librewolf bytes=102821625',
            'NEKO_PACKAGE_VERIFIED package=librewolf source=download '
            'sha256=085638da291d7bf9a525cc69ea62447bfe6f313a435a891a2544dbf60641573a signature=ok'])

    def test_published_replays_separate_fixture_traffic_from_real_ranges(self):
        baseline = (replay.ROOT / replay.EARLIER).read_bytes()
        folder = replay.ROOT / 'docs/validation'
        guest = json.loads((folder / 'managed-librewolf-resume-2026-12-29.json').read_bytes())
        self.assertEqual(guest['result'], 'passed')
        self.assertEqual(guest['inputs'][replay.EARLIER], hashlib.sha256(baseline).hexdigest())
        self.assertEqual(guest['simulated'], ['primary_timeout', 'secondary_503'])
        for key, value in replay.verified(guest['events'], json.loads(baseline)).items():
            self.assertEqual(guest[key], value, key)
        self.assertEqual(guest['http_body_bytes'], 1723332)
        wine = json.loads((folder / 'archive-wine-resume-2026-12-29.json').read_bytes())
        self.assertEqual((wine['filename'], wine['size'], wine['sha256']), kit.OLDER_PACKAGES['wine-11.17-1'])
        self.assertEqual(wine['prefix'], 41631690)
        self.assertEqual(wine['reused_bytes'], wine['prefix'])
        self.assertEqual(wine['size'] - wine['reused_bytes'], 40254572)
        self.assertEqual([(t['simulated'], t['http'], t['curl'], t['offset'], t['bytes_after'])
                          for t in wine['attempts']], [(True, 200, 28, 0, wine['prefix']),
                                                      (False, 404, 22, wine['prefix'], wine['prefix']),
                                                      (False, 206, 0, wine['prefix'], wine['size'])])

    def test_require_the_whole_transaction_around_the_measured_prefix(self):
        baseline = json.loads((replay.ROOT / replay.EARLIER).read_bytes())
        old = baseline['lines']
        rows = ['NEKO_RESUME_SEED bytes=102321020 verified=1', old[1] + ' bytes=100597688',
                old[2] + ' bytes=100597688', old[3].replace('http=200', 'http=206') + ' resumed=100597688',
                old[4], 'NEKO_RESUME_GUEST_OK']
        self.assertEqual(replay.verified(rows, baseline)['http_body_bytes'], 1723332)
        retried = rows[:3] + ['NEKO_PACKAGE_RESTART package=librewolf route=packages http=200 curl=63',
                              old[3] + ' resumed=0'] + rows[4:]
        self.assertEqual(replay.verified(retried, baseline)['reused_bytes'], 0)
        for bad in [rows[:-1], list(reversed(rows)), [r.replace('signature=ok', 'signature=bad') for r in rows],
                    [r.replace('resumed=100597688', 'resumed=0') for r in rows], retried[1:]]:
            with self.assertRaises(RuntimeError):
                replay.verified(bad, baseline)


class Mirror(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        requested = self.headers.get('Range')
        self.server.transfers.append((self.path, requested))
        code = 200
        body = DATA
        if self.path == '/missing':
            self.send_error(404)
            return
        if self.path == '/drop':
            body = DATA[:SPLIT]
        elif requested and self.path in ('/range', '/bad'):
            code = 206
            body = DATA[SPLIT:]
            if self.path == '/bad':
                body = b'!' + body[1:]
        self.send_response(code)
        if code == 206:
            self.send_header('Content-Range', f'bytes {SPLIT}-{len(DATA)-1}/{len(DATA)}')
        self.send_header('Content-Length', str(len(DATA) if self.path == '/drop' else len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            # A client refusing a 200 response to a range need not read the file.
            pass
        self.close_connection = True


@unittest.skipUnless(shutil.which('curl') and shutil.which('openssl'), 'requires curl and OpenSSL')
class ArchiveRange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        crt, key = root / 'local.crt', root / 'local.key'
        subprocess.run(['openssl', 'req', '-new', '-x509', '-nodes', '-newkey', 'rsa:2048',
                        '-keyout', str(key), '-out', str(crt), '-days', '1', '-subj', '/CN=localhost',
                        '-addext', 'subjectAltName=IP:127.0.0.1'], check=True, timeout=30, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(crt, key)
        cls.server = HTTPServer(('127.0.0.1', 0), Mirror)
        cls.addClassCleanup(cls.server.server_close)
        cls.server.socket = tls.wrap_socket(cls.server.socket, server_side=True)
        thread = threading.Thread(target=cls.server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(cls.server.shutdown)
        cls.env = dict(CURL_CA_BUNDLE=str(crt), NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        cls.base = f'https://127.0.0.1:{cls.server.server_port}'

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.dest = Path(work.name) / 'bundle'
        self.server.transfers = []

    def download(self, *routes):
        with patch.dict(os.environ, self.env):
            snapshot.fetch(self.dest, [self.base + route for route in routes], SHA, len(DATA))

    def test_only_the_missing_suffix_is_requested_even_after_404(self):
        self.download('/drop', '/missing', '/range')
        self.assertEqual(self.dest.read_bytes(), DATA)
        span = f'bytes={SPLIT}-'
        self.assertEqual(self.server.transfers, [('/drop', None), ('/missing', span), ('/range', span)])

    def test_mirror_without_range_support_gets_one_fresh_request(self):
        self.download('/drop', '/full')
        self.assertEqual(self.dest.read_bytes(), DATA)
        self.assertEqual(self.server.transfers, [('/drop', None), ('/full', f'bytes={SPLIT}-'), ('/full', None)])

    def test_bad_suffix_never_enters_the_cache(self):
        with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
            self.download('/drop', '/bad', '/full')
        self.assertEqual(self.server.transfers, [('/drop', None), ('/bad', f'bytes={SPLIT}-')])
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def kit_download(self, *, corrupt=False, extra=0):
        name = 'demo-1-1-x86_64.pkg.tar.zst'
        entry = name, len(DATA) + extra, SHA
        routes = []
        curl = subprocess.run

        def redirect(command, **kwargs):
            self.assertEqual(command[0:2], ['curl', '-q'])
            self.assertEqual(command[command.index('--max-redirs') + 1], '4')
            self.assertEqual(command[-2], '--')
            self.assertFalse((self.dest.parent / name).exists())
            routes.append(command[-1])
            endpoint = ['/drop', '/bad' if corrupt else '/range'][len(routes) - 1]
            return curl(command[:-1] + [self.base + endpoint], **kwargs)

        with patch.dict(os.environ, self.env), patch.dict(kit.OLDER_PACKAGES, {'demo-1-1': entry}), \
                patch.object(subprocess, 'run', side_effect=redirect):
            target = kit.download(self.dest.parent, *entry)
            self.assertEqual(kit.download(self.dest.parent, *entry, offline=True), target)
        self.assertEqual(routes, [f'https://archive.archlinux.org/repos/{kit.OLDER}/extra/os/x86_64/{name}',
                                  f'https://umea.archive.pkgbuild.com/repos/{kit.OLDER}/extra/os/x86_64/{name}'])
        self.assertEqual(target.read_bytes(), DATA)
        self.assertEqual(target.stat().st_nlink, 1)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_windows_kit_resumes_a_reviewed_archive_and_reopens_it_offline(self):
        self.kit_download()
        self.assertEqual(self.server.transfers, [('/drop', None), ('/range', f'bytes={SPLIT}-')])

    def test_windows_kit_rejects_bad_suffix_before_publishing(self):
        with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
            self.kit_download(corrupt=True)
        self.assertEqual(list(self.dest.parent.iterdir()), [])
        self.assertEqual(len(self.server.transfers), 2)

    def test_windows_kit_checks_exact_size_even_if_the_hash_matches(self):
        with self.assertRaisesRegex(RuntimeError, 'size'):
            self.kit_download(extra=1)
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def guest(self, second, *, signature='good', mode='package', error=None):
        env = dict(os.environ, **self.env, LIBRARY=str(LIBRARY), SIZE=str(len(DATA)), SHA=SHA,
                   BASE=self.base, SECOND=second, MODE=mode, SIGNATURE=signature)
        p = subprocess.run(['bash', '-c', GUEST], cwd=self.dest.parent, env=env, text=True,
                           capture_output=True, timeout=20)
        dest = self.dest.parent / 'cache/demo-1-x86_64.pkg.tar.zst'
        if error:
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('NEKO_PACKAGE_ERROR code=' + error, p.stderr)
            self.assertFalse(any(dest.parent.iterdir()))
        else:
            self.assertEqual(p.returncode, 0, p.stderr)
            if mode == 'package':
                self.assertEqual(dest.read_bytes(), DATA)
                self.assertIn('signature=ok', p.stdout)
        self.assertEqual((self.dest.parent / 'keys').exists(),
                         error != 'download-checksum' and mode == 'package')
        return p.stdout

    @unittest.skipUnless(sys.platform == 'linux', 'guest helper needs GNU utilities')
    def test_guest_range_after_unavailable_mirror_and_detached_verification(self):
        output = self.guest('/missing')
        self.assertIn('http=206 bytes=' + str(len(DATA)), output)
        self.assertIn('resumed=' + str(SPLIT), output)
        span = f'bytes={SPLIT}-'
        self.assertEqual(self.server.transfers, [('/drop', None), ('/missing', span), ('/range', span)])

    @unittest.skipUnless(sys.platform == 'linux', 'guest helper needs GNU utilities')
    def test_guest_restarts_on_mirror_without_range(self):
        output = self.guest('/full')
        self.assertIn('resumed=0', output)
        self.assertEqual(self.server.transfers, [('/drop', None), ('/full', f'bytes={SPLIT}-'), ('/full', None)])

    @unittest.skipUnless(sys.platform == 'linux', 'guest helper needs GNU utilities')
    def test_guest_rejects_wrong_suffix_without_a_further_request(self):
        self.guest('/bad', error='download-checksum')
        self.assertEqual(self.server.transfers, [('/drop', None), ('/bad', f'bytes={SPLIT}-')])

    @unittest.skipUnless(sys.platform == 'linux', 'guest helper needs GNU utilities')
    def test_guest_resumed_file_still_requires_signature(self):
        self.guest('/range', signature='bad', error='signature_invalid')
        self.assertEqual(self.server.transfers, [('/drop', None), ('/range', f'bytes={SPLIT}-')])

    @unittest.skipUnless(sys.platform == 'linux', 'guest helper needs GNU utilities')
    def test_guest_does_not_resume_a_signature(self):
        self.guest('/full', mode='unpinned')
        self.assertEqual(self.server.transfers, [('/drop', None), ('/full', None)])
