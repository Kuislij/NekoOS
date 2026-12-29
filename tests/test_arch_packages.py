"""Network-free tests of the exact archive helper installed in the VM."""
import base64
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_update


LIBRARY = Path(__file__).resolve().parents[1] / 'arch/airootfs/usr/local/lib/nekoos/packages.sh'
FILE = 'demo-1:2.0-1-any.pkg.tar.zst'
PAYLOAD = b'fixture'
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
SIGNATURE = base64.b64encode(b'proof').decode()
PLAN = f'demo {FILE} {DIGEST} core {len(PAYLOAD)} {SIGNATURE}'
HARNESS = r'''
set -euo pipefail
source "$LIBRARY"
pacman() {
    printf '%s\n' "$MESSAGE" >&2
    [[ "$PLAN_ERROR" == no ]] || return 1
    printf '%s\n' "$PLAN"
}
pacman-key() {
    printf 'key\n' >> calls
    [[ "$1" == --verify && "$(cat "$2")" == proof && "$(cat "$3")" == fixture ]]
}
df() { printf 'Avail\n%s\n' "$AVAILABLE"; }
curl() {
    local url="${!#}" out route reply speed
    [[ "$1" == -q ]]
    while (( $# )); do
        if [[ "$1" == --speed-limit ]]; then speed=$2; fi
        if [[ "$1" == --output ]]; then out=$2; break; fi
        shift
    done
    case "$url" in
        https://archive.archlinux.org/repos/2026/10/01/core/os/x86_64/*) route=primary; reply=$FIRST ;;
        https://umea.archive.pkgbuild.com/repos/2026/10/01/core/os/x86_64/*) route=secondary; reply=$SECOND ;;
        https://umea.archive.pkgbuild.com/packages/d/demo/*) route=packages; reply=$THIRD ;;
        *) return 2 ;;
    esac
    if [[ "$url" == *.sig ]]; then reply=$DETACHED; fi
    if [[ $reply == slow ]]; then
        # A recoverable, partial HTTP transfer on a large file. The last
        # resort on the same host must allow the original low rate.
        if [[ -s calls ]]; then
            [[ $speed == 1024 ]] || return 2
            reply=ok
        fi
    fi
    printf '%s\n' "$route" >> calls
    if [[ $reply == slow ]]; then
        [[ $speed == 170536 ]] || return 2
        printf fix > "$out"
        printf 200
        return 28
    fi
    [[ $speed == 1024 || $route == primary && "$url" != *.sig ]] || return 2
    case "$reply" in
        ok) if [[ "$url" == *.sig ]]; then printf proof; else printf fixture; fi > "$out"; printf 200 ;;
        damaged) printf changed > "$out"; printf 200 ;;
        timeout) printf partial > "$out"; printf 000; return 28 ;;
        cert) printf 000; return 60 ;;
        write) printf 000; return 23 ;;
        missing) printf 404; return 22 ;;
        busy) printf 503; return 22 ;;
        refused) printf 403; return 22 ;;
        redirect) printf 302 ;;
        *) return 2 ;;
    esac
}
neko_package_plan conf 2026/10/01 cache work "$SHARED"
'''


