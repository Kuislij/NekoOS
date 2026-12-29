"""Replay the three offline x64 controls against the original Windows observations."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import sys

if __name__ == '__main__':
    # -I drops the script directory as well as environment-provided paths.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from windows_native import SUITE, NAMES, scenarios, expected, observed, require

APPROVED = {'Upper.exe': '5915e6dae2db36156bd6d2fdc70117a0355611dc0b698593f2593897b7342529',
            'Append.exe': '90a30bf784981ccad9c40f189fd415df9b51e5ede681439932d69590b67ef2f5'}
REJECTIONS = {'Incompatible.exe': 'unsupported machine: x86',
              'Dependency.exe': 'unsupported DLL: MISSING0.dll',
              'Function.exe': 'unsupported KERNEL32 function: WaitFile',
              'Changed.exe': 'unapproved fixture SHA-256'}
MODES = ('native', 'wine', 'neko')
MODULES = {'neko-native-qa', 'fixture', 'libc.so.6', 'libgcc_s.so.1', 'ld-linux-x86-64.so.2', '[vdso]'}
API = {'ReadFile', 'WriteFile', 'CreateFileW', 'CloseHandle', 'FlushFileBuffers',
       'GetCommandLineW', 'GetLastError', 'GetStdHandle', 'ExitProcess'}
DIGEST = re.compile('[0-9a-f]{64}')


def digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def positive(value):
    return type(value) is int and 0 < value < 2**48


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2**20, 'Expected one bounded JSON file')

    def unique(pairs):
        items = dict(pairs)
        require(len(items) == len(pairs), 'Duplicate JSON keys')
        return items
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def input_row(case):
    key, name, stream, title, document = case
    return dict(id=key, filename=name, program=NAMES[int(title is not None)], title=title,
                input_hex=stream.hex(), initial_hex=document.hex() if document is not None else None)


def cases(reference, challenge):
    require(reference['schema'] == 1 and reference['suite'] == SUITE and reference['environment'] == 'windows-host'
            and reference['filesystem'] == 'NTFS' and reference['fixture']['binaries'] == {'x64': APPROVED}
            and reference['challenge'] != challenge, 'Wrong Windows fixture or reused challenge')
    original = scenarios(reference['challenge'])
    require(set(reference['cases']) == {x[0] for x in original}, 'Missing Windows observation')
    verified = []
    for case in original:
        key, _, stream, _, document = case
        record = reference['cases'][key]
        actual = observed(*expected(key, stream, document))
        wanted = input_row(case)
        del wanted['id']
        require(positive(record['elapsed_us']) and record == dict(wanted, **actual, elapsed_us=record['elapsed_us']),
                'Different Windows record: ' + key)
        verified.append((input_row(case), actual))
    # A new random stream suffix and a new document after the worker was built.
    # These two inputs have an independent model, not an additional Windows run.
    more = [(input_row(case), observed(*expected(case[0], case[2], case[4])))
            for case in scenarios(challenge) if case[0] in ('more', 'another')]
    # First launch includes profile initialization. Keep it separate from
    # five subsequent filter calls, one of which belongs to the reference.
    return [verified[0], *verified, *more, *([verified[0]] * 4)]


def check_native(row):
    info, calls = row['execution'], row['calls']
    require(set(info) == {'sha256', 'text_offset', 'text_permissions', 'entry_in_file', 'modules',
                          'pid', 'no_new_privs', 'interfaces'}
            and info['sha256'] == row['sha256'] and info['text_offset'] == 4096 and info['text_permissions'] == 'r-xp'
            and info['entry_in_file'] is True and info['pid'] == 1 and info['no_new_privs'] is True
            and info['interfaces'] == 'loopback-only', 'Unconfirmed direct entry mapping')
    modules = set(info['modules'])
    require(MODULES <= modules <= MODULES | {'[vsyscall]'} and len(info['modules']) == len(modules),
            'Missing or unexpected executable mapping')
    require(set(calls) <= API and all(positive(n) for n in calls.values()) and calls.get('ExitProcess') == 1
            and calls.get('WriteFile', 0) >= 1, 'Missing Win32 activity')
    if row['id'] in ('edit', 'another'):
        require(all(calls.get(name) == 2 for name in ('ReadFile', 'CreateFileW', 'CloseHandle'))
                and calls.get('FlushFileBuffers') == 1, 'Missing close, reopen or second read')
    if row['id'] in ('stream', 'more', 'empty'):
        require('ReadFile' in calls and 'CreateFileW' not in calls, 'Wrong stream operations')


def evaluate(reference, challenge, mode, events):
    require(mode in MODES, 'Unknown execution mode')
    queue = cases(reference, challenge)
    if mode == 'native':
        checks = dict(refused=REJECTIONS, ungranted='invisible', symlink='refused', cancellation='pipe-closed',
                      response_before_eof_hex=b'WAIT FOR INPUT\0'.hex())
        require(events and events[0] == dict(checks=checks), 'Negative checks failed or missing')
        events = events[1:]
    require(len(events) == len(queue) + 1 and events[-1].get('cleaned') is True
            and events[-1].get('architecture') == 'x86_64' and set(events[-1]) == {'kernel', 'architecture', 'cleaned'}
            and re.fullmatch(r'[0-9a-zA-Z.-]{1,60}', events[-1]['kernel']), 'Incomplete execution or cleanup')
    records = events[:-1]
    differences = []
    for i, (row, (fixture, result)) in enumerate(zip(records, queue)):
        required = {'sequence', 'shell', 'elapsed_us', 'first_byte_us', 'largest_child_kib', 'id', 'filename', 'sha256',
                    'stdout_sha256', 'stderr_sha256', 'document_sha256'}
        if mode != 'wine':
            required.add('win32')
        if mode == 'native':
            required.update(('calls', 'execution'))
        require(set(row) == required and type(row['sequence']) is int and row['sequence'] == i
                and row['id'] == fixture['id'] and row['filename'] == fixture['filename']
                and row['sha256'] == APPROVED[fixture['program']], f'Unexpected {mode} fixture at {i}')
        require(all(digest(row[k]) for k in ('stdout_sha256', 'stderr_sha256'))
                and (row['document_sha256'] is None or digest(row['document_sha256']))
                and type(row['shell']) is int and 0 <= row['shell'] < 256 and
                (mode == 'wine' or type(row['win32']) is int and 0 <= row['win32'] < 2**32),
                'Invalid program status or output')
        require(positive(row['elapsed_us']) and positive(row['largest_child_kib']) and
                ((positive(row['first_byte_us']) and row['first_byte_us'] <= row['elapsed_us'])
                 if fixture['id'] == 'stream' else row['first_byte_us'] is None), 'Invalid resource sample')
        if mode == 'native':
            check_native(row)
        values = {k: v for k, v in result.items() if k != 'exit'}
        values['shell'] = result['exit'] & 255
        if mode != 'wine':
            values['win32'] = result['exit']
        for field, value in values.items():
            if row[field] != value:
                differences.append(dict(sequence=i, case=fixture['id'], field=field, expected=value, actual=row[field]))
    times = [r for r in records[1:] if r['id'] == 'stream']
    require(len(times) == 5, 'Expected five warm starts')
    keys = ('elapsed_us', 'first_byte_us', 'largest_child_kib')
    return dict(reference_runs=8, fresh_inputs=2, win32_code='low-byte-only' if mode == 'wine' else 'full',
                first={k: records[0][k] for k in keys},
                warm_median={k: statistics.median(r[k] for r in times) for k in keys},
                differences=differences)


def check_wine_prefix(control, first):
    """Keep the extra control separate from the timed runs and all application stream comparisons."""
    require(set(control) == {'token', 'shell', 'stdout_sha256', 'stderr_sha256', 'sha256', 'document_sha256'}
            and re.fullmatch('[a-z0-9_]{8}', control['token'])
            and type(control['shell']) is int
            and all(control[field] == first[field] for field in
                    ('shell', 'sha256', 'document_sha256', 'stdout_sha256')), 'Invalid Wine prefix control')
    prefix = '/tmp/neko-new-' + control['token'] + '/wine'
    notice = f"wine: created the configuration directory '{prefix}'\n".encode()
    require(control['stderr_sha256'] == hashlib.sha256(notice).hexdigest(),
            'Unexpected Wine diagnostic for a missing profile directory')


def replay(reference_path, report):
    reference, results = read(reference_path), read(report)
    schema = results['schema']
    require(type(schema) is int and schema in (1, 2) and results['suite'] == SUITE and results['network'] == 'none'
            and results['reference_sha256'] == hashlib.sha256(reference_path.read_bytes()).hexdigest()
            and results['restored'] is True and results['native_without_wine'] is True
            and digest(results['system_sha256']) and digest(results['packages_sha256'])
            and results['original_sha256'] == APPROVED, 'Test environment or reference changed')
    require(set(results['events']) == set(MODES)
            and len({results['events'][mode][-1]['kernel'] for mode in MODES}) == 1,
            'Different kernels or missing execution path')
    computed = {mode: evaluate(reference, results['challenge'], mode, results['events'][mode]) for mode in MODES}
    require(('wine_prefix_control' in results) == (schema == 2), 'Missing or unexpected profile control')
    if schema == 2:
        check_wine_prefix(results['wine_prefix_control'], results['events']['wine'][0])
    status = 'differences' if any(r['differences'] for r in computed.values()) else 'match'
    require(results['comparison'] == computed and results['result'] == status, 'Comparison changed after observation')
    return computed


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('reference', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    try:
        table = replay(args.reference, args.report)
    except (ValueError, KeyError, TypeError, IndexError, OSError, AttributeError) as error:
        parser.exit(2, f'Invalid native QA report: {error}\n')
    print(json.dumps(table, indent=2))
    return int(any(row['differences'] for row in table.values()))


if __name__ == '__main__':
    raise SystemExit(main())
