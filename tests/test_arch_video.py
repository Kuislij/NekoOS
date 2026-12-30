"""Local media controls. No display, sound card, USB device or NVIDIA card is required."""
import json
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
GFX = ROOT / 'arch/airootfs/usr/local/lib/nekoos/graphics'
sys.path.insert(0, str(GFX))
import video


def property_change(name, value):
    return {'event': 'property-change', 'name': name, 'data': value}


def session():
    return [property_change('current-vo', 'x11'), property_change('current-ao', 'pipewire'),
            property_change('hwdec-current', 'nvdec-copy'), property_change('frame-drop-count', 1),
            property_change('decoder-frame-drop-count', 2), {'event': 'playback-restart'},
            property_change('time-pos', .6), property_change('audio-pts', .602),
            property_change('avsync', -.002), property_change('pause', True),
            property_change('avsync', .09), property_change('pause', False), {'event': 'seek'},
            property_change('fullscreen', True), property_change('time-pos', 7.933),
            property_change('audio-pts', 7.932), property_change('avsync', .001),
            {'event': 'end-file', 'reason': 'eof'}]


def replay(packets):
    observer = video.Observer()
    for msg in packets:
        observer.event(msg)
    return observer.result()


class Player(unittest.TestCase):
    def test_selected_decoder_is_observed_not_inferred_from_the_requested_backend(self):
        packets = session()
        packets.insert(-1, property_change('hwdec-current', 'no'))
        packets.insert(-1, property_change('hwdec-current', None))
        result = replay(packets)
        self.assertEqual(result['decoders'], ['nvdec-copy', 'no'])
        self.assertEqual((result['sync_samples'], result['sync_p95_ms']), (2, 2))
        self.assertEqual((result['frame_drops'], result['decoder_drops']), (1, 2))
        self.assertEqual((result['movie_ms'], result['sound_ms']), (7933, 7932))
        self.assertTrue(result['paused'] and result['fullscreen'] and result['seeks'] == 1)

    def test_unavailable_audio_and_counters_are_not_silently_zero(self):
        rows = [r for r in session() if r.get('name') not in ('current-ao', 'audio-pts', 'avsync',
                                                               'frame-drop-count', 'decoder-frame-drop-count')]
        row = replay(rows)
        for key in ('ao', 'frame_drops', 'decoder_drops', 'sync_p95_ms'):
            self.assertIsNone(row[key])

    def test_incomplete_or_corrupt_observations(self):
        for name in ('hwdec-current', 'current-vo', 'time-pos'):
            with self.assertRaises(video.Failure):
                replay([row for row in session() if row.get('name') != name])
        for name, value in (('avsync', float('nan')), ('time-pos', 121), ('pause', 1),
                            ('hwdec-current', 'nvidia\n'), ('frame-drop-count', False),
                            ('decoder-frame-drop-count', -1)):
            with self.assertRaises(video.Failure):
                replay([property_change(name, value)] + session())
        for reason in ('quit', 'stop', 'error'):
            with self.assertRaises(video.Failure):
                replay(session()[:-1] + [dict(event='end-file', reason=reason)])

    def test_only_fixed_observers_and_one_local_file_over_a_private_connection(self):
        parent, child = socket.socketpair()
        path = Path('/tmp/Маяк "1".mp4')
        with parent, child:
            child.settimeout(2)
            payload = b''.join(json.dumps(row).encode() + b'\n' for row in session())
            child.sendall(payload)
            observer = video.Observer()
            video.exchange(parent, path, threading.Event(), observer, 2)
            self.assertEqual(observer.result()['vo'], 'x11')
            sent = [json.loads(row)['command'] for row in child.recv(8192).splitlines()]
        self.assertEqual(sent[-1], ['loadfile', str(path)])
        self.assertEqual([cmd[2] for cmd in sent[:-1]], list(video.PROPERTIES))
        self.assertTrue(all(cmd[0] == 'observe_property' for cmd in sent[:-1]))

    def test_cancel_before_encoding_and_error_never_open_a_player(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(video.sp, 'Popen') as launch:
            result = video.measure('h264', cancel)
            self.assertEqual((result['status'], result['reason']), ('stopped', 'cancelled'))
            launch.assert_not_called()
        with patch.object(video, 'raw', side_effect=video.Failure('source')), patch.object(video, 'play') as play:
            result = video.measure('high10')
            self.assertEqual((result['status'], result['reason']), ('failed', 'source'))
            self.assertIs(result['physical_verified'], False)
            self.assertIs(result['hardware_encoding_tested'], False)
            play.assert_not_called()

    def test_each_local_format_and_an_explicit_cpu_run_use_the_observed_decoder(self):
        encoders = {'h264': 'libx264', 'high10': 'libx264', 'hevc': 'libx265', 'av1': 'libsvtav1'}
        self.assertEqual(set(video.TITLES), set(encoders))
        observed = {'decoders': ['no']}
        with patch.object(video, 'raw'), patch.object(video, 'encode'), \
                patch.object(video, 'digest', return_value='a' * 64), \
                patch.object(video, 'play', return_value=observed) as play:
            for profile, codec in encoders.items():
                for method in ('auto', 'no'):
                    data = video.measure(profile, method=method)
                    self.assertEqual(data['encoder'], codec)
                    self.assertEqual(data['requested'], method)
                    self.assertEqual(play.call_args.kwargs, {'method': method})
                    self.assertEqual(data['player'], observed)
            with self.assertRaises(video.Failure):
                video.measure(method='unsupported')

    def test_no_external_file_or_output_override_through_the_command(self):
        with patch.object(video.sp, 'Popen') as launch:
            with self.assertRaises(video.Failure):
                video.measure('file:///etc/hosts')
            with tempfile.TemporaryDirectory() as name:
                directory = Path(name)
                clip = directory / 'h264.mp4'
                clip.write_bytes(b'keep')
                with self.assertRaises(video.Failure):
                    video.encode(directory, 'h264', threading.Event())
                self.assertEqual(clip.read_bytes(), b'keep')
            launch.assert_not_called()
        cmd = [sys.executable, '-IB', str(GFX / 'window.py'), '--video']
        for values in (['file.mp4'], ['h264', '--json'], ['h264', '--interactive']):
            self.assertEqual(sp.run(cmd + values, capture_output=True, timeout=10).returncode, 2)

    def test_desktop_defaults_are_packaged_and_do_not_override_individual_profiles(self):
        base = ROOT / 'arch/airootfs'
        self.assertIn('mpv', (ROOT / 'arch/packages.x86_64').read_text().splitlines())
        self.assertIn('hwdec=auto', (base / 'etc/mpv/mpv.conf').read_text().splitlines())
        defaults = (base / 'etc/xdg/mimeapps.list').read_text().splitlines()
        for mime in ('video/mp4', 'video/x-matroska', 'video/webm'):
            self.assertIn(mime + '=mpv.desktop;', defaults)
        self.assertFalse((base / 'etc/skel/.config/mpv/mpv.conf').exists())
