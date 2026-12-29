"""A desktop pass, a default route and the external web probe are different facts."""
from contextlib import redirect_stderr
import io
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_vm as vm
import arch_network_test as qa
import arch_center_test as center
import arch_update as update


class StrictNetworkTests(unittest.TestCase):
    def setUp(self):
        self.guest = Mock(deadline=vm.time.monotonic() + 180)

    def failure(self, code, **changes):
        data = dict(network_manager='active', ipv4_route='present', https='unavailable',
                    http_status=None, curl_exit=code)
        data.update(changes)
        return vm.NetworkUnavailable(data, 'probe failed')

    def test_strict_retry_keeps_failures_visible(self):
        first = self.failure(28)
        second = self.failure(6)
        ok = dict(first.result, https='ready', http_status=200, curl_exit=0)
        with patch.object(vm, 'check_network', side_effect=[first, second, ok]) as run, \
                patch.object(vm.time, 'sleep') as sleep:
            result = vm.check_network_with_retries(self.guest)
        self.assertEqual(result, dict(ok, previous_failures=[first.result, second.result]))
        self.assertEqual(run.call_args_list, [call(self.guest, strict=True)] * 3)
        self.assertEqual(sleep.call_args_list, [call(1), call(2)])

    def test_failures_are_bounded_by_attempts_and_remaining_time(self):
        for remaining, expected in ((300, 3), (2, 1)):
            self.guest.deadline = vm.time.monotonic() + remaining
            with patch.object(vm, 'check_network', side_effect=[self.failure(7)] * 3) as run, \
                    patch.object(vm.time, 'sleep'), self.assertRaises(vm.NetworkUnavailable):
                vm.check_network_with_retries(self.guest)
            self.assertEqual(run.call_count, expected)

    def test_tls_and_other_errors_fail_immediately(self):
        for error in (self.failure(60), self.failure(22, http_status=503), self.failure(28, http_status=200),
                      self.failure(6, network_manager='inactive'), self.failure(7, ipv4_route='missing'),
                      RuntimeError('invalid probe')):
            with patch.object(vm, 'check_network', side_effect=error) as run, \
                    patch.object(vm.time, 'sleep') as sleep, self.assertRaises(RuntimeError):
                vm.check_network_with_retries(self.guest)
            run.assert_called_once_with(self.guest, strict=True)
            sleep.assert_not_called()

    def test_center_retries_only_the_probe_before_showing_install(self):
        error = self.failure(28)
        ok = dict(error.result, https='ready', http_status=200, curl_exit=0)
        with patch.object(vm, 'check_network', side_effect=[error, ok]) as run, \
                patch.object(vm.time, 'sleep'):
            network = center.exercise(self.guest, 'install', Path('/unused'))
        self.assertEqual(network, dict(ok, previous_failures=[error.result]))
        self.assertEqual(run.call_args_list, [call(self.guest, strict=True)] * 2)
        stages = [c.args[1] for c in self.guest.check.call_args_list]
        self.assertEqual(stages.count('NEKO_CENTER_INSTALLED'), 1)

    def test_center_does_not_open_install_after_certificate_failure(self):
        with patch.object(vm, 'check_network', side_effect=self.failure(60)), \
                self.assertRaises(vm.NetworkUnavailable):
            center.exercise(self.guest, 'install', Path('/unused'))
        self.guest.check.assert_called_once_with(vm.DESKTOP_CHECK, 'NEKO_CENTER_DESKTOP')


