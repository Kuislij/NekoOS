"""A session comparison needs real input, matched tasks and an observed load."""
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_session as session
import arch_session_guest as probe


def sample():
    windows, turns, keys = [], [], {}
    for step in session.latency.STAGES:
        busy = step == 'loaded'
        windows.append(dict(stage=step, interval_ms=5000, cpu_busy_pct=51 if busy else 3,
                            memory_available_bytes=800_000_000 - (session.HOLD if busy else 0),
                            memory_used_bytes=234 + (session.HOLD if busy else 0), swap_used_bytes=0,
                            active_cpu_ticks={'gzip': 425} if busy else {},
                            disk_read_bytes=256, disk_written_bytes=0,
                            wakeups=1010, matched_tasks=55, wakeup_interval_ms=5050))
        turns.append(dict(stage=step, window_ms=50, document_ms=67, cpu_busy_pct=70 if busy else 15))
        keys[step] = list(range(1, 21))
    desktop = dict(shell_ms=36, autostart_thunar_ms=38, input_ms=44, folder_ms=51, navigation_ms=5)
    guest = dict(desktop=desktop, network_manager='active', interfaces=['lo'], default_route=False,
                 pressure_bytes=session.HOLD, chain=['graphical.target', 'lightdm.service'],
                 observations=windows, turns=turns)
    return dict(host_events_ms=dict(zip(session.EVENTS, (39, 49, 50, 59, 64))), guest=guest,
                input_roundtrip_ms=keys, network='offline', profile='baseline', phase='fresh', pair=1)


