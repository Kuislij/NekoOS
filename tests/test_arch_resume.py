"""Exercise real curl, TLS and range semantics on loopback only."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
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


SPLIT = 1024**2 + 3
DATA = bytes(range(256)) * 5000
SHA = hashlib.sha256(DATA).hexdigest()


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
