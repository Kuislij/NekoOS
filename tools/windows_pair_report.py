"""Replay the pair experiment. No executable, account information or VM required."""
import argparse
import json
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import windows_pair as pair
from windows_pair import require
from windows_native_report import read, digest, positive

MODULES = {'neko-pair-qa', 'fixture', 'libc.so.6', 'libgcc_s.so.1', 'ld-linux-x86-64.so.2', '[vdso]'}
MODES = ('initial', 'upgrade', 'return', 'wine', 'clean')
COLLISION_INPUTS = ['tools/windows_collisions.py', 'compat/windows/probes/gauge/gauge.c']
API = {'GetCommandLineW', 'GetCurrentDirectoryW', 'GetLastError', 'GetStdHandle',
       'CreateProcessW', 'SetHandleInformation', 'CreatePipe', 'ExitProcess', 'WaitForSingleObject',
       'CloseHandle', 'GetExitCodeProcess', 'SetEvent', 'CreateEventW', 'OpenEventW',
       'CreateFileW', 'ReadFile', 'WriteFile', 'RegOpenKeyExW', 'RegDeleteValueW', 'RegCreateKeyExW',
       'RegCloseKey', 'RegSetValueExW', 'RegQueryValueExW'}


def same(value, expected, message):
    require(json.dumps(value, sort_keys=True) == json.dumps(expected, sort_keys=True), message)


def check_reference(reference):
    numbers = reference['documents']
    require(reference['schema'] == 1 and reference['suite'] == pair.SUITE and reference['filesystem'] == 'NTFS'
            and reference['environment'] == 'windows-host' and reference['windows'] == '10.0.26300'
            and reference['fixture']['binaries'] == {'x64': pair.APPROVED}
            and len(numbers) == 2 and len(set(numbers)) == 2 and all(positive(n) and n < 2**31 for n in numbers),
            'Wrong Windows reference')
    pair.compare(reference['steps'], numbers)
    return numbers


def entry(data, role, generation):
    child = role == 'H'
    if role in ('M', 'N'):
        from windows_collisions import DIGEST as expected
    else:
        expected = pair.APPROVED['Relay.exe' if child else 'Desk.exe']
    evidence = data['image']
    modules = set(evidence['modules'])
    require(data['kind'] == 'entry' and data['role'] == role
            and data['cwd'] == ('/Workspace/Pages' if child else '/Workspace')
            and type(data['generation']) is int and data['generation'] == generation
            and positive(evidence['pid']) and (evidence['pid'] > 1) == child
            and evidence['sha256'] == expected
            and evidence['text_permissions'] == 'r-xp' and evidence['text_offset'] == 4096
            and evidence['entry_in_file'] is True and evidence['no_new_privs'] is True
            and evidence['interfaces'] == 'loopback-only' and len(modules) == len(evidence['modules'])
            and MODULES <= modules <= MODULES | {'[vsyscall]'}, 'Unapproved worker or altered entry')
    same(data['inherited'], [0, 1, 2], 'Unexpected inherited descriptor')


def gauge_calls(status):
    calls = dict(GetCommandLineW=1, OpenEventW=1, ExitProcess=1)
    if status == 74:
        return dict(calls, CloseHandle=1)
    calls.update(GetLastError=2, CreateEventW=1, WaitForSingleObject=1,
                 RegCreateKeyExW=1, RegQueryValueExW=1)
    if status == 66:
        return calls
    require(status == 0, 'Unknown gauge status')
    return dict(calls, RegSetValueExW=1, RegQueryValueExW=2, RegCloseKey=1,
                SetEvent=1, WaitForSingleObject=2, CloseHandle=1)


