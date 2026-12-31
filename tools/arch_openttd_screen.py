"""Read the actual 1280×800 desktop, outside the application. No in-game state or OCR service."""
import hashlib
import time

from arch_report import require
import arch_vm as vm
import windows_wind_pixels as screen

SIZE = (1280, 800)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def read(qmp, path):
    qmp.execute('screendump', {'filename': str(path), 'format': 'ppm'})
    raw = vm.read_regular(path)
    w, h, rgb = screen.ppm(raw)
    require((w, h) == SIZE, 'Unexpected game display')
    return raw, rgb


def crop(rgb, x, y, w, h):
    return b''.join(rgb[p:p+3*w] for p in (3*(row*SIZE[0]+x) for row in range(y, y+h)))


def income(rgb):
    # The English finances window at 1× shows a dark + sign immediately before the £ and three digits.
    cell = crop(rgb, 546, 126, 50, 11)
    grey = cell[0:3]
    if not (105 <= min(grey) <= max(grey) <= 150):
        return None
    ink = [c < 50 for c in cell[::3]]
    if not all(ink[(row+2)*50+x] == (x == 4 or row == 4) for x in range(9) for row in range(9)):
        return None
    if not all(sum(ink[y*50+x+i] for i in range(8) for y in range(11)) >= 12 for x in (11, 21, 31, 41)):
        return None
    return digest(cell)


def observe(rgb):
    value = income(rgb)
    require(value is not None, 'No positive road revenue at the expected location')
    date = crop(rgb, 155, 783, 170, 15)
    require(sum(c > 210 for c in date[::3]) > 50, 'No date in the bottom bar')
    return dict(income=value, finances=digest(crop(rgb, 2, 34, 595, 143)), date=digest(date))


def await_fare(qmp, path, previous):
    deadline = time.monotonic() + 170
    while time.monotonic() < deadline:
        _, rgb = read(qmp, path)
        value = income(rgb)
        if value and value != previous:
            return value
        time.sleep(1.0)
    raise RuntimeError('No new revenue visible before the game deadline')


def capture(qmp, path, target, *, figures=False):
    raw, rgb = read(qmp, path)
    data = screen.png(raw)
    if target.exists() or target.is_symlink():
        vm.safe_regular(target, writable=True)
    # Write a complete screenshot before replacing the previous observation.
    temp = path.with_suffix('.png')
    with temp.open('xb') as f:
        f.write(data)
    temp.replace(target)
    result = {'png': digest(data)}
    if figures:
        result.update(observe(rgb))
    return result
