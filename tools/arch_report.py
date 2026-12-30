"""Strict, read-only replay of recorded measurements. Never run code from a report."""
import hashlib
import json
import re
import subprocess

import arch_vm as vm


def require(ok, message):
    if not ok:
        raise ValueError(message)


def object_fields(items):
    result = dict(items)
    require(len(items) == len(result), 'Повторяющееся поле в отчёте')
    return result


def same(left, right):
    def canonical(value):
        return json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return canonical(left) == canonical(right)


def verify_blob(commit, name, expected):
    require(re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', commit), 'Неизвестный коммит')
    raw = subprocess.check_output(['git', 'cat-file', 'blob', f'{commit}:{name}'], cwd=vm.ROOT,
                                  stderr=subprocess.DEVNULL, timeout=15)
    require(hashlib.sha256(raw).hexdigest() == expected, f'Не совпадает входной файл {name}')
    return raw


def replay(path, validate, verify_sources, check_sources):
    require(vm.safe_regular(path).st_size <= 16 * 1024**2, 'Слишком большой файл измерений')
    return replay_bytes(vm.read_regular(path), validate, verify_sources, check_sources)


def replay_bytes(raw, validate, verify_sources=None, check_sources=False):
    """Use exactly the same validation for an in-memory export and a local file."""
    try:
        require(isinstance(raw, bytes) and len(raw) <= 16 * 1024**2, 'Неверный размер отчёта')
        data = json.loads(raw, object_pairs_hook=object_fields)
        result = validate(data)
        if check_sources:
            verify_sources(data)
        return dict(report_sha256=hashlib.sha256(raw).hexdigest(), checked_git=check_sources, **result)
    except (AttributeError, IndexError, KeyError, TypeError, RecursionError, OverflowError) as error:
        raise ValueError('Неверная структура отчёта') from error
