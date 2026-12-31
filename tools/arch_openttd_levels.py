"""Compare peaks of the game output with the independent virtual HDA output."""
from collections import Counter
import math

from arch_report import require
import arch_vm as vm


def trace(record, period):
    expected = {'frames', 'sha256', 'peaks'}
    frames, peaks = record['frames'], record['peaks']
    require(type(frames) is int and 10*48000 <= frames <= (48 if period == 10 else 96)*1024**2//4
            and vm.valid_digest(record['sha256']) and type(peaks) is list
            and 100 <= len(peaks) <= (frames+48*period-1)//(48*period), 'Missing game audio or unknown format')
    if period == 5:
        expected.update(('before', 'after'))
        a, b = record['before'], record['after']
        require(type(a) is type(b) is int and 0 <= a < b <= frames*4 + 44, 'Unexpected HDA recording interval')
    require(set(record) == expected, 'Unexpected audio record')
    n = (frames+479) // 480
    series = [[0]*n, [0]*n]
    prior = -1
    for pos, left, right in peaks:
        require(all(type(i) is int for i in (pos, left, right)) and prior < pos and pos % period == 0
                and pos*48 < frames and 0 <= min(left, right) <= max(left, right) < 32768
                and max(left, right) > 0, 'Invalid sample or duplicate timestamp')
        prior = pos
        for row, value in zip(series, (left, right)):
            row[pos//10] = max(row[pos//10], value)
    require(min(map(max, series)) >= 40, 'Missing stereo output')
    return series


def onsets(levels):
    # Detect separated bursts relative to the measured level of this output.
    threshold = max(levels)*0.18
    start, prev = [], -100
    for i, value in enumerate(levels):
        if value >= threshold:
            if i - prev > 18:
                start.append(i)
            prev = i
    require(12 <= len(start) <= 200, 'Not enough distinct effects, or unexpected background audio')
    return start


def similarity(a, b, delta):
    norm = math.sqrt(sum(x*x for x in a)*sum(y*y for y in b))
    return round(1000*sum(x*b[i+delta] for i, x in enumerate(a) if 0 <= i+delta < len(b)) / norm)


def match(source, device):
    # These traces start at different times. The alignment is not an output latency.
    left, right = trace(source, 10), trace(device, 5)
    x, y = ([max(pair) for pair in zip(*channels)] for channels in (left, right))
    a, b = onsets(x), onsets(y)
    votes = Counter(j-i for i in a for j in b)
    center = votes.most_common(1)[0][0]
    offset = max(range(center-4, center+5), key=lambda k: similarity(x, y, k))
    scores = [similarity(s, t, offset) for s, t in zip(left, right)]
    hits = sum(any(abs(j-i-offset) <= 6 for j in b) for i in a)
    require(min(scores) >= 880 and hits*5 >= 4*max(len(a), len(b)), 'Output differs from the game signal')
    return dict(game_bursts=len(a), output_bursts=len(b), matched=hits, similarity_per_mille=scores,
                alignment_ms=10*offset, game_peak=max(x), output_peak=max(y))
