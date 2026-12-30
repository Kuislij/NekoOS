"""Replay WinMM cursor observations independently of the media decoder or screen."""
import re

from arch_report import require
from windows_wind_report import decode, fixed, integer, sha

SOURCE = 'compat/windows/probes/tide/tide.cpp'
SOURCE_SHA = '59516c433fdf60799dd51fc2ea38aec9cbf0bd0a3850d479e7033677def0cbad'
REFERENCE = 'docs/validation/tide-windows-2026-12-30.json'
REFERENCE_SHA = '186e2030b74953ae7f35d0c28a2bf5d90d720ac75c11b29215d28cc363867758'
BINARIES = {'x86': 'd64c3362b1d23e6871967f6b05b24d1d59ada97f30b5d8cdb8ab498c1da9a7cb',
            'x64': '71d22eb6af92e1f1daedc111fb99f0726a84c710f4a5c735ecea2c984581fefc'}
STAGES = {'empty': 'e', 'written': 'w', 'queued': 'q', 'playing': 'p', 'paused': 'h',
          'still': 's', 'resumed': 'r', 'done': 'd', 'reset': 'z'}


def trial(data, arch):
    fixed(data, dict(bits={'x86': 32, 'x64': 64}[arch], frequency=48000, length=96000),
          ('observations',), 'clock format')
    rows = data['observations']
    require(type(rows) is list and 9 <= len(rows) <= 1800, 'Wrong number of WinMM samples')
    stages = []
    end = 0
    for row in rows:
        require(type(row) is list and len(row) == 4, 'Invalid WinMM sample')
        key, before, after, position = row
        require(type(key) is str and key in STAGES and integer(before, end, 10000000)
                and integer(after, before, 10000000) and integer(position, 0, 0xffffffff), 'Wrong WinMM values')
        stages.append(STAGES[key])
        end = after
    require(re.fullmatch('ewqp+hsr+dz', ''.join(stages)), 'Missing or misplaced clock phase')
    paused = stages.index('h')
    still = paused + 1
    start = rows[2][2]
    hold = rows[still][1] - rows[paused][2]
    # Sleep() is subject to timer granularity. Allow one scheduler tick in the recorded waits.
    require(start - rows[1][2] >= 100000 and hold >= 130000 and rows[paused][2] - start >= 540000,
            'Clock sample does not span the scheduled interval')
    # Exact integer comparison. Convert to milliseconds only for display.
    lead = max(pos * 1000 - 48 * (stop - start - (hold if i >= still else 0))
               for i, (_, _, stop, pos) in enumerate(rows) if 3 <= i < len(rows)-1)
    failures = []
    if any(row[3] != 0 for row in rows[:3]):
        failures.append('before-start')
    if not 0 < rows[paused][3] < 96000 or not any(0 < row[3] < 96000 for row in rows[still+1:-2]):
        failures.append('progress')
    if any(b[3] < a[3] for a, b in zip(rows, rows[1:-1])):
        failures.append('backwards')
    if rows[paused][3] != rows[still][3]:
        failures.append('pause')
    if rows[-2][3] != 96000:
        failures.append('end')
    if rows[-1][3]:
        failures.append('reset')
    if lead > 1600000:
        failures.append('ahead')
    return dict(observations=len(rows), first=rows[3][3], last=rows[-2][3],
                max_lead_ms=round(lead / 48000, 3), failures=failures)


def assess(observations, guest=False):
    require(type(observations) is dict and observations.keys() == BINARIES.keys(), 'Expected x86 and x64')
    out = {}
    for arch, digest in BINARIES.items():
        rows = observations[arch]
        require(type(rows) is list and len(rows) == 2, 'Expected two clock trials')
        for n, data in enumerate(rows, 1):
            if guest:
                fixed(data, dict(program=digest, libraries=['winmm.dll']),
                      ('data',), 'clock executable or WinMM library')
                data = data['data']
            out[f'{arch}-{n}'] = trial(data, arch)
    return out


def windows(raw):
    require(sha(raw) == REFERENCE_SHA, 'Changed WinMM reference')
    data = decode(raw)
    fixed(data, dict(schema=1, suite='neko-tide-1', compiler='19.44.35228.0', sdk='10.0.26100.0',
                     windows='10.0.26300.0', sources={'tide.cpp': SOURCE_SHA}, binaries=BINARIES),
          ('observations',), 'clock reference metadata')
    result = assess(data['observations'])
    require(all(not trial['failures'] for trial in result.values()), 'Clock reference failed')
    return result
