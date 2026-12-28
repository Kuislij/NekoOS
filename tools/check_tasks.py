#!/usr/bin/env python3
"""Check queue references offline or compare with an explicit read-only GitHub CLI export."""
import argparse
import json
from pathlib import Path
import re
import sys

DOC = Path(__file__).resolve().parents[1] / 'docs/tasks.md'
TRACKER = 73
ROW = re.compile(r'\| \[#(\d+) · (.+)\]\(https://github\.com/Kuislij/NekoOS/issues/(\d+)\) '
                 r'\| (P\d+) \| (—|\d+(?:, \d+)*) \|')


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def check(document, issues=None):
    rows = {}
    opened = []
    closed = False
    for pos, line in enumerate(document.splitlines(), 1):
        if line.startswith('## Закрытые задачи'):
            closed = True
        if not line.startswith('| [#'):
            continue
        match = ROW.fullmatch(line)
        require(match, f'Строка {pos} — нарушен формат таблицы')
        number, title, target, priority, after = match.groups()
        n = int(number)
        require(number == target and n != TRACKER and n not in rows, f'Повтор или неверная ссылка у #{n}')
        needs = [] if after == '—' else [int(k) for k in after.split(', ')]
        require(len(set(needs)) == len(needs), f'Повтор зависимости у #{n}')
        rows[n] = (title, priority, needs)
        if not closed:
            opened.append(n)
    require(closed and opened, 'Нет раздела закрытых задач или пустая очередь')
    for n, (_, _, needs) in rows.items():
        for k in needs:
            require(k in rows and k != n, f'Некорректная зависимость #{n} от #{k}')
            if k in opened:
                require(n in opened and opened.index(k) < opened.index(n), f'Сначала нужна #{k}, затем #{n}')
    current = re.search(r'^\*\*Продолжить сейчас\*\* — \[№(\d+)\]\(https://github\.com/Kuislij/NekoOS/issues/(\d+)\)',
                        document, re.M)
    require(current and int(current[1]) in opened and current[1] == current[2], 'Проверьте ссылку «Продолжить сейчас»')
    selected = int(current[1])
    require(not set(rows[selected][2]).intersection(opened), f'У #{selected} есть открытая зависимость')
    if issues is not None:
        require(isinstance(issues, list), 'Ожидается список открытых GitHub Issues')
        remote = {item['number']: item for item in issues}
        require(len(remote) == len(issues), 'Повтор карточки в экспорте')
        diff = set(remote).symmetric_difference({TRACKER, *opened})
        require(not diff, f'Список открытых задач различается — {sorted(diff)}')
        for n in opened:
            labels = {label['name'] for label in remote[n]['labels'] if re.fullmatch(r'P\d+', label['name'])}
            require(remote[n]['title'] == rows[n][0] and labels == {rows[n][1]},
                    f'Сверьте название и приоритет #{n}')
        body = remote[TRACKER]['body']
        boxes = [(int(n), mark == 'x') for mark, n in re.findall(r'^- \[([ x])\] #(\d+)$', body.replace('\r', ''), re.M)]
        require(len(boxes) == len(rows) and set(dict(boxes)) == set(rows), 'Проверьте полный список в #73')
        require([n for n, done in boxes if not done] == opened, 'Сверьте состояния и порядок в #73')
        require(f'Начатая работа — #{selected}.' in body, 'Следующая задача расходится с #73')
    return f'Открыто {len(opened)}, закрыто {len(rows) - len(opened)}. Следующая задача — #{selected}.'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--github-stdin', action='store_true', help='Read gh issue list --state open JSON from stdin')
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin) if args.github_stdin else None
        if args.github_stdin:
            require(isinstance(data, list), 'Не получен список открытых задач')
        print(check(DOC.read_text(encoding='utf-8'), data))
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        sys.exit(f'NEKO_QUEUE_FAILED — {error}')