@unittest.skipUnless(sys.platform == 'linux', 'requires Linux/bash')
class PackageTests(unittest.TestCase):
    def test_manager_reports_machine_reason_without_parsing_localized_text(self):
        guest = Mock()
        guest.wait.side_effect = RuntimeError('failed')
        for code in ('network', 'not_found', 'space', 'signature_invalid', 'download-checksum'):
            guest.content.return_value = f'localized message\nNEKO_PACKAGE_ERROR code={code} package=tzdata\n'
            with self.assertRaisesRegex(RuntimeError, f'tzdata.*{code}'):
                arch_update.Manager.run_transaction(None, guest, ['fixture'])
        guest.content.return_value = 'untrusted text\nNEKO_PACKAGE_ERROR code=network package=;bad\n'
        with self.assertRaisesRegex(RuntimeError, '^failed$'):
            arch_update.Manager.run_transaction(None, guest, ['fixture'])

    def attempt(self, *, files=None, shared=None, error=None, **options):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / 'cache').mkdir()
            (root / 'work').mkdir()
            (root / 'calls').touch()
            if shared is not None:
                (root / 'shared').mkdir()
                for entry, content in shared.items():
                    (root / 'shared' / entry).write_bytes(content)
            for entry, data in (files or {}).items():
                path = root / 'cache' / entry
                if data is None:
                    path.symlink_to(root / 'outside')
                else:
                    path.write_bytes(data)
            env = dict(os.environ, LIBRARY=str(LIBRARY), PLAN=PLAN, FIRST='ok', SECOND='ok', THIRD='ok',
                       AVAILABLE=str(8 * 1024**3), DETACHED='ok', PLAN_ERROR='no', MESSAGE='pacman',
                       SHARED='shared' if shared is not None else '')
            result = subprocess.run(['bash', '-c', HARNESS], cwd=root, env={**env, **options},
                                    text=True, capture_output=True, timeout=10)
            if error is None:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('signature=ok', result.stdout)
                self.assertEqual((root / 'cache' / FILE).read_bytes(), PAYLOAD)
                self.assertEqual((root / 'cache' / (FILE + '.sig')).read_bytes(), b'proof')
                if shared is not None:
                    self.assertEqual((root / 'shared' / DIGEST).read_bytes(), PAYLOAD)
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('code=' + error + ' ', result.stderr)
                self.assertFalse((root / 'outside').exists())
                self.assertFalse(set(p.name for p in (root / 'cache').iterdir()) - (files or {}).keys())
            return (root / 'calls').read_text().splitlines()

    def test_shared_cache_rechecks_current_signature_and_matches_only_digest(self):
        self.assertEqual(self.attempt(shared={DIGEST: PAYLOAD}), ['key'])
        self.assertEqual(self.attempt(shared={'0' * 64: PAYLOAD, '.part-broken': b'partial'}), ['primary', 'key'])
        self.assertEqual(self.attempt(shared={DIGEST: b'corrupt'}, error='shared-checksum'), [])
        wrong = PLAN.replace(SIGNATURE, base64.b64encode(b'wrong').decode())
        self.assertEqual(self.attempt(shared={DIGEST: PAYLOAD}, PLAN=wrong, error='signature_invalid'), ['key'])

    def test_concurrent_publication_leaves_one_complete_object(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'archive').write_bytes(PAYLOAD)
            script = 'source "$1"; neko_save_download . "$2" archive'
            cmd = ['bash', '-c', script, 'test', str(LIBRARY), DIGEST]
            with subprocess.Popen(cmd, cwd=path, stderr=subprocess.DEVNULL) as first, \
                    subprocess.Popen(cmd, cwd=path, stderr=subprocess.DEVNULL) as second:
                self.assertEqual(sorted([first.wait(timeout=10), second.wait(timeout=10)]), [0, 1])
            self.assertEqual((path / DIGEST).read_bytes(), PAYLOAD)
            self.assertFalse(list(path.glob('.part-*')))

    def test_broken_copy_does_not_publish_partial_data(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            script = 'source "$1"; cp() { printf interrupted > "$3"; return 1; }; neko_save_download . "$2" archive'
            result = subprocess.run(['bash', '-c', script, 'test', str(LIBRARY), DIGEST], cwd=path)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(list(path.iterdir()))

    def test_numeric_transport_fallback_is_independent_of_pacman_text(self):
        for wording in ('', 'Новая формулировка ошибки', 'failed to commit transaction (failed to retrieve some files)'):
            with self.subTest(message=wording):
                self.assertEqual(self.attempt(MESSAGE=wording), ['primary', 'key'])
                self.assertEqual(self.attempt(FIRST='timeout', MESSAGE=wording), ['primary', 'secondary', 'key'])
                self.assertEqual(self.attempt(FIRST='busy', SECOND='missing', MESSAGE=wording),
                                 ['primary', 'secondary', 'packages', 'key'])
                self.assertEqual(self.attempt(PLAN_ERROR='yes', MESSAGE=wording, error='plan_failed'), [])

    def test_invalid_content_never_falls_through_to_another_mirror(self):
        for position, field in enumerate(('FIRST', 'SECOND', 'THIRD')):
            opts = {'FIRST': 'missing', 'SECOND': 'timeout', field: 'damaged'}
            self.assertEqual(self.attempt(error='download-checksum', **opts),
                             ['primary', 'secondary', 'packages'][:position + 1])
        for reply, error in (('cert', 'tls_trust'), ('write', 'local_write'), ('refused', 'transfer_refused'),
                             ('redirect', 'transfer_refused')):
            self.assertEqual(self.attempt(FIRST=reply, error=error), ['primary'])
        self.assertEqual(self.attempt(AVAILABLE='1', error='space'), [])

    def test_slow_initial_transfer_keeps_a_last_chance_on_one_working_mirror(self):
        large = PLAN.replace(' core 7 ', ' core 102321020 ')
        self.assertEqual(self.attempt(PLAN=large, FIRST='slow'), ['primary', 'secondary', 'key'])
        self.assertEqual(self.attempt(PLAN=large, FIRST='slow', SECOND='busy', THIRD='missing'),
                         ['primary', 'secondary', 'packages', 'primary', 'key'])
        self.assertEqual(self.attempt(PLAN=large, FIRST='slow', SECOND='cert', error='tls_trust'),
                         ['primary', 'secondary'])
        self.assertEqual(self.attempt(PLAN=large, FIRST='slow', SECOND='damaged', error='download-checksum'),
                         ['primary', 'secondary'])
        self.assertEqual(self.attempt(PLAN=large, FIRST='timeout', SECOND='busy', THIRD='missing',
                                      error='not_found'), ['primary', 'secondary', 'packages'])
        self.assertEqual(self.attempt(PLAN=large, AVAILABLE=str(512 * 1024**2 + 10), error='space'), [])

    def test_slow_fallback_keeps_the_prefix_and_does_not_repeat_forever(self):
        script = r'''
set -euo pipefail
source "$LIBRARY"
curl() {
    local url="${!#}" speed offset=0
    while (( $# )); do
        if [[ $1 == --speed-limit ]]; then speed=$2; fi
        if [[ $1 == --continue-at ]]; then offset=$2; fi
        shift
    done
    echo "$speed $offset" >> calls
    if [[ $url == https://umea.* ]]; then printf 503; return 22; fi
    if (( !offset )); then
        truncate -s 2097152 out
        printf 200
        return 28
    fi
    printf 206
    if [[ $COMPLETE == yes ]]; then truncate -s 16777216 out; else return 28; fi
}
neko_fetch_file 2026/10/01 core demo sample.pkg out 16777216 "$PIN" 16777216
'''
        digest = hashlib.sha256()
        for _ in range(16):
            digest.update(bytes(1024**2))
        for complete in ('yes', 'no'):
            with self.subTest(complete=complete), tempfile.TemporaryDirectory() as name:
                root = Path(name)
                env = dict(os.environ, LIBRARY=str(LIBRARY), PIN=digest.hexdigest(), COMPLETE=complete)
                result = subprocess.run(['bash', '-c', script], cwd=root, env=env,
                                        text=True, capture_output=True, timeout=8)
                self.assertEqual((root / 'calls').read_text().splitlines(), ['27963 0'] + ['1024 2097152'] * 3)
                if complete == 'yes':
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('resumed=2097152', result.stdout)
                    with (root / 'out').open('rb') as stream:
                        self.assertEqual(hashlib.file_digest(stream, 'sha256').digest(), digest.digest())
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('code=network', result.stderr)
                    self.assertFalse((root / 'out').exists())

    def test_cache_hit_still_requires_checksum_and_signature(self):
        pair = {FILE: PAYLOAD, FILE + '.sig': b'proof'}
        self.assertEqual(self.attempt(files=pair), ['key'])
        self.assertEqual(self.attempt(files={FILE: PAYLOAD}), ['key'])
        for entry, data, error, calls in ((FILE, None, 'unsafe_cache', []), (FILE, b'broken', 'cache-checksum', []),
                                          (FILE + '.sig', None, 'unsafe_cache', []),
                                          (FILE + '.sig', b'', 'signature_missing', []),
                                          (FILE + '.sig', b'other', 'signature_invalid', ['key'])):
            self.assertEqual(self.attempt(files={**pair, entry: data}, error=error), calls)

    def test_missing_and_invalid_detached_signatures(self):
        unsigned = PLAN.replace(SIGNATURE, '(null)')
        self.assertEqual(self.attempt(PLAN=unsigned), ['primary', 'primary', 'key'])
        self.assertEqual(self.attempt(PLAN=unsigned, DETACHED='missing', error='signature_missing'),
                         ['primary', 'primary', 'secondary', 'packages'])
        self.assertEqual(self.attempt(PLAN=unsigned, DETACHED='damaged', error='signature_invalid'),
                         ['primary', 'primary', 'key'])
        self.assertEqual(self.attempt(PLAN=PLAN.replace(SIGNATURE, '???'), error='signature_encoding'), ['primary'])

    def test_invalid_plan_does_not_initiate_transfers(self):
        for size in ('0777', '-1', '+2', '1+1', '9' * 13, 'nan'):
            with self.subTest(size=size):
                self.assertEqual(self.attempt(PLAN=PLAN.replace(' core 7 ', f' core {size} '),
                                              error='invalid_plan'), [])
        for bad in (PLAN.replace('demo ', '../demo '), PLAN.replace(FILE, 'demo-/bad.pkg.tar.zst'),
                    PLAN.replace('core', 'unknown'), PLAN.replace(DIGEST, 'x' * 64), PLAN + ' extra'):
            self.assertEqual(self.attempt(PLAN=bad, error='invalid_plan'), [])
