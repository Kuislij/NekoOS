"""Pixel evidence shared between the reference, offline guest and independent screen capture."""
import base64
import hashlib
import re
import struct
import zlib

# Order and tolerances declared in docs/windows-graphics.md before either render.
POINTS = (
    ('sky', 160, 24, '101c42'), ('moon', 52, 41, 'ffe6ae'),
    ('red', 191, 49, 'ef6055'), ('yellow', 211, 49, 'ffc65e'),
    ('aqua', 191, 69, '65d8ca'), ('violet', 211, 69, '9174d7'),
    ('far', 102, 112, '955071'), ('near', 123, 115, '36768c'),
    ('haze', 68, 114, '6c96ae'), ('bridge', 28, 158, '181b36'),
    ('lamp', 21, 21, '666b93'),
)
COUNT = 25 * len(POINTS)


def ppm(raw):
    magic, size, maximum, data = raw.split(b'\n', 3)
    if magic != b'P6' or maximum != b'255' or not re.fullmatch(rb'[1-9]\d{2,3} [1-9]\d{2,3}', size):
        raise ValueError('Wind requires an unscaled RGB8 PPM')
    w, h = map(int, size.split())
    if not (640 <= w <= 8192 and 360 <= h <= 8192 and len(data) == 3 * w * h):
        raise ValueError('Invalid or truncated frame')
    return w, h, data


def png(raw):
    """Losslessly serialize the exact displayed data, without resizing or color mapping."""
    w, h, rgb = ppm(raw)

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data))

    stride = w * 3
    rows = b''.join(b'\0' + rgb[i:i+stride] for i in range(0, len(rgb), stride))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows, 6)) + chunk(b'IEND', b''))


def region(area, width, height):
    x, y, w, h = area
    if not (type(area) == list and all(type(v) == int for v in area)
            and 640 <= w <= width and 360 <= h <= height and 0 <= x <= width - w and 0 <= y <= height - h):
        raise ValueError('Frame outside the visible screen')
    return x, y, w, h


def sample(raw, area=None):
    width, height, rgb = ppm(raw)
    area = [0, 0, width, height] if area is None else area
    x, y, w, h = region(area, width, height)
    scale = min(w / 320, h / 180)
    left, top = x + (w - scale*320) / 2, y + (h - scale*180) / 2
    patches = bytearray()
    for _, cx, cy, _ in POINTS:
        col = int(left + cx*scale)
        row = int(top + cy*scale)
        for iy in range(row-2, row+3):
            start = (iy*width + col-2)*3
            patches.extend(rgb[start:start+15])
    return dict(size=[width, height], area=area, sha256=hashlib.sha256(raw).hexdigest(),
                patches=base64.b64encode(patches).decode('ascii'))


def pixels(item, width, height, screen):
    if (set(item) != {'size', 'area', 'sha256', 'patches'} or type(item['size']) != list
            or not all(type(v) == int for v in item['size'])
            or not re.fullmatch('[a-f0-9]{64}', item['sha256'])):
        raise ValueError('Incomplete pixel evidence')
    if screen:
        if item['size'] != [1280, 800] or region(item['area'], *item['size'])[2:] != (width, height):
            raise ValueError('Unexpected guest screen size or window')
    elif item['size'] != [width, height] or region(item['area'], width, height) != (0, 0, width, height):
        raise ValueError('Unexpected back buffer')
    raw = base64.b64decode(item['patches'], validate=True)
    if len(raw) != COUNT*3 or base64.b64encode(raw).decode() != item['patches']:
        raise ValueError('Missing or ambiguous RGB samples')
    return raw


def compare(item, size, lamp, *, reference=None, screen=False):
    """All channels must pass against both analytic colors and the Windows observation."""
    raw = pixels(item, *size, screen)
    windows = None if reference is None else pixels(reference, *reference['size'], False)
    worst, exceptions = 0, 0
    for i, (name, _, _, base) in enumerate(POINTS):
        rgb = bytes.fromhex('53e3ad' if lamp and name == 'lamp' else base)
        limit = 12 if screen else 3 if name == 'haze' else 2
        outside = 0
        for offset in range(75*i, 75*i+75, 3):
            patch = raw[offset:offset+3]
            error = max(abs(a - b) for a, b in zip(patch, rgb, strict=True))
            if windows is not None:
                error = max(error, *(abs(a-b) for a, b in zip(patch, windows[offset:offset+3], strict=True)))
            worst = max(worst, error)
            outside += int(error > limit)
        if outside > int(screen):
            raise ValueError(f'Wind color mismatch at {name}, {outside} pixels outside tolerance')
        exceptions += outside
    return dict(max_channel_error=worst, outliers=exceptions)
