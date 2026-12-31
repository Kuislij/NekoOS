"""Pin independent Wine module sets and the two silent PE probes."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_xaudio_build as trial


class XAudioBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = ROOT / 'docs/validation'
        cls.info = json.loads((source / 'xaudio-build-2026-12-31.json').read_bytes())
        cls.example = json.loads((source / 'xaudio-windows-2026-12-31.json').read_bytes())
        cls.other = json.loads((source / 'harbor-clock-build-2026-12-30.json').read_bytes())

    def test_builds_share_toolchain_not_approval(self):
        trial.wine.validate(self.info, pair=trial.PAIR)
        trial.wine.validate(self.other)
        for key in ('signer', 'archive', 'toolchain', 'tag', 'recipe', 'release', 'commit'):
            self.assertEqual(self.info[key], self.other[key])
        self.assertEqual(hashlib.sha256((ROOT / trial.PATCH).read_bytes()).hexdigest(), trial.SHA)
        for path in trial.PARTS:
            self.assertNotEqual(self.info['modules']['neko'][path], self.info['modules']['control'][path])
        with self.assertRaises(ValueError):
            trial.wine.validate(self.info)
        with self.assertRaises(ValueError):
            trial.wine.validate(self.other, pair=trial.PAIR)

    def test_reject_modified_build(self):
        for key in ('patch', 'signer', 'toolchain', 'modules', 'recipe'):
            info = copy.deepcopy(self.info)
            if key == 'modules':
                info[key]['neko'] = info[key]['control']
            else:
                info[key] = None
            with self.subTest(key=key), self.assertRaises(ValueError):
                trial.wine.validate(info, pair=trial.PAIR)

    def test_probe_inputs(self):
        self.assertEqual(hashlib.sha256((ROOT / trial.SOURCE).read_bytes()).hexdigest(), trial.SOURCE_SHA)
        self.assertEqual(self.example['source'], trial.SOURCE_SHA)
        self.assertEqual({tag: report['sha256'] for tag, report in self.example['output'].items()}, trial.PROBES)
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for tag in trial.PROBES:
                (folder / (tag + '.exe')).write_bytes(b'wrong')
            with self.assertRaises((ValueError, RuntimeError)):
                trial.verify_probes(folder)


if __name__ == '__main__':
    unittest.main()
