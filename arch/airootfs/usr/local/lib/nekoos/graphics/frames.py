"""On-demand rendering checks. Always measure each ABI and renderer in its own child."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

import diagnostics
from renderer import name as clean_label

HERE = Path(__file__).resolve().parent
CASES = ((64, 'opengl'), (64, 'vulkan'), (32, 'opengl'), (32, 'vulkan'))
APIS = {'opengl': 'OpenGL', 'vulkan': 'Vulkan'}
LIBS = ('sdl3 libglvnd mesa vulkan-icd-loader vulkan-swrast vulkan-intel vulkan-radeon vulkan-nouveau '
        'vulkan-virtio nvidia-utils llvm-libs libdrm glibc').split()
VERSIONS = set(LIBS) | {'lib32-' + k for k in LIBS} | {'linux', 'nvidia-open', 'nvidia-open-dkms', 'nvidia-prime'}
PRIME = Path('/usr/bin/prime-run')
OFFLOAD = {'__NV_PRIME_RENDER_OFFLOAD': '1', '__VK_LAYER_NV_optimus': 'NVIDIA_only',
           '__GLX_VENDOR_LIBRARY_NAME': 'nvidia'}
PRIME_ERRORS = {'prime-guest', 'prime-card', 'prime-driver', 'prime-tool', 'prime-abi'}
UNAVAILABLE = {'loader32', 'probe32', 'probe64', 'sdl-library', 'sdl-symbols', 'sdl-version', 'display', 'window',
               'renderer', 'gl-context', 'vk-device', 'vk-properties', 'not-executable'} | PRIME_ERRORS
FAILED = {'cpu-clock', 'core-limit', 'missing-name', 'invalid-name', 'vk-name', 'vsync', 'size', 'initial-size',
          'resize', 'resize-timeout', 'size-changed', 'backend-changed', 'adapter-changed', 'window-title', 'inject',
          'draw', 'readback', 'pixels', 'present', 'input-timeout', 'timeout', 'invalid-output', 'crash', 'changed'}
SOFTWARE = re.compile('llvmpipe|softpipe|swrast|software rasterizer|swiftshader|lavapipe', re.I)
PCI = re.compile('[a-f0-9]{4}:[a-f0-9]{4}')
CLASSES = {'opengl': ('unknown', 'accelerated', 'cpu'), 'vulkan': ('unknown', 'integrated', 'discrete', 'virtual', 'cpu')}


def require(ok):
    if not ok:
        raise ValueError('Malformed rendering result')


def outcome(bits, api, reason):
    require(reason in UNAVAILABLE | FAILED | {'cancelled'})
    status = 'unavailable' if reason in UNAVAILABLE else 'cancelled' if reason == 'cancelled' else 'failed'
    return dict(bits=bits, api=api, status=status, reason=reason)


def number(text, minimum=0, maximum=2**63 - 1):
    require(re.fullmatch(r'-?(0|[1-9][0-9]{0,18})', text))
    value = int(text)
    require(minimum <= value <= maximum)
    return value


def summarize(times, cpu):
    require(len(times) == 120 and all(type(t) is int and 0 < t <= 90 * 10**9 for t in times))
    require(type(cpu) is int and 0 < cpu <= 90 * 10**6 * 4096)
    ordered = sorted(times)
    return dict(p50_ns=ordered[59], p95_ns=ordered[113], max_ns=ordered[-1], wall_ns=sum(times),
                cpu_us=cpu, cpu_percent=round(cpu * 100000 / sum(times), 2))


def nvml_evidence(system, row):
    sm = row.get('nvml_sm_percent')
    version = system.get('nvidia_module', '-')
    packages = system.get('packages', {})
    library = packages.get('nvidia-utils', '')
    return (type(sm) is int and 1 <= sm <= 100 and not row['engine_ns'] and row['driver'] == 'nvidia'
            and (row['pci'] or '').startswith('10de:') and version != '-' and library.rsplit('-', 1)[0] == version
            and (row['bits'] == 64 or packages.get('lib32-nvidia-utils') == library))


def xe_activity(row):
    """Linux Xe counts active and elapsed GPU ticks per RCS client, not nanoseconds."""
    sample = row['drm_cycles']
    if (type(sample) is not dict or set(sample) != {'engine', 'busy', 'total', 'capacity'}
            or sample['engine'] != 'rcs' or row['driver'] != 'xe' or not (row['pci'] or '').startswith('8086:')
            or row['class'] not in ('accelerated', 'integrated', 'discrete')):
        return False
    busy, total, capacity = (sample[k] for k in ('busy', 'total', 'capacity'))
    return (all(type(v) is int and 0 < v <= 2**63 - 1 for v in (busy, total, capacity))
            and capacity < 2**32 and busy <= total * capacity)


def counter(system, row):
    """Each probe record carries exactly one kind of per-process activity."""
    engine = row['engine_ns']
    if type(engine) is not int:
        return False
    if 'drm_cycles' in row:
        return engine == 0 and 'nvml_sm_percent' not in row and xe_activity(row)
    if 'nvml_sm_percent' in row:
        return engine == 0 and nvml_evidence(system, row)
    return engine > 0


def classify(system, row):
    """Report observed counters, never certify a physical machine from a renderer string."""
    if row['class'] == 'cpu' or SOFTWARE.search(row['renderer']):
        return 'software'
    if (row['class'] == 'virtual' or any(c['branch'] == 'virtual' for c in system['cards'])
            or system['environment'] not in ('none', 'unknown')):
        return 'virtual'
    if system['environment'] == 'unknown':
        return 'unknown'
    match = [c for c in system['cards'] if c['pci'] == row['pci']]
    if (not system['complete'] or len(match) != 1 or row['class'] not in ('accelerated', 'integrated', 'discrete')
            or not counter(system, row)
            or row['driver'] not in ('amdgpu', 'nouveau', 'i915', 'xe', 'nvidia', 'nvidia-drm')):
        return 'unknown'
    card = match[0]
    known = {'8086': ('i915', 'xe'), '1002': ('amdgpu',), '10de': ('nouveau', 'nvidia')}
    if (card['driver'] not in known.get(card['pci'][:4], ())
            or row['driver'].removesuffix('-drm') != card['driver']):
        return 'unknown'
    return 'observed'


def parse(text, code, bits, api, interactive, system):
    require((bits, api) in CASES and 0 < len(text) <= 8192 and text.endswith('\n') and text.count('\n') == 1)
    tag, given_bits, given_api, *values = text[:-1].split('\t')
    require((given_bits, given_api) == (str(bits), api))
    if tag == 'error1':
        require(code == 1 and len(values) == 1)
        return outcome(bits, api, values[0])
    require(code == 0 and len(values) == {'scene1': 14, 'scene2': 15, 'scene3': 17}.get(tag))
    sm, cycles = None, None
    if tag == 'scene2':
        sm = number(values.pop(), 1, 100)
    elif tag == 'scene3':
        cycles = dict(engine='rcs', busy=number(values[14], 1), total=number(values[15], 1),
                      capacity=number(values[16], 1, 2**32 - 1))
        values = values[:14]
    sdl, video, renderer, version, kind, pci, driver, active, key, vsync, first, cpu, elapsed, samples = values
    require(key in (('keyboard', 'pointer') if interactive else ('synthetic',)))
    require(kind in CLASSES[api] and re.fullmatch('[a-z0-9_-]{1,24}', video))
    require(pci == '-' or PCI.fullmatch(pci))
    require(re.fullmatch('[a-zA-Z0-9_-]{1,48}', driver))
    active = number(active)
    if cycles is not None:
        require(active == 0)
    elif sm is None:
        require((active > 0) == (driver != '-') and (not active or pci != '-'))
    else:
        require(active == 0 and driver == 'nvidia' and pci.startswith('10de:')
                and kind == ('accelerated' if api == 'opengl' else 'discrete'))
    require(renderer.isascii() and version.isascii() and renderer.isprintable() and version.isprintable())
    clean, release = clean_label(renderer), clean_label(version)
    require(clean and release)
    timings = [number(t, 1) for t in samples.split(',')]
    stats = summarize(timings, number(cpu, 1))
    require(stats['wall_ns'] == number(elapsed, 1, 90 * 10**9))
    result = dict(status='passed', api=api, bits=bits, sdl=number(sdl, 3002000, 3999999),
                  video=video, renderer=clean, version=release, pci=None if pci == '-' else pci,
                  driver=None if driver == '-' else driver, engine_ns=active, input=key,
                  vsync=number(vsync, -1, 1000), first_us=number(first, 1, 90 * 10**6),
                  before=[448, 252], after=[576, 324], points=27, warmup=30, frame_ns=timings, **stats)
    if sm is not None:
        result['nvml_sm_percent'] = sm
    result['class'] = kind
    if cycles is not None:
        result['drm_cycles'] = cycles
        require(xe_activity(result))
    result['mode'] = classify(system, result)
    return result


def detect(system):
    if system['firmware'] == 'wsl' or 'microsoft-standard-wsl' in system['kernel'].lower():
        return 'wsl'
    try:
        proc = subprocess.run(['/usr/bin/systemd-detect-virt'], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=4, text=True, env={'PATH': '/usr/bin', 'LC_ALL': 'C'})
        value = proc.stdout.strip()
        if proc.returncode == 1 and value == 'none':
            return 'none'
        if proc.returncode == 0 and value != 'none' and re.fullmatch('[a-z0-9_-]{1,32}', value):
            return value
    except diagnostics.ERRORS:
        pass
    return 'unknown'


def packages():
    result = {}
    for line in diagnostics.command('/usr/bin/pacman', '-Q').splitlines():
        package, version = line.split()
        if package in VERSIONS:
            require(package not in result and re.fullmatch('[a-zA-Z0-9_+:.~-]{1,99}', version))
            result[package] = version
    return dict(sorted(result.items()))


def probe(bits):
    require(bits in (32, 64))
    return HERE / ('probe32' if bits == 32 else 'probe')


def files():
    result = {}
    for bits in (32, 64):
        binary = probe(bits)
        if binary.is_file() and not binary.is_symlink() and binary.stat().st_size <= 16 * 1024**2:
            with binary.open('rb') as f:
                result[str(bits)] = hashlib.sha256(f.read()).hexdigest()
    return result


def export_report(destination, runs, stamp=Path('/usr/share/nekoos/live-build.json')):
    """Save only the selected measurements. Never overwrite another file or export host paths."""
    build = None
    if stamp.is_file():
        raw = stamp.read_bytes()
        meta = json.loads(raw)
        commit = meta['git_commit']
        require(re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', commit))
        build = dict(commit=commit, sha256=hashlib.sha256(raw).hexdigest())
    data = dict(schema=2 if 'return' in runs else 1, kind='neko-gpu', build=build,
                runs=runs, physical_verified=False)
    payload = (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()
    fd = os.open(destination, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        except OSError:
            # A full USB drive must not leave a partial report under the chosen name.
            if os.path.samestat(destination.lstat(), os.fstat(fd)):
                destination.unlink()
            raise


def context():
    state, _ = diagnostics.inventory(diagnostics.command(probe(64)))
    keys = ('pci', 'driver', 'module', 'branch')
    return dict(kernel=state['kernel'], nvidia_module=state['nvidia_module'], complete=state['complete'],
                environment=detect(state), cards=[{k: c[k] for k in keys} for c in state['cards']],
                packages=packages(), helpers=files(), outputs=diagnostics.read_outputs(state['cards']))


def prime_blocker(system):
    """A request for offload must never silently become the default test."""
    if system['environment'] != 'none' or any(card['branch'] == 'virtual' for card in system['cards']):
        return 'prime-guest'
    cards = [c for c in system['cards'] if c['pci'].startswith('10de:')]
    if not system['complete'] or not cards:
        return 'prime-card'
    version = system['nvidia_module']
    if (version == '-' or not any(c['driver'] == 'nvidia' for c in cards)
            or system['packages'].get('nvidia-utils', '').rsplit('-', 1)[0] != version):
        return 'prime-driver'
    if 'nvidia-prime' not in system['packages']:
        return 'prime-tool'
    return None


def prime_environment():
    # The Arch wrapper forks a child. Read just its three selectors once, then
    # own the actual renderer PID for cancellation, elapsed time and sampling.
    if (not PRIME.is_file() or PRIME.is_symlink() or PRIME.stat().st_uid != 0
            or PRIME.stat().st_mode & 0o022):
        return None
    proc = subprocess.run([PRIME, '/usr/bin/env', '-0'], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=5, env={'PATH': '/usr/bin', 'LC_ALL': 'C'})
    if proc.returncode:
        return None
    selected = {}
    for pair in proc.stdout.split(b'\0'):
        key, _, value = pair.partition(b'=')
        name = key.decode('ascii')
        if name in OFFLOAD:
            require(name not in selected)
            selected[name] = value.decode('ascii')
    return selected if selected == OFFLOAD else None


def scene_environment(selectors=None):
    env = dict(os.environ, PATH='/usr/bin')
    for key in (*OFFLOAD, '__NV_PRIME_RENDER_OFFLOAD_PROVIDER', 'DRI_PRIME', 'MESA_VK_DEVICE_SELECT'):
        env.pop(key, None)
    if selectors is not None:
        require(selectors == OFFLOAD)
        env.update(selectors)
    return env


def on_nvidia(case):
    return (case.get('mode') == 'observed' and case.get('driver') in ('nvidia', 'nvidia-drm')
            and (case.get('pci') or '').startswith('10de:'))


def successful(report):
    return all(c['status'] == 'passed' and (report.get('requested') != 'nvidia-prime' or on_nvidia(c))
               for c in report['cases']) and len(report['cases']) == len(CASES)


def run_case(bits, api, interactive, system, cancel=None, selectors=None):
    require((bits, api) in CASES)
    if bits == 32 and not Path('/lib/ld-linux.so.2').is_file():
        return outcome(bits, api, 'loader32')
    if str(bits) not in system['helpers']:
        return outcome(bits, api, 'probe' + str(bits))
    if selectors and bits == 32 and system['packages'].get('lib32-nvidia-utils') != system['packages']['nvidia-utils']:
        return outcome(bits, api, 'prime-abi')
    cmd = [probe(bits), '--render', api, '--interactive' if interactive else '--auto']
    deadline = time.monotonic() + (90 if interactive else 45)
    try:
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=scene_environment(selectors)) as proc:
            try:
                while True:
                    if cancel and cancel.is_set():
                        return outcome(bits, api, 'cancelled')
                    if time.monotonic() >= deadline:
                        return outcome(bits, api, 'timeout')
                    try:
                        raw, _ = proc.communicate(timeout=.2)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        if proc.returncode < 0:
            return outcome(bits, api, 'crash')
        return parse(raw.decode('ascii'), proc.returncode, bits, api, interactive, system)
    except OSError:
        return outcome(bits, api, 'not-executable')
    except (ValueError, KeyError, TypeError):
        return outcome(bits, api, 'invalid-output')


def measure(interactive=False, cancel=None, progress=None, *, prime=False):
    system = context()
    cases = []
    selectors = None
    blocked = prime_blocker(system) if prime else None
    if prime and not blocked:
        try:
            selectors = prime_environment()
        except diagnostics.ERRORS:
            pass
        if not selectors:
            blocked = 'prime-tool'
    for bits, api in CASES:
        if (cancel and cancel.is_set()) or (cases and cases[-1]['status'] == 'cancelled'):
            cases.append(outcome(bits, api, 'cancelled'))
            continue
        if progress:
            progress(bits, api)
        cases.append(outcome(bits, api, blocked) if blocked else
                     run_case(bits, api, interactive, system, cancel, selectors))
    if system != context():
        # A concurrent driver update makes even the successful timings ambiguous.
        cases = [outcome(bits, api, 'changed') for bits, api in CASES]
    result = dict(schema=1, interactive=interactive, system=system, cases=cases, physical_verified=False)
    if prime:
        result['requested'] = 'nvidia-prime'
    return result


def collect_runs(previous, result):
    """Keep the original automatic run for precisely one auto → PRIME → auto sequence."""
    if not result or any(row.get('reason') == 'changed' for row in result['cases']):
        return {}
    if any(entry['system'] != result['system'] for entry in previous.values()):
        previous = {}
    if result.get('requested') == 'nvidia-prime':
        baseline = previous.get('return', previous.get('auto'))
        return {'auto': baseline, 'nvidia-prime': result} if baseline else {'nvidia-prime': result}
    if tuple(previous) == ('auto', 'nvidia-prime'):
        return {**previous, 'return': result}
    if tuple(previous) == ('nvidia-prime',):
        # The user started with PRIME. Allow comparison, but do not claim a return.
        return {**previous, 'auto': result}
    return {'auto': result}


def comparison_summary(series):
    rows = {key: {case['api'] + str(case['bits']): case for case in run['cases']}
            for key, run in series.items()}
    return feedback(series['auto']['system'], rows)['summary']


def problem(case, prime):
    """Distinguish a measured frame from counters on the requested adapter."""
    if case['status'] != 'passed':
        return case['reason']
    if case['mode'] != 'observed':
        return case['mode']
    if prime and not on_nvidia(case):
        return 'other-gpu'
    return None


def next_step(reason, bits, api):
    if reason in ('loader32', 'probe32', 'probe64', 'not-executable'):
        return f'Проверьте модуль теста и загрузчик для {bits} бит в образе Live GPU.'
    if reason in ('sdl-library', 'sdl-symbols', 'sdl-version'):
        return f'Проверьте библиотеку SDL3 для {bits} бит в образе Live GPU.'
    if reason in ('renderer', 'gl-context', 'vk-device', 'vk-properties'):
        return f'Проверьте драйвер {APIS[api]} и его библиотеки для {bits} бит.'
    if reason in ('input-timeout', 'inject'):
        return 'Повторите тест и нажмите пробел в окне сцены.'
    if reason in ('window', 'display', 'resize-timeout', 'size', 'resize', 'initial-size', 'size-changed'):
        return 'Верните обычный масштаб, освободите место для окна и повторите тест.'
    if reason in ('pixels', 'readback', 'present', 'draw'):
        return 'Ошибка проверки кадра. Повторите на прежней сборке и сравните этот режим.'
    if reason in ('adapter-changed', 'backend-changed', 'changed'):
        return 'Конфигурация изменилась. Повторите обе серии без переключения экрана.'
    return {
        'software': f'Кадры рисует CPU. Проверьте драйвер и библиотеки для {bits} бит.',
        'unknown': 'Нет подтверждения по счётчику процесса. Проверьте драйвер и повторите замер.',
        'virtual': 'Для проверки ускорения загрузите Live GPU на самом компьютере.',
        'cancelled': 'Проверка отменена. Запустите её ещё раз.',
        'prime-card': 'Проверьте, видна ли NVIDIA в списке видеокарт.',
        'prime-many': 'Обнаружено несколько карт NVIDIA. Однозначно выбрать одну не удалось.',
        'prime-driver': 'Проверьте загрузку модуля NVIDIA и совпадение версии с nvidia-utils.',
        'prime-tool': 'Проверьте prime-run из пакета nvidia-prime.',
        'prime-abi': 'Сверьте версии nvidia-utils и lib32-nvidia-utils.',
        'not-restored': 'Выбрана другая карта. Проверьте драйверы и повторите тест без смены экрана.',
        'other-gpu': 'Сцена выбрала другую карту. Проверьте PRIME и повторите запуск.',
    }.get(reason, 'Повторите тест. Если сбой повторится, сохраните отчёт с кодом ошибки.')


def feedback(system, runs):
    """Share the same per-API advice between the desktop and the exported report."""
    counts, problems = {}, []
    returning = 'return' in runs
    matched = 0
    for key in (('auto', 'nvidia-prime', 'return') if returning else ('auto', 'nvidia-prime')):
        count = 0
        for bits, api in CASES:
            slot = api + str(bits)
            case = runs[key][slot]
            reason = problem(case, key == 'nvidia-prime')
            if reason is None:
                count += 1
                if key == 'return':
                    prior = runs['auto'][slot]
                    if problem(prior, False) is None:
                        if (case['pci'], case['driver']) == (prior['pci'], prior['driver']):
                            matched += 1
                        else:
                            reason = 'not-restored'
            if reason:
                problems.append(dict(run=key, bits=bits, api=api, reason=reason))
        counts[key] = count
    prefix = f"По счётчикам процесса · автовыбор {counts['auto']}/4 · NVIDIA PRIME {counts['nvidia-prime']}/4."
    if returning:
        prefix = prefix[:-1] + f" · после PRIME {counts['return']}/4 · совпало с автовыбором {matched}/4."
    if system['environment'] == 'unknown':
        action = 'Среда не определена. Повторите тест при прямой загрузке Live GPU.'
    elif prime_blocker(system) == 'prime-guest':
        action = 'В виртуальной среде PRIME не проверяется. Загрузите Live GPU на самом компьютере.'
    elif problems:
        first = problems[0]
        api, bits, reason = first['api'], first['bits'], first['reason']
        if reason == 'prime-card' and system['complete'] and not any(
                c['pci'].startswith('10de:') for c in system['cards']):
            action = 'NVIDIA не обнаружена. Запрос PRIME для неё недоступен.'
        else:
            mode = {'auto': 'Автовыбор', 'nvidia-prime': 'PRIME', 'return': 'После PRIME'}[first['run']]
            action = f'{mode} · {APIS[api]} {bits}. ' + next_step(reason, bits, api)
    elif not system.get('outputs', {}).get('complete'):
        action = 'Подключение экрана не определено. Повторите замер в Live GPU с проверкой выходов.'
    elif not any(p['state'] == 'active' for p in system['outputs']['ports']):
        action = 'Активный выход не найден. Проверьте экран и повторите тест.'
    elif returning:
        action = 'Во всех режимах после PRIME снова выбраны исходные карты.'
    else:
        action = 'Повторите автовыбор после PRIME и сравните карты по каждому режиму.'
    result = dict(auto_observed=counts['auto'], prime_observed=counts['nvidia-prime'],
                  problems=problems, summary=f'{prefix} {action}')
    if returning:
        result.update(return_observed=counts['return'], matched_auto=matched)
    return result


# The active-window check is deliberately separate from the labelled test scenes.
# A driver's per-process reading is not itself a GPU binding or a frame rate.
WINDOW_ERRORS = {'display', 'owner', 'process', 'focus', 'changed', 'appid', 'core-limit', 'xcb-library',
                 'xcb-symbol', 'extension', 'xcb-event', 'xcb-reply', 'selection', 'overflow'}
WINDOW_DRIVERS = {'i915': '8086', 'xe': '8086', 'nvidia': '10de', 'nouveau': '10de', 'amdgpu': '1002'}
PRIME_COMMAND = 'prime-run %command%'


def game_prime(system):
    reason = prime_blocker(system)
    if reason:
        return reason
    if sum(c['pci'].startswith('10de:') for c in system['cards']) != 1:
        return 'prime-many'
    if system['packages'].get('lib32-nvidia-utils') != system['packages']['nvidia-utils']:
        return 'prime-abi'
    return '' if prime_environment() == OFFLOAD else 'prime-tool'


def window_result(raw, code, game, system):
    require(type(raw) is bytes and 0 < len(raw) <= 256 and raw.count(b'\n') == 1 and raw.endswith(b'\n'))
    fields = raw[:-1].decode('ascii').split(' ')
    if code == 1 and len(fields) == 2 and fields[0] == 'UNAVAILABLE' and fields[1] in WINDOW_ERRORS:
        return dict(status='unavailable', reason=fields[1])
    require(code == 0 and len(fields) == 9)
    version, scope, request, shown, changed, unit, pci, driver, amount = fields
    require(version == 'WINDOW1' and scope == ('steam' if game else 'window')
            and request in ('nvidia', 'unset', 'custom'))
    shown, changed = number(shown, 0, 100000), number(changed, 0, 1000)
    if unit in ('none', 'uncertain'):
        require((pci, driver, amount) == ('-', '-', '0'))
    else:
        require(unit in ('drm-ns', 'xe-cycles', 'nvml-sm') and driver in WINDOW_DRIVERS
                and PCI.fullmatch(pci) and pci[:4] == WINDOW_DRIVERS[driver] and pci[5:] not in ('0000', 'ffff'))
        require((unit != 'xe-cycles' or driver == 'xe') and (unit != 'nvml-sm' or driver == 'nvidia'))
        number(amount, 1, 100 if unit == 'nvml-sm' else 2**63 - 1)
    local = (system['environment'] == 'none' and system['complete'] is True and bool(system['cards'])
             and not any(card['branch'] == 'virtual' for card in system['cards']))
    signal = dict(source=unit)
    if unit not in ('none', 'uncertain'):
        cards = [c for c in system['cards'] if c['pci'] == pci]
        if not local or len(cards) != 1 or cards[0]['driver'] != driver:
            signal = dict(source='uncertain')
        else:
            signal.update(pci=pci, driver=driver, value=int(amount))
    return dict(status='sampled', scope=scope, request=request, presentations=shown, updates=changed,
                local=local, activity=signal)


def observe_window(appid=None, cancel=None):
    """Observe for two seconds. A requested SteamAppId must be present in this process."""
    if appid is not None:
        require(type(appid) is str)
        number(appid, 1, 2**32 - 1)
    try:
        if cancel and cancel.is_set():
            return dict(status='unavailable', reason='cancelled')
        cmd = [probe(64), '--window-gpu'] + ([appid] if appid else [])
        env = {k: os.environ[k] for k in ('DISPLAY', 'XAUTHORITY', 'HOME') if k in os.environ}
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env) as proc:
            try:
                end = time.monotonic() + 9
                while time.monotonic() < end:
                    if cancel and cancel.is_set():
                        return dict(status='unavailable', reason='cancelled')
                    try:
                        raw, _ = proc.communicate(timeout=.2)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                else:
                    return dict(status='unavailable', reason='timeout')
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        return window_result(raw, proc.returncode, bool(appid), context() if not proc.returncode else {})
    except diagnostics.ERRORS:
        return dict(status='unavailable', reason='invalid-output')


def window_description(row):
    if row['status'] != 'sampled':
        return {
            'appid': 'У окна другой AppID или он не указан. Переключитесь в игру, запущенную из Steam.',
            'focus': 'Нет постоянного фокуса. Переключитесь в нужное окно до конца отсчёта.',
            'changed': 'Окно или процесс сменился. Повторите на стабильной сцене.',
            'owner': 'X11 не подтвердил локального владельца окна.',
            'process': 'Процесс недоступен. Не меняйте права доступа ради проверки.',
            'cancelled': 'Проверка отменена.',
        }.get(row['reason'], 'Не удалось проверить окно X11. Повторите в обычном сеансе NekoOS.')
    parts = []
    signal = row['activity']
    if not row['local']:
        parts.append('В этом окружении нельзя подтвердить физическую видеокарту.')
    elif 'pci' not in signal:
        parts.append('Не удалось определить активную карту процесса.')
    else:
        vendor = {'8086': 'Intel', '1002': 'AMD', '10de': 'NVIDIA'}[signal['pci'][:4]]
        detail = 'Нагрузка вычислительных блоков' if signal['source'] == 'nvml-sm' else 'Графическая активность'
        parts.append(f"{detail} процесса на {vendor} ({signal['pci']}, {signal['driver']}).")
        if row['request'] == 'nvidia' and vendor != 'NVIDIA':
            parts.append('Запрошена NVIDIA, но активность видна на другой карте.')
    if row['scope'] == 'steam':
        parts.append('AppID процесса совпал.')
    parts.append({'nvidia': 'Процесс получил параметры NVIDIA PRIME.',
                  'custom': 'В процессе нестандартные параметры NVIDIA.',
                  'unset': 'Параметров NVIDIA PRIME в процессе нет.'}[row['request']])
    if row['presentations']:
        parts.append(f"X11 подтвердил показы кадров за 2 с — {row['presentations']}.")
    elif row['updates']:
        parts.append('Окно обновлялось. Подтверждений показа кадра от X11 нет.')
    else:
        parts.append('Изменений окна и показов кадра не обнаружено.')
    return ' '.join(parts)


def window_warning(row):
    """Missing or conflicting evidence deserves the same caution as a failed check."""
    return (row['status'] != 'sampled' or 'pci' not in row['activity']
            or row['request'] == 'nvidia' and not row['activity']['pci'].startswith('10de:'))