class NetworkTests(unittest.TestCase):
    def probe(self, manager=0, route=True, code=0, status='200', blocked=False):
        fixture = '''
set -euo pipefail
sleep() { :; }
systemctl() { return @MANAGER@; }
ip() { echo '@ROUTE@'; }
ls() { echo '@INTERFACE@'; }
curl() {
    printf '%s' '@STATUS@'
    echo "$*" >&2
    return @CODE@
}
'''.replace('@MANAGER@', str(manager)).replace('@ROUTE@', 'default via 10.0.2.2' if route else '')
        fixture = fixture.replace('@INTERFACE@', 'eth0' if route else 'lo')
        fixture = fixture.replace('@STATUS@', status).replace('@CODE@', str(code))
        result = subprocess.run(['bash', '-c', fixture + vm.network_probe('STAMP', blocked=blocked)],
                                text=True, capture_output=True, check=True, timeout=3)
        return vm.network_result(result.stdout, 'STAMP'), result.stderr

    def test_graphical_readiness_does_not_invoke_a_network_probe(self):
        for script in (vm.DESKTOP_CHECK, update.BOOT_CHECK):
            for fragment in ('curl ', 'ip -4 route', 'NetworkManager.service', 'https://'):
                self.assertNotIn(fragment, script)

    def test_strict_tls_handshake_allowance_does_not_slow_the_desktop_probe(self):
        for strict, connection, total in ((True, 15, 30), (False, 5, 8)):
            probe = vm.network_probe('STAMP', strict=strict)
            self.assertIn(f'--connect-timeout {connection} --max-time {total}', probe)
            self.assertIn("--proto '=https'", probe)
            self.assertNotIn('--insecure', probe)
            self.assertNotIn('--resolve', probe)

    def test_no_route_skips_https_and_still_blocks_release(self):
        result, calls = self.probe(route=False)
        self.assertEqual(calls, '')
        self.assertEqual(result['https'], 'skipped')
        self.assertIsNone(result['curl_exit'])
        self.assertIsNone(result['http_status'])
        qa.verify_case('offline', result)
        with self.assertRaisesRegex(RuntimeError, 'маршрута'):
            vm.require_network(result)

    def test_site_failure_preserves_working_local_network(self):
        for code, http in ((6, '000'), (7, '000'), (28, '000'), (60, '000'), (22, '503'), (0, '301')):
            result, _ = self.probe(code=code, status=http)
            self.assertEqual(result['ipv4_route'], 'present')
            self.assertEqual(result['https'], 'unavailable')
            self.assertEqual(result['curl_exit'], code)
            with self.assertRaisesRegex(RuntimeError, 'HTTPS'):
                vm.require_network(result)

    def test_a_valid_https_response_cannot_hide_a_manager_failure(self):
        result, _ = self.probe(manager=3)
        self.assertEqual(result['https'], 'ready')
        with self.assertRaisesRegex(RuntimeError, 'NetworkManager'):
            vm.require_network(result)

    def test_redirect_is_limited_to_the_fixture_and_local_curl_config_is_disabled(self):
        passed, calls = self.probe()
        vm.require_network(passed)
        self.assertTrue(calls.startswith('-q '))
        self.assertNotIn('--resolve', calls)
        self.assertNotIn('--insecure', calls)
        failed, calls = self.probe(code=7, status='000', blocked=True)
        self.assertIn('--resolve archlinux.org:443:127.0.0.1', calls)
        qa.verify_case('site-down', failed)

    def test_ambiguous_stale_or_inconsistent_results_fail_closed(self):
        line = 'STAMP active present ready 200 0'
        for bad in ('', line.replace('STAMP', 'OLD'), line + '\n' + line,
                    line.replace('200', '503'), line.replace('present', 'missing'),
                    line.replace('ready 200', 'skipped 000'), line + ' extra'):
            with self.assertRaises(RuntimeError):
                vm.network_result(bad, 'STAMP')

    def test_probe_cannot_accept_a_previous_result(self):
        guest = Mock()
        guest.content.return_value = 'NEKO_NET_previous active present ready 200 0'
        with self.assertRaises(RuntimeError):
            vm.check_network(guest)
        self.assertIn('NEKO_PROBED_', guest.check.call_args.args[1])

    def test_invalid_cli_combinations_fail_before_build_or_disk_access(self):
        for args in (['run', '--require-https'], ['test', '--offline', '--require-https'],
                     ['test', '--network-cases', '--uefi'], ['test', '--profile', 'existing']):
            with patch.object(sys, 'argv', ['arch_vm.py', *args]), patch.object(vm, 'ensure_images') as build, \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                vm.main()
            self.assertEqual(result.exception.code, 2)
            build.assert_not_called()