class SessionTests(unittest.TestCase):
    def test_virtual_initrd_rebuild_is_confined_to_the_qa_guest(self):
        trial = ROOT / session.IMAGE_PROBE
        text = trial.read_text()
        self.assertIn('test "$0" = /run/neko-session-image.sh', text)
        self.assertIn('test "$(findmnt -rn -o SOURCE /)" = /dev/vda3', text)
        self.assertIn('cmp /etc/mkinitcpio.conf "$work/settings"', text)
        self.assertIn('HOOKS=(base systemd modconf keyboard fsck)', text)
        self.assertNotIn(session.IMAGE_PROBE, session.inputs('immediate'))
        self.assertIn(session.IMAGE_PROBE, session.inputs('vm-initrd'))
        self.assertEqual(session.configure('vm-initrd'), session.configure('baseline'))
        self.assertEqual(list(session.plan('offline', 'vm-initrd', 1)),
                         [(1, 'offline', 'baseline'), (1, 'offline', 'vm-initrd')])
        with self.assertRaises(ValueError):
            session.bench.prepare(None, None, None, 'vm-initrd', 0, session_images={})
        subprocess.run(['bash', '-n', trial], check=True)

    def test_inventory_reads_both_cpio_archives_and_only_the_current_kernel(self):
        helper = ROOT / session.IMAGE_PROBE
        command = '''
            set -eo pipefail
            source "$1"
            lsinitcpio() {
                if [[ " $* " != *" --cpio "* ]]; then cat early; fi
                cat main
            }
            session_module_count image 7.2.7-arch1-1 builtin
        '''
        with tempfile.TemporaryDirectory() as work:
            def inventory():
                return subprocess.run(['bash', '-c', command, 'probe', helper],
                                      cwd=work, text=True, capture_output=True)

            early = Path(work) / 'early'
            main = Path(work) / 'main'
            prefix = 'usr/lib/modules/7.2.7-arch1-1/kernel/'
            Path(work, 'builtin').write_text(''.join(f'kernel/{name}.ko\n' for name in (
                'virtio_pci', 'virtio_blk', 'usbhid', 'xhci-pci', 'ext4', 'virtio_scsi',
                'sd_mod', 'ahci', 'ata_piix')))
            early.write_text(''.join(prefix + f'drivers/{name}.ko.zst\n' for name in (
                'virtio_net', 'virtio-gpu', 'virtio_input', 'vfat', 'nvme', 'usb-storage', 'uas')))
            main.write_text('usr/lib/systemd/systemd\nusr/bin/e2fsck\n' + prefix + 'fs/example.ko\n')
            valid = inventory()
            self.assertEqual((valid.returncode, valid.stdout), (0, '8\n'), valid.stderr)
            # A directory, a module of the wrong kernel and a similarly named
            # driver cannot stand in for the missing network driver.
            wrong = early.read_text().replace(prefix + 'drivers/virtio_net.ko.zst',
                                              'usr/lib/modules/old/kernel/drivers/virtio_net.ko.zst')
            early.write_text(wrong + prefix + 'virtio_net/\n' + prefix + 'virtio_net_extra.ko\n')
            absent = inventory()
            self.assertNotEqual(absent.returncode, 0)
            self.assertIn('virtio_net', absent.stderr)
            main.write_text('usr/lib/systemd/systemd\n' + prefix + 'virtio_net.ko.xz\n')
            self.assertNotEqual(inventory().returncode, 0)

    def test_kernel_and_initrd_must_use_the_same_clock(self):
        raw = 'UserspaceTimestampMonotonic=24000\nInitRDTimestampMonotonic=13300\n'
        row = sample()
        row['guest']['boot_markers'] = probe.boot_markers(lambda *_: raw)
        result = session.metrics(row)
        self.assertAlmostEqual(result['kernel_ms'], 13.3)
        self.assertAlmostEqual(result['initrd_ms'], 10.7)
        self.assertAlmostEqual(result['userspace_to_shell_ms'], 12)
        row['guest']['boot_markers']['userspace_start_us'] += 1
        with self.assertRaisesRegex(ValueError, 'boot timing'):
            session.metrics(row)
        for invalid in ('0', '24000', '25000'):
            with self.assertRaisesRegex(RuntimeError, 'initramfs'):
                probe.boot_markers(lambda *_: raw.replace('13300', invalid))

    def test_same_kernel_and_parent_with_distinct_boot_images(self):
        source = '1' * 64
        baseline = f'NEKO_SESSION_IMAGE baseline linux {source} {"2"*64} 635400 801 798'
        trial = f'NEKO_SESSION_IMAGE vm-initrd linux {source} {"3"*64} 435920 370 475'
        images = {'baseline': session.image_result(baseline, 'baseline', source),
                  'vm-initrd': session.image_result(trial, 'vm-initrd', source)}
        session.verify_images(images)
        for bad in (trial + '\n' + trial, baseline, trial.replace(source, '4'*64), trial.replace(' 370 ', ' 0 ')):
            with self.assertRaises(ValueError):
                session.image_result(bad, 'vm-initrd', source)
        for change in (dict(modules=801), dict(kernel='other'), dict(original_sha256='5'*64),
                       dict(sha256='2'*64), dict(size_bytes=-1), dict(build_ms=True)):
            with self.assertRaises(ValueError):
                session.verify_images({**images, 'vm-initrd': {**images['vm-initrd'], **change}})
        with self.assertRaises(ValueError):
            session.verify_images(images, [{'guest': {'kernel': 'linux'}}])

    def test_orders_are_balanced_across_reboots_and_networks(self):
        plan = list(session.plan('both', 'immediate', 2))
        self.assertEqual(len(plan), 8)
        self.assertEqual(plan[:2], [(1, 'offline', 'baseline'), (1, 'offline', 'immediate')])
        self.assertEqual(plan[-2:], [(2, 'offline', 'immediate'), (2, 'offline', 'baseline')])
        self.assertEqual(list(session.plan('online', 'baseline', 1)), [(1, 'online', 'baseline')])
        for option in [('both', 'baseline', 0), ('custom', 'baseline', 5), ('online', 'other', 3)]:
            with self.assertRaises(ValueError):
                list(session.plan(*option))

    def test_separate_timings_and_observation_intervals(self):
        row = sample()
        values = session.metrics(row)
        self.assertEqual(values['folder_ms'], 64)
        self.assertEqual(values['files_after_shell_ms'], 2)
        self.assertEqual(values['idle_wakeups_per_s'], 200.0)
        self.assertEqual(values['loaded_input_p95_ms'], 19)
        self.assertEqual(values['recovered_document_ms'], 67)
        self.assertEqual(session.summary([row]), {'offline/fresh/baseline': values})

    def test_paired_decision_requires_consistent_savings_and_no_load_regression(self):
        rows = []
        for n, link, profile in session.plan('both', 'immediate', 5):
            for phase in ('fresh', 'reboot'):
                row = sample()
                row.update(pair=n, profile=profile, phase=phase, network=link)
                if link == 'online':
                    row['guest'].update(default_route=True, interfaces=['eth0', 'lo'])
                if profile == 'baseline':
                    row['host_events_ms'].update(input=1159, folder=1164)
                rows.append(row)
        comparison = session.paired(rows, 'both', 'immediate', 5)
        self.assertEqual(comparison['verdict'], 'gain')
        self.assertEqual(comparison['by_phase']['online/reboot']['input_ms']['positive'], 5)
        with self.assertRaises(ValueError):
            session.paired(rows[:-1], 'both', 'immediate', 5)
        for row in rows:
            if row['profile'] == 'immediate' and row['phase'] == 'reboot' and row['network'] == 'offline':
                row['guest']['turns'][1]['document_ms'] = 300
        comparison = session.paired(rows, 'both', 'immediate', 5)
        self.assertEqual(comparison['verdict'], 'blocked')
        self.assertEqual(comparison['by_phase']['offline/reboot']['loaded_document_ms']['status'], 'blocked')
        self.assertEqual(comparison['by_phase']['online/reboot']['loaded_document_ms']['status'], 'pass')

    def test_no_claim_from_a_pilot_or_no_improvement(self):
        rows = [dict(sample(), pair=n, phase=phase, profile=profile)
                for n, _, profile in session.plan('offline', 'immediate', 5) for phase in ('fresh', 'reboot')]
        self.assertEqual(session.paired(rows[:4], 'offline', 'immediate', 1)['verdict'], 'exploratory')
        self.assertEqual(session.paired(rows, 'offline', 'immediate', 5)['verdict'], 'blocked')

    def test_requires_matching_nic_and_route(self):
        row = sample()
        row['network'] = 'online'
        with self.assertRaises(ValueError):
            session.metrics(row)
        row['guest']['default_route'] = True
        with self.assertRaises(ValueError):
            session.metrics(row)
        row['guest']['interfaces'].append('eth0')
        session.metrics(row)
        row['network'] = 'offline'
        row['guest']['default_route'] = False
        with self.assertRaises(ValueError):
            session.metrics(row)

    def test_rejects_missing_activity_or_incomplete_recovery(self):
        for change in (lambda r: r['input_roundtrip_ms']['loaded'].pop(),
                       lambda r: r['host_events_ms'].update(input=1),
                       lambda r: r['guest']['turns'][1].update(document_ms=2),
                       lambda r: r['guest']['observations'][0].update(wakeups=0),
                       lambda r: r['guest']['observations'][1].update(active_cpu_ticks={}),
                       lambda r: r['guest']['observations'][1].update(cpu_busy_pct=5),
                       lambda r: r['guest']['observations'][2].update(memory_available_bytes=1)):
            row = sample()
            change(row)
            with self.assertRaises(ValueError):
                session.metrics(row)

    def test_thread_id_reuse_does_not_inflate_wakeups(self):
        before = {('11', '13', 42): ('writer', 7), ('33', '33', 4): ('old', 3)}
        after = {('11', '13', 42): ('writer', 18), ('33', '33', 6): ('new', 1024)}
        result = probe.changes(before, after, 5022)
        self.assertEqual(result['wakeups'], 11)
        self.assertEqual(result['wakeup_top'], {'writer': 11})
        with self.assertRaises(RuntimeError):
            probe.changes(after, before, 5000)

    def test_read_wakeups_not_context_switches(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / '12345678/task/321'
            path.mkdir(parents=True)
            (path / 'stat').write_text('321 (a b) c) S ' + ('0 ' * 18) + '42 0\n')
            (path / 'sched').write_text('nr_switches : 400\nse.statistics.nr_wakeups : 8\n'
                                        'se.statistics.nr_wakeups_local : 6\n')
            self.assertEqual(probe.task_wakeups(Path(name)), {('12345678', '321', 42): ('a b) c', 8)})
            (path / 'sched').write_text('nr_switches : 400\n')
            with self.assertRaises(RuntimeError):
                probe.task_wakeups(Path(name))


if __name__ == '__main__':
    unittest.main()
