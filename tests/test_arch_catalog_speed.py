"""Replay the catalogue workload without requiring GTK or a system image."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/apps')]
import arch_catalog_guest as probe
import arch_catalog_speed as bench
import arch_catalog_report as report
import neko_apps as apps


class InstalledCatalogue(unittest.TestCase):
    def test_managed_plans_match_cli_guest_and_recovered_window(self):
        import arch_peak_report as peak
        folder = ROOT / 'docs/validation'

        def result(name):
            prefix = f'space-test-managed-{name}-2026-12-29'
            host = peak.replay(folder / (prefix + '.json'), peak.validate, peak.verify_sources, False)
            path = folder / (prefix + '-result.json')
            peak.attach_scenario(host, path)
            self.assertTrue(host['windows_complete'])
            self.assertEqual(host['scan_errors'], 0)
            return json.loads(path.read_bytes())

        cli = result('apps-retry')
        xfce = result('center-plans')
        window = result('window-graphical')
        for layer in (xfce, window):
            for key in ('application', 'base_sha256', 'installed', 'updated'):
                self.assertEqual(layer[key], cli[key], key)
            for key, sha in layer['inputs_sha256'].items():
                if key in cli['inputs_sha256']:
                    self.assertEqual(sha, cli['inputs_sha256'][key], key)
        self.assertEqual(xfce['observed_plans'], window['observed_plans'])
        first = window['observed_plans']['install']
        self.assertEqual(first['operation'], 'update')
        self.assertEqual(first['before_sha256'], cli['installed']['PACKAGES'])
        self.assertEqual(first['after_sha256'], cli['updated']['PACKAGES'])
        self.assertEqual(first['version'], cli['updated_version'])
        self.assertEqual(first['application_download_bytes'], 102821625)
        self.assertEqual(first['download_bytes'], 268597417)
        self.assertEqual(window['observed_plans']['update']['download_bytes'], 0)
        self.assertEqual(window['after_rollback'], cli['installed'])
        self.assertEqual(window['return'], cli['updated'])
        self.assertEqual(window['after_removal'], cli['after_removal'])
        self.assertEqual(window['automatic_recovery'], 'desktop_not_ready')

    def test_published_desktop_and_cli_use_the_same_image_package_and_client(self):
        import arch_peak_report as peak
        folder = ROOT / 'docs/validation'

        def path(name):
            return folder / (name + '-2026-12-29.json')

        center = json.loads(path('catalog-xfce').read_bytes())
        archives = json.loads(path('catalog-archives').read_bytes())
        install = folder / 'space-test-apps-install-2026-12-29-guest.json'
        cli = json.loads(install.read_bytes())
        for data in (center, archives, cli):
            self.assertEqual(data['result'], 'passed')
        self.assertEqual(archives['system_sha256'], center['system_sha256'])
        self.assertEqual(center['system_sha256'], cli['base_sha256'])
        for name, digest in cli['inputs_sha256'].items():
            self.assertEqual(center['inputs_sha256'][name], digest, name)
        self.assertEqual(center['viewer'], cli['package'])
        self.assertEqual(center['pin'], dict(id='org.xfce.ristretto', provider='arch',
                         version=cli['package'].split()[1], default_cancel=True, after_install=True,
                         after_remove=True, unpin=True))
        self.assertEqual(center['network']['http_status'], 200)
        self.assertEqual([r['curl_exit'] for r in center['network']['previous_failures']], [28])
        for key in ('restored_packages', 'user_document_preserved', 'launched_before_and_after_reboot',
                    'polkit_approved', 'polkit_cancelled', 'offline_retry'):
            self.assertIs(center[key], True, key)
        for key in ('modified_partial_file_preserved', 'retried_after_reboot', 'reopened_file_offline_uefi',
                    'removed_without_changing_explicit_packages_or_user_file'):
            self.assertIs(cli[key], True, key)
        self.assertEqual(archives['files'], archives['reopened'])
        self.assertEqual([(r['format'], r['game_mode']) for r in archives['files']], [('zip', 0o644), ('7z', 0o644)])
        host = peak.validate(json.loads(path('space-test-apps-install').read_bytes()))
        ui = peak.validate(json.loads(path('space-test-center-pins').read_bytes()))
        self.assertEqual(host['commit'], ui['commit'])
        self.assertEqual((host['job'], ui['job']), ('test-apps', 'test-center'))
        peak.attach_guest(host, install)
        self.assertEqual(len(host['guest_points']), 7)


class CatalogWorkload(unittest.TestCase):
    def test_owner_prototype_accepts_exactly_one_successful_untranslated_answer(self):
        path = Path('/usr/share/applications/thunar.desktop')
        reply = f'{path} is owned by thunar 4.20.10-1\n'.encode()
        with mock.patch.object(subprocess, 'run') as command:
            for output, code, stderr, valid in (
                    (reply, 0, b'', True), (reply, 1, b'', False), (reply, 0, b'warning', False),
                    (reply + reply, 0, b'', False), (reply.replace(b'by thunar', b'by mousepad'), 0, b'', False),
                    (reply.replace(b'10-1', b'10-2'), 0, b'', False),
                    (reply.replace(b'thunar.desktop', b'other.desktop'), 0, b'', False)):
                command.return_value = subprocess.CompletedProcess([], code, output, stderr)
                self.assertIs(probe.owner_prototype(path, 'thunar', '4.20.10-1'), valid)
                self.assertEqual(command.call_args.args[0],
                                 ['/usr/bin/pacman', '-Qo', '--color', 'never', '--', str(path)])
                self.assertEqual(command.call_args.kwargs['env']['LC_ALL'], 'C')
        with self.assertRaises(ValueError):
            bench.run(1, False, 180, owners=True)

    def test_owner_experiment_does_not_depend_on_the_historical_ui(self):
        with mock.patch.object(bench, 'baseline', side_effect=AssertionError):
            script = bench.prepare({str(p): 'a' * 64 for p in bench.INPUTS}, True, owners=True)
            self.assertNotIn('build baseline', script)
            self.assertIn('build trial', script)
            self.assertIn('prepare owners', script)

    def test_fixed_extension_keeps_the_real_rows_and_uses_unique_names(self):
        packages = {f'qa-{i}': f'2.{i}-1' for i in range(probe.ROWS)}
        packages.update({name: '1.0-1' for name, file in apps.LAUNCHERS.values()})
        with mock.patch.object(apps, 'local_snapshot', return_value=apps.arch_app.SNAPSHOT):
            current = apps.local_catalog()
            expanded, names = probe.expand(apps, packages)
            other = probe.expand(apps, dict(reversed(list(packages.items()))))
            self.assertEqual((expanded, names), other)
            self.assertEqual(expanded['applications'][:len(current['applications'])], current['applications'])
            self.assertEqual(len(names), probe.ROWS)
            self.assertFalse(set(names) & set(apps.LAUNCHERS))
            self.assertEqual(len({name for name, file in names.values()}), probe.ROWS)
            with self.assertRaises(RuntimeError):
                probe.expand(apps, {})

    def test_pairing_changes_order_without_mixing_users_or_queries(self):
        rows = list(bench.workload(2, True))
        self.assertEqual(len(rows), 8)
        self.assertEqual([row[1:] for row in rows[:4]], [row[1:] for row in rows[7:3:-1]])
        self.assertEqual(list(bench.workload(1, False)), [(0, 'native', 'trial'), (0, 'expanded', 'trial')])

    def test_bad_arguments_are_refused_before_any_guest_boot(self):
        with mock.patch.object(bench.vm, 'verify_images') as boot:
            for pairs, tag, timeout in [(0, 'ok', 10), (31, 'ok', 10), (5, '../bad', 10), (5, 'ok', 0)]:
                with self.assertRaises(ValueError):
                    bench.run(pairs, True, timeout, tag=tag)
            boot.assert_not_called()
        usage = subprocess.check_output(['bash', 'os', 'arch', 'measure', 'catalog', '--help'], cwd=ROOT, timeout=15)
        for flag in (b'--compare', b'--pairs', b'--tag', b'--timeout'):
            self.assertIn(flag, usage)

    def test_pair_summary_compares_the_last_selection_and_preserves_a_regression(self):
        def fake(number, size, variant):
            final = 100 if variant == 'baseline' else [30, 50, 70, 130][number]
            plans = 12 if variant == 'baseline' else 2
            return dict(pair=number, workload=size, variant=variant, scope_peak_bytes=27, scope_cpu_us=78,
                        stale_frames=0,
                        paints={str(step): dict(id=name, version='1', from_first_us=950,
                                                from_last_us=final if step == 5 else 20,
                                                requests=plans if step == 5 else 0)
                                for step, name in probe.SEQUENCE.items()},
                        processes={'client': plans}, by_step={'5': dict(client=plans, pacman=plans, children=2*plans)})

        runs = [fake(*info) for info in bench.workload(4, True)]
        result = bench.summarize(runs, 4, True)
        burst = result['expanded']['burst_us']
        self.assertEqual(burst['wins'], 3)
        self.assertEqual(burst['trial'], dict(median=60, p95=130))
        self.assertEqual(burst['paired_saved_median'], 40)
        self.assertEqual(result['native']['burst_plans']['paired_saved_median'], 10)
        with self.assertRaises(ValueError):
            bench.summarize(list(reversed(runs)), 4, True)
        runs[3]['paints']['8']['version'] = '2'
        with self.assertRaises(ValueError):
            bench.summarize(runs, 4, True)

    def test_missing_late_paint_reordered_answers_and_incomplete_counts_fail(self):
        expected = {name: str(n) for n, name in enumerate(sorted(set(probe.SEQUENCE.values())))}
        frames = [f'NEKO_CATALOG_PAINT {stage} {identity} {expected[identity]} 1201 1200 {count}'
                  for (stage, identity), count in zip(probe.SEQUENCE.items(), [2, 1, 1, 1, 12, 2, 0])]
        steps = [0, 0, 1, 2, 3] + [5] * 12 + [6, 7]
        calls = [dict(stage=step, pacman=1, vercmp=0, other=0, operation='overview' if i == 0 else 'plan')
                 for i, step in enumerate(steps)]
        report = probe.parse('\n'.join(frames), calls, expected)
        self.assertEqual(report['processes']['children'], 38)
        self.assertEqual(report['by_step']['5']['pacman'], 12)
        self.assertEqual(report['paints']['8']['id'], probe.DOCUMENT)
        self.assertEqual(json.loads(json.dumps(report)), report)
        for bad in (frames[:-1], list(reversed(frames)), frames + [frames[-1]],
                    frames[:-1] + [frames[-1].replace(probe.DOCUMENT, probe.VIEWER)],
                    [frames[0].replace('1201', '21')] + frames[1:]):
            with self.assertRaises(RuntimeError):
                probe.parse('\n'.join(bad), calls, expected)
        with self.assertRaises(RuntimeError):
            probe.parse('\n'.join(frames), calls[:-1], expected)


def fixture(owners=False):
    versions = {name: str(n) for n, name in enumerate(sorted(set(probe.SEQUENCE.values())))}
    runs = []
    for pair, size, variant in bench.workload(2, True):
        requests = 12 if not owners and variant == 'baseline' else 2
        counts = [2, 1, 1, 1, requests, 2, 0]
        text = '\n'.join(f'NEKO_CATALOG_PAINT {stage} {identity} {versions[identity]} 910 170 {count}'
                         for (stage, identity), count in zip(probe.SEQUENCE.items(), counts))
        checks = 1 if owners and variant == 'trial' else 2
        calls = [dict(stage=step, pacman=checks, vercmp=0, other=0, operation='overview' if i == 0 else 'plan')
                 for i, step in enumerate([0, 0, 1, 2, 3] + [5] * requests + [6, 7])]
        item = probe.parse(text, calls, versions)
        runs.append(dict(pair=pair, workload=size, variant=variant, scope_peak_bytes=200, scope_cpu_us=100,
                         maxrss_kib=1, stale_frames=0, **item))
    digest = 'a' * 64
    metadata = dict(versions=versions, native_rows=4, expanded_rows=4 + probe.ROWS, fixture_sha256=digest)
    if owners:
        metadata['owners'] = dict(cases={'a': 4, 'b': 4, 'c': 4})
    return dict(format=1, scenario='catalog', source_dirty=False, result='passed', pairs=2, compare=True,
                experiment='owners' if owners else 'selection', commit='a' * 40,
                machine=dict(network='none', guest_idle_seconds=6), runs=runs, fixture=metadata,
                inputs_sha256={str(p): digest for p in bench.INPUTS}, system_sha256=digest,
                packages_sha256=digest, reference_sha256=None if owners else bench.BASE_SHA,
                compiler={key: dict(needed=['[libc.so.6]'], time_us=2, installed_bytes=3)
                          for key in (('trial',) if owners else ('trial', 'baseline'))},
                summary=bench.summarize(runs, 2, True))


class CatalogReplay(unittest.TestCase):
    def test_paired_gtk_and_owner_reports_are_replayable_from_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'data.json'
            for owners in (True, False):
                data = fixture(owners)
                path.write_text(json.dumps(data))
                raw = subprocess.check_output(['bash', 'os', 'arch', 'measure', 'catalog-report', path, '--json'],
                                              cwd=ROOT, timeout=15)
                result = json.loads(raw)
                self.assertEqual(result['summary'], data['summary'])
                self.assertEqual(result['runs'], 8)
                self.assertFalse(result['checked_git'])

    def test_rejects_bad_frames_omissions_and_impossible_totals(self):
        data = fixture()
        for path, value in [
                (('source_dirty',), True), (('commit',), '--help'), (('format',), True),
                (('machine', 'network'), 'online'), (('reference_sha256',), '0' * 64),
                (('runs', 1, 'stale_frames'), 1), (('runs', 2, 'pair'), True),
                (('runs', 2, 'by_step', '6', 'children'), 0),
                (('runs', 1, 'paints', '7', 'requests'), 1),
                (('runs', 0, 'paints', '2', 'version'), 'wrong'),
                (('runs', 0, 'paints', '3', 'from_first_us'), -1),
                (('runs', 0, 'processes', 'other'), 5),
                (('fixture', 'expanded_rows'), 100), (('runs',), data['runs'][:-1]),
                (('summary', 'expanded', 'burst_plans', 'wins'), 0)]:
            with self.subTest(path=path):
                changed = copy.deepcopy(data)
                item = changed
                for key in path[:-1]:
                    item = item[key]
                item[path[-1]] = value
                with self.assertRaises(ValueError):
                    report.validate(changed)

    def test_replay_the_two_published_desktop_series(self):
        digest = None
        for tag, experiment in (('picks', 'selection'), ('owners', 'owners')):
            data = json.loads((ROOT / f'docs/validation/catalog-{tag}-2026-12-29.json').read_bytes())
            result = report.validate(data)
            self.assertEqual((result['experiment'], result['pairs'], result['runs']), (experiment, 6, 24))
            self.assertTrue(result['compare'])
            current = (data['commit'], data['system_sha256'], data['packages_sha256'],
                       data['fixture']['fixture_sha256'], data['compiler']['trial']['needed'])
            if digest is not None:
                self.assertEqual(current, digest)
            digest = current
            for size in ('native', 'expanded'):
                actual = result['summary'][size]
                self.assertEqual(actual['stale_frames']['trial']['p95'], 0)
                self.assertLess(actual['burst_pacman']['trial']['median'],
                                actual['burst_pacman']['baseline']['median'])
            if tag == 'picks':
                self.assertEqual(data['compiler']['baseline']['needed'], data['compiler']['trial']['needed'])

    def test_owner_replay_rejects_unpaired_comparison_and_wrong_process_counts(self):
        data = fixture(True)
        data['compare'] = False
        with self.assertRaises(ValueError):
            report.validate(data)
        data = fixture(True)
        data['runs'][1]['variant'] = 'baseline'
        with self.assertRaisesRegex(ValueError, 'владельца'):
            report.validate(data)


if __name__ == '__main__':
    unittest.main()