def exit_row(data, role, status, *, child=None):
    if role == 'H' and status == 38:
        same(data, dict(kind='exit', role=role, exit=38, calls=dict(
            GetCommandLineW=1, GetCurrentDirectoryW=1, OpenEventW=2, SetEvent=1,
            GetStdHandle=1, ReadFile=1, GetLastError=1, ExitProcess=1)),
            'Unexpected child activity after broken pipe')
        return
    if role in ('M', 'N'):
        same(data, dict(kind='exit', role=role, exit=status, calls=gauge_calls(status)),
             'Wrong event, registry access or negative control in Gauge')
        return
    calls = data['calls']
    require(data['kind'] == 'exit' and data['role'] == role and type(data['exit']) is int
            and data['exit'] == status and set(calls) <= API and all(positive(v) for v in calls.values())
            and all(calls.get(api) == 1 for api in ('GetCommandLineW', 'GetCurrentDirectoryW', 'ExitProcess')),
            'Wrong native program exit or call trace')
    if role == 'H':
        require(calls['OpenEventW'] == 2 and calls['SetEvent'] == (2 if status == 37 else 1)
                and calls['ReadFile'] == 2 and ('WriteFile' in calls) == (status == 37),
                'Missing child pipe or event')
    elif child is not None:
        require(calls['CreateProcessW'] == 1 and calls['SetHandleInformation'] == 5
                and calls['CreatePipe'] == 2 and calls['CreateEventW'] == 4 and calls['RegCreateKeyExW'] == 1
                and calls['WaitForSingleObject'] >= 2 and ('GetExitCodeProcess' in calls) == (role != 'P'),
                'Missing process or handle checks')
        if child == 37:
            require(calls['RegSetValueExW'] == 2 and calls['RegQueryValueExW'] >= 4
                    and ('CreateFileW' in calls) == (role != 'T')
                    and ('RegDeleteValueW' in calls) == (role != 'T'), 'Missing typed value or document read')
    else:
        require('CreateProcessW' not in calls, 'Unexpected child')
        if role == 'I':
            require(calls['OpenEventW'] == 4, 'Incomplete object release')
        elif role == 'R':
            require(calls['RegOpenKeyExW'] == 1 and 'RegSetValueExW' not in calls, 'Unexpected reader writes')


def layouts():
    # Order here is the launch order. Windows records the waiting owner
    # twice (ready and completion), so one handoff launches five processes.
    def plain(roles):
        return [(role, 0, None) for role in roles]

    def exchange(role):
        return [(role, 0, 37), *plain('ASIR')]

    baseline = [*plain('RS'), ('P', 73, -1), *plain('I'), ('K', 0, 74), *plain('I'), *exchange('A'),
                ('T', 0, 37), *plain('I'), *exchange('U'), *exchange('A')]
    return {
        'initial': [('baseline', 1, baseline),
                    ('other', 1, [*plain('SR'), *exchange('U')]),
                    ('peer', 1, [*plain('SR'), *exchange('U')]),
                    ('source', 1, [('A', 0, 37), *plain('RSIR')])],
        'upgrade': [('source', 1, plain('R')), ('next', 2, [*plain('R'), *exchange('U')]),
                    ('next', 1, [('R', 61, None)]), ('damaged', 2, [('R', 61, None)])],
        'return': [('back', 1, [*plain('R'), *exchange('A')]), ('source', 1, plain('R'))],
        'collisions': [('editor', 1, [('A', 0, 37), *plain('RSIR')]),
                       ('shared-event', 1, [('M', 74, None)]),
                       ('independent', 1, plain('MN')),
                       ('shared-key', 1, [('M', 66, None)])],
        'wine': [], 'clean': [],
    }


def invocations(mode, records):
    expected = [(group, generation, *op) for group, generation, ops in layouts()[mode] for op in ops]
    require(len(records) == len(expected), 'Missing or extra invocations')
    for data, (group, generation, role, status, child) in zip(records, expected):
        rows = data['rows']
        require(data['group'] == group and data['role'] == role, 'Wrong program or profile')
        size = 2 if child is None else 4
        require(isinstance(rows, list) and (len(rows) == size or (role == 'P' and len(rows) == 3)),
                'Missing or extra process evidence')
        entry(rows[0], role, generation)
        if child is None:
            exit_row(rows[1], role, status)
            continue
        entry(rows[1], 'H', generation)
        if role == 'P':
            # Only _exit closes the input writer, after the parent has logged
            # status 73. The namespace can disappear before Relay logs EOF.
            exit_row(rows[2], role, status, child=child)
            if len(rows) == 4:
                exit_row(rows[3], 'H', 38)
        else:
            exit_row(rows[2], 'H', child)
            exit_row(rows[3], role, status, child=child)
    return len(expected)


def handoff(group, numbers):
    # The peer changes the setting starting from a fresh profile. On an
    # update the same action starts from 125. After rollback it remains 150.
    rows = pair.expected(numbers)
    if group == 'back':
        expected = rows[-6:]
    else:
        expected = rows[-12:-6]
        if group in ('peer', 'other'):
            for index in (0, 3):
                expected[index]['events'][1][1] = 0
    return dict(label='handoff', group=group, steps=expected)


def conversions(target, case):
    return dict(label='convert', to=target, case=case, partial=[8] if case == 'interrupt' else [],
                complete=int(case in ('upgrade', 'rollback')), source_unchanged=True)


