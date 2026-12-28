"""Keep the continuation queue actionable without network access in CI."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import check_tasks as tasks

FIXTURE = '''**Продолжить сейчас** — [№2](https://github.com/Kuislij/NekoOS/issues/2).
| [#2 · Two](https://github.com/Kuislij/NekoOS/issues/2) | P1 | 1 |
| [#3 · Three](https://github.com/Kuislij/NekoOS/issues/3) | P2 | 2 |
## Закрытые задачи
| [#1 · One](https://github.com/Kuislij/NekoOS/issues/1) | P1 | — |
'''
OPEN = [dict(number=2, title='Two', labels=[dict(name='P1')]),
        dict(number=3, title='Three', labels=[dict(name='P2')]),
        dict(number=73, body='Начатая работа — #2.\n- [x] #1\n- [ ] #2\n- [ ] #3')]


class QueueTests(unittest.TestCase):
    def test_repository_has_a_consistent_queue(self):
        tasks.check(tasks.DOC.read_text(encoding='utf-8'))

    def test_bad_links_blockers_and_duplicates(self):
        tasks.check(FIXTURE)
        for malformed in (FIXTURE.replace('issues/3', 'issues/2'), FIXTURE.replace('P1 | 1', 'P1 | 3'),
                          FIXTURE.replace('P2 | 2', 'P2 | 404'), FIXTURE + FIXTURE,
                          FIXTURE.replace('P2 | 2', 'P2 | 2, 2')):
            with self.assertRaises(ValueError):
                tasks.check(malformed)

    def test_export_requires_matching_ids_order_priorities_and_active_issue(self):
        tasks.check(FIXTURE, OPEN)
        for field, value in (('number', 9), ('labels', []), ('title', 'changed')):
            bad = deepcopy(OPEN)
            bad[0][field] = value
            with self.assertRaises(ValueError):
                tasks.check(FIXTURE, bad)
        for old, new in (('[x]', '[ ]'), ('#2.', '#3.'), ('[ ] #3', '[ ] #2'), ('[ ] #2', '[x] #2')):
            bad = deepcopy(OPEN)
            bad[-1]['body'] = bad[-1]['body'].replace(old, new)
            with self.assertRaises(ValueError):
                tasks.check(FIXTURE, bad)
