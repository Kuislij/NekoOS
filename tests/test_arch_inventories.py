"""Catalog eligibility must include the complete system, on both sides of an operation."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_inventories as check
from arch_inventories import base, plans

REPORT = json.loads((ROOT / 'docs/validation/archive-inventories-2026-12-29.json').read_bytes())
AUDIO = json.loads((ROOT / 'docs/validation/audio-inventories-2026-12-29.json').read_bytes())
LOCK = json.loads((ROOT / 'docs/validation/lock-inventories-2026-12-29.json').read_bytes())
VIDEO = json.loads((ROOT / 'docs/validation/inventory-video-2026-12-30.json').read_bytes())
RELEASE = json.loads((ROOT / 'arch/releases/testing.json').read_bytes())


def record(day, digest):
    return {'snapshot': day, 'facts': {'PACKAGES': digest}}


class InventoryTests(unittest.TestCase):
    def test_denies_mixed_or_partial_archive_sets(self):
        old = 'acl 1\n'
        tools = 'thunar-archive-plugin 1\nxarchiver 1\n'
        new = '7zip 1\n' + old + tools
        with patch.object(base, 'BEFORE_ARCHIVES', hashlib.sha256(old.encode()).hexdigest()), \
                patch.object(base, 'BASE', hashlib.sha256(new.encode()).hexdigest()):
            for valid in (old, new):
                check.check_template(hashlib.sha256(valid.encode()).hexdigest())
                self.assertFalse(base.package_state(valid))
                self.assertTrue(base.package_state(valid + f'ristretto {base.VERSION}\n'))
            for invalid in (old + tools, '7zip 1\n' + old, new.replace('7zip 1', '7zip 2'),
                            new + 'foreign 1\n', new + 'xarchiver 1\n'):
                with self.assertRaises(RuntimeError):
                    base.package_state(invalid)
                with self.assertRaises(RuntimeError):
                    check.check_template(hashlib.sha256(invalid.encode()).hexdigest())

    def test_pinned_database_evidence_for_both_sets(self):
        self.assertEqual(REPORT['build_databases'], base.DATABASES)
        self.assertEqual(REPORT['testing_databases'], RELEASE['databases'])
        self.assertEqual(set(REPORT['added']), check.ARCHIVES)
        seen = set()
        for name, family in [('before', plans.BEFORE_ARCHIVES), ('current', plans.BEFORE_AUDIO)]:
            for day, entries in family.items():
                self.assertEqual(REPORT[name][day], {'+'.join(key) or 'base': val for key, val in entries.items()})
                self.assertFalse(seen.intersection(entries.values()))
                seen.update(entries.values())
        self.assertEqual(len(seen), 24)

    def test_audio_inventory_and_precise_package_budgets_are_bound_to_the_system(self):
        self.assertEqual(AUDIO['result'], 'passed')
        self.assertEqual(AUDIO['before'], REPORT['before'])
        self.assertEqual(AUDIO['archives'], REPORT['current'])
        self.assertEqual(AUDIO['build_databases'], base.DATABASES)
        self.assertEqual(AUDIO['testing_databases'], RELEASE['databases'])
        self.assertEqual(set(AUDIO['added']), check.AUDIO)
        seen = set()
        for name, family in [('before', plans.BEFORE_ARCHIVES), ('archives', plans.BEFORE_AUDIO),
                             ('current', plans.BEFORE_LOCK)]:
            data = AUDIO['budgets'][name]
            changes, download = plans.system_plan(family)
            deps, amount, size, selection = plans.support_plan(family)
            self.assertEqual(data, dict(system=sorted(changes), system_download=download,
                                        support=sorted(deps + ['flatpak']), support_selection=selection,
                                        support_download=amount, support_size=size))
            for day, entries in family.items():
                self.assertEqual(AUDIO[name][day], {'+'.join(key) or 'base': val for key, val in entries.items()})
                self.assertFalse(seen.intersection(entries.values()))
                seen.update(entries.values())
        self.assertEqual(len(seen), 36)
        self.assertEqual(set(plans.OLDER_DEPS) - set(plans.AUDIO_DEPS), set(plans.OLDER_DEPS) & check.AUDIO)
        for plan in (plans.system_plan, plans.support_plan):
            with self.assertRaises(RuntimeError):
                plan({})

    def test_screen_lock_review_preserves_all_earlier_package_families(self):
        self.assertEqual(LOCK['result'], 'passed')
        self.assertEqual(set(LOCK['added']), check.LOCK)
        for field in ('build_databases', 'testing_databases'):
            self.assertEqual(LOCK[field], AUDIO[field])
        known = set()
        for name, old in [('before', 'before'), ('archives', 'archives'), ('audio', 'current')]:
            self.assertEqual(LOCK[name], AUDIO[old])
            self.assertEqual(LOCK['budgets'][name], AUDIO['budgets'][old])
            for entries in LOCK[name].values():
                known.update(entries.values())
        for day, entries in plans.BEFORE_VIDEO.items():
            self.assertEqual(LOCK['current'][day], {'+'.join(key) or 'base': val for key, val in entries.items()})
            known.update(entries.values())
        self.assertEqual(len(known), 48)
        self.assertEqual(set(plans.AUDIO_DEPS) - set(plans.SUPPORT_DEPS), set(plans.AUDIO_DEPS) & check.LOCK)
        data = LOCK['budgets']['current']
        changes, download = plans.system_plan(plans.BEFORE_VIDEO)
        deps, cost, size, selection = plans.support_plan(plans.BEFORE_VIDEO)
        self.assertEqual(data, dict(system=sorted(changes), system_download=download,
                                    support=sorted(deps + ['flatpak']), support_selection=selection,
                                    support_download=cost, support_size=size))

    def test_video_has_its_own_complete_inventory_for_each_supported_combination(self):
        self.assertEqual(VIDEO['result'], 'passed')
        self.assertEqual(set(VIDEO['added']), check.VIDEO)
        for field in ('build_databases', 'testing_databases'):
            self.assertEqual(VIDEO[field], LOCK[field])
        known = set()
        for name in ('before', 'archives', 'audio', 'lock'):
            previous = 'current' if name == 'lock' else name
            self.assertEqual(VIDEO[name], LOCK[previous])
            self.assertEqual(VIDEO['budgets'][name], LOCK['budgets'][previous])
            for entries in VIDEO[name].values():
                known.update(entries.values())
        self.assertEqual(VIDEO['budgets']['current'], VIDEO['budgets']['lock'])
        for day, entries in plans.INVENTORIES.items():
            self.assertEqual(VIDEO['current'][day], {'+'.join(key) or 'base': val for key, val in entries.items()})
            known.update(entries.values())
        self.assertEqual(len(known), 60)

    def test_application_changes_never_upgrade_or_retire_archive_tools(self):
        for family in (plans.BEFORE_ARCHIVES, plans.BEFORE_AUDIO, plans.BEFORE_LOCK, plans.BEFORE_VIDEO,
                       plans.INVENTORIES):
            for day, entries in family.items():
                for optional, digest in entries.items():
                    source = record('imported' if day == base.SNAPSHOT else day, digest)
                    for package, identity in [('ristretto', plans.VIEWER), ('librewolf', plans.BROWSER),
                                              ('flatpak', plans.SUPPORT)]:
                        if identity == plans.SUPPORT and day == base.SNAPSHOT:
                            continue
                        action = 'remove' if package in optional and identity != plans.SUPPORT else 'install'
                        change = plans.transaction(source, RELEASE, {'operation': action, 'id': identity})
                        wanted = set(optional)
                        if action == 'install':
                            wanted.add(package)
                        else:
                            wanted.remove(package)
                        with self.subTest(digest=digest, action=action, package=package):
                            self.assertEqual(change['after_sha256'], family[day][tuple(sorted(wanted))])
                            self.assertFalse(set(change['extra_packages']).intersection(check.ARCHIVES))
                    if 'librewolf' in optional:
                        update = plans.transaction(source, RELEASE, {'operation': 'update', 'id': plans.BROWSER})
                        self.assertEqual(update['after_sha256'], family[plans.TESTING][optional])

    def test_database_bytes_checked_before_tar_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ('core.db', 'extra.db'):
                (folder / name).write_bytes(b'unexpected payload')
            with patch.object(check.tarfile, 'open') as unpack, self.assertRaisesRegex(RuntimeError, 'database'):
                check.package_versions(folder, {'core': '0' * 64, 'extra': '1' * 64}, {'7zip'})
            unpack.assert_not_called()

    def test_package_names_with_dashes_and_epochs(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pins = {}
            for repo, name in [('core', 'a'), ('extra', 'two-part-name')]:
                path = folder / (repo + '.db')
                with tarfile.open(path, 'w:gz') as archive:
                    contents = f'%NAME%\n{name}\n\n%VERSION%\n1:2.0-1\n'.encode()
                    member = tarfile.TarInfo(name + '-1:2.0-1/desc')
                    member.size = len(contents)
                    archive.addfile(member, io.BytesIO(contents))
                pins[repo] = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(check.package_versions(folder, pins, {'two-part-name'}), {'two-part-name': '1:2.0-1'})
            with self.assertRaisesRegex(RuntimeError, 'Missing package'):
                check.package_versions(folder, pins, {'missing'})


if __name__ == '__main__':
    unittest.main()