def controls(mode, numbers):
    if mode == 'initial':
        rows = [conversions(2, 'active')]
        for title, uid in (('other', 1000), ('peer', 1101)):
            rows.extend([handoff(title, numbers),
                         dict(label='separation', group=title, uid=uid, scale=150, separate=True)])
        return [*rows, conversions(2, 'interrupt'), conversions(2, 'upgrade'),
                dict(label='initial', owner=125, other=150, peer=150, document=numbers[0])]
    if mode == 'upgrade':
        return [handoff('next', numbers), conversions(1, 'rollback'),
                dict(label='update', before=125, current=150, rejected_schema=61, rejected_checksum=61)]
    if mode == 'return':
        return [handoff('back', numbers), dict(label='return', original=125, recovered=150, document=numbers[0])]
    if mode == 'wine':
        return [dict(label='control', runtime='wine 11.18-1', profile='empty', remote=False)]
    return []


def replay_collisions(reference_path, results_path):
    return replay(reference_path, results_path, collisions=True)


def replay(reference_path, results_path, *, collisions=False):
    reference, results = read(reference_path), read(results_path)
    if collisions:
        import windows_collisions as suite
        numbers = suite.check_reference(reference, Path(__file__).resolve().parents[1])
        modes, firmware, media = ('collisions',), ['bios'], {'collisions'}
        require(results['wine_packages'] == {} and set(COLLISION_INPUTS) <= set(results['inputs'])
                and 'tools/windows_pair_report.py' in results['inputs'], 'Unexpected package or missing source')
    else:
        suite = pair
        numbers = check_reference(reference)
        modes, firmware, media = MODES, ['bios', 'uefi', 'bios', 'bios', 'bios'], {'initial', 'wine'}
    require(results['schema'] == 1 and results['suite'] == suite.SUITE and results['result'] == 'passed'
            and results['network'] == 'none' and results['windows_guest'] is False
            and results['restored'] is True and results['native_without_wine'] is True
            and results['reference_sha256'] == pair.sha(reference_path.read_bytes())
            and results['programs'] == suite.APPROVED and list(results['events']) == list(modes)
            and results['boots'] == firmware
            and all(digest(results[k]) for k in ('system_sha256', 'packages_sha256')),
            'Unverified system, mode or reference')
    workers = results['workers']
    require(set(workers) == {'1', '2'} and workers['1']['sha256'] != workers['2']['sha256']
            and all(digest(m['sha256']) and positive(m['bytes']) for m in workers.values())
            and {'tools/arch_pair_guest.py', 'tools/arch_windows_pair.py', 'tools/windows_pair.py',
                 'compat/windows/pair/abi.rs', 'compat/windows/pair/registry.rs', 'compat/windows/pair/store.rs',
                 'compat/windows/pair/handles.rs', 'compat/windows/pair/main.rs', 'compat/windows/native/sealed.rs'}
            <= set(results['inputs']) and all(digest(h) for h in results['inputs'].values())
            and set(results['media']) == media
            and all(digest(v) for v in results['media'].values()), 'Different or missing inputs')
    seen = set()
    count = 0
    for mode in modes:
        items = results['events'][mode]
        meta = items[0]
        require(meta['label'] == 'boot' and meta['stage'] == mode and meta['uid'] == 1000 and meta['kernel']
                and re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', meta['boot'])
                and meta['boot'] not in seen, 'Missing new login')
        seen.add(meta['boot'])
        same(items[-1], dict(label='finish', stage=mode, unchanged=True, media=mode in media),
             'Missing final state or unexpected medium')
        steps = [e for e in items[1:-1] if e['label'] == 'step']
        expected = reference['steps'] if mode in media else []
        same(steps, [dict(label='step', index=i, row=row) for i, row in enumerate(expected)],
             'Different Windows observations in ' + mode)
        count += invocations(mode, [e for e in items if e['label'] == 'invocation'])
        others = [e for e in items[1:-1] if e['label'] not in ('step', 'invocation')]
        if collisions:
            same(others, [dict(label='separation', same_names=True, editor_scale=125, gauge_scale=200,
                               events_released=True)], 'Crossed settings or event names')
        else:
            same(others, controls(mode, numbers), 'Missing or incorrect stage checks for ' + mode)
    return dict(observations=len(reference['steps']), invocations=count, boots=len(seen))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--collisions', action='store_true', help='verify the independent Gauge experiment')
    parser.add_argument('reference', type=Path)
    parser.add_argument('results', type=Path)
    args = parser.parse_args()
    try:
        print('NEKO_PAIR_VERIFIED', json.dumps(replay(args.reference, args.results,
                                                      collisions=args.collisions), sort_keys=True))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError) as error:
        sys.exit(f'NEKO_PAIR_INVALID {error}')
