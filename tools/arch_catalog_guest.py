"""Disposable Xfce guest only. Count read-only app queries and measure their painted results."""
import json
import os
from pathlib import Path
import sys


HERE = Path('/usr/local/lib/nekoos/apps')
DOCUMENT = 'org.xfce.mousepad'
VIEWER = 'org.xfce.ristretto'
FILES = 'org.xfce.Thunar'
BROWSER = 'org.mozilla.firefox'
ROWS = 384
SEQUENCE = {0: BROWSER, 1: VIEWER, 2: DOCUMENT, 3: FILES, 5: FILES, 7: DOCUMENT, 8: DOCUMENT}


def require(test, why):
    if not test:
        raise RuntimeError(why)


def expand(apps, packages):
    """Only add rows for existing packages. No invented provider for a real app."""
    import copy

    catalog = apps.local_catalog()
    source = apps.lookup(catalog, DOCUMENT)
    used = {variant['package'] for app in catalog['applications'] for variant in app['variants']}
    names = sorted(name for name, version in packages.items() if name not in used
                   and apps.TOKEN.fullmatch(name) and apps.TOKEN.fullmatch(version))
    require(len(names) >= ROWS, 'Not enough installed packages for the fixed fixture')
    mapping = {}
    for number, name in enumerate(names[:ROWS]):
        version = packages[name]
        entry = copy.deepcopy(source)
        identity = f'org.zzqa.Fixture{number:04d}'
        entry.update(id=identity, name=f'QA {number:04d}', publisher='QA', summary=f'QA {name}',
                     versions=[version])
        variant, = entry['variants']
        variant.update(package=name, publisher='QA', upstream=version, package_version=version,
                       evidence='QA list size fixture only', compatibility='unknown', trust='unknown')
        catalog['applications'].append(entry)
        mapping[identity] = [name, 'qa-never-launch.desktop']
    return apps.validate(catalog), mapping


def owner_prototype(path, package, version):
    """QA only. One exact English pacman owner/version record, or fail closed."""
    import subprocess
    result = subprocess.run(['/usr/bin/pacman', '-Qo', '--color', 'never', '--', str(path)],
                            env={'LC_ALL': 'C', 'PATH': '/usr/bin'}, capture_output=True, timeout=5)
    return (result.returncode == 0 and not result.stderr
            and result.stdout == f'{path} is owned by {package} {version}\n'.encode())


def check_owners(apps, packages):
    """Keep package ownership and version rejection identical on installed launchers."""
    import inspect
    checks = {}
    for identity in sorted(set(SEQUENCE.values())):
        package, name = apps.LAUNCHERS[identity]
        path = Path('/usr/share/applications') / name
        if package not in packages:
            require(not path.exists(), 'Unowned launcher')
            continue
        version = packages[package]
        require(path.is_file() and not path.is_symlink(), 'Missing Arch launcher')
        cases = ((path, package, version, True), (path, package, version + '.qa', False),
                 (path, 'thunar' if package != 'thunar' else 'mousepad', version, False),
                 (path.with_suffix('.qa-missing'), package, version, False))
        for file, owner, expected, ok in cases:
            require(apps.launcher_owner(file, owner, expected) is ok
                    and owner_prototype(file, owner, expected) is ok, 'Owner checks disagree on ' + name)
        checks[name] = len(cases)
    require(len(checks) >= 3, 'Need at least three locally owned launchers')
    return dict(cases=checks, source_bytes={k: len(inspect.getsource(fn).encode()) for k, fn in
                (('baseline', apps.launcher_owner), ('trial', owner_prototype))})


def query(stage, args):
    import time
    start = time.monotonic_ns()
    sys.path.insert(0, str(HERE))
    import neko_apps as apps

    require(stage in (0, 1, 2, 3, 5, 6, 7), 'Unexpected catalog request')
    require(args == ['overview', '--json'] or
            (len(args) == 4 and args[:2] == ['plan', '--json'] and args[2] in SEQUENCE.values()
             and args[3] == '--desktop'), 'Not a permitted read-only query')
    if os.environ.get('QA_OWNER') == 'single':
        apps.launcher_owner = owner_prototype
    if os.environ['QA_CATALOG'] == 'expanded':
        apps.CATALOG = Path.cwd() / 'expanded.json'
        apps.LAUNCHERS.update(apps.read_json(Path.cwd() / 'launchers.json'))
    counts = dict(pacman=0, vercmp=0, other=0)

    def audit(event, fields):
        if event == 'subprocess.Popen':
            name = os.path.basename(os.fsdecode(fields[0]))
            counts[name if name in counts else 'other'] += 1

    sys.addaudithook(audit)
    code = apps.main(args)
    counts.update(operation=args[0], stage=stage, elapsed_us=(time.monotonic_ns() - start) // 1000)
    with open('calls.ndjson', 'ab', buffering=0) as stream:
        stream.write((json.dumps(counts, separators=(',', ':')) + '\n').encode())
    return code


def prepare(owners=False):
    import hashlib
    import subprocess
    sys.path.insert(0, str(HERE))
    import neko_apps as apps

    installed = subprocess.check_output(['/usr/bin/pacman', '-Q'], text=True)
    packages = dict(row.split(' ', 1) for row in installed.splitlines())
    native = apps.overview(apps.local_catalog())['results']
    require([row['id'] for row in native] == sorted(set(SEQUENCE.values())), 'Wrong base catalog')
    catalog, mapping = expand(apps, packages)
    apps.LAUNCHERS.update(mapping)
    larger = apps.overview(catalog)['results']
    require(len(larger) == len(native) + ROWS, 'Fixture rows were not visible')
    path = Path('expanded.json')
    path.write_text(json.dumps(catalog, ensure_ascii=False, sort_keys=True))
    Path('launchers.json').write_text(json.dumps(mapping, sort_keys=True))
    versions = {}
    for identity in sorted(set(SEQUENCE.values())):
        raw = subprocess.check_output(['/usr/local/bin/neko-apps', 'plan', '--json', identity, '--desktop'])
        choice = json.loads(raw)['selected']
        require(choice['provider'] == 'arch', 'Unexpected CLI provider')
        versions[identity] = choice['package_version']
    Path('expected.json').write_text(json.dumps(versions))
    metadata = {'native_rows': len(native), 'expanded_rows': len(larger), 'versions': versions,
                'fixture_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    if owners:
        metadata['owners'] = check_owners(apps, packages)
    print('NEKO_CATALOG_FIXTURE', json.dumps(metadata), flush=True)


def processes(calls):
    counts = {name: sum(row[name] for row in calls) for name in ('pacman', 'vercmp', 'other')}
    counts['client'] = len(calls)
    counts['children'] = sum(counts.values())
    return counts


def parse(text, calls, expected):
    results = {}
    stages = []
    for line in text.splitlines():
        if not line.startswith('NEKO_CATALOG_PAINT '):
            continue
        _, stage, identity, version, first, final, queries = line.split()
        index = int(stage)
        require(SEQUENCE.get(index) == identity and version == expected[identity], 'CLI and frame disagree')
        require(int(first) >= int(final) >= 0 and int(queries) >= 0, 'Invalid frame or count')
        results[stage] = dict(id=identity, version=version, from_first_us=int(first),
                              from_last_us=int(final), requests=int(queries))
        stages.append(index)
    require(stages == list(SEQUENCE) and results['8']['requests'] == 0, 'Unexpected frame sequence')
    require(sum(row['requests'] for row in results.values()) == len(calls)
            and sum(row['operation'] == 'overview' for row in calls) == 1, 'Missing child events')
    by_step = {str(n): processes([call for call in calls if call['stage'] == n]) for n in (0, 1, 2, 3, 5, 6, 7)}
    for stage in ('0', '1', '2', '3', '5', '7'):
        late = by_step['6']['client'] if stage == '7' else 0
        require(by_step[stage]['client'] + late == results[stage]['requests'], 'Incomplete per-stage counts')
    require(by_step['6']['client'] == by_step['7']['client'] == 1, 'Expected one delayed response')
    return dict(paints=results, processes=processes(calls), by_step=by_step)


def run(tag, binary, experiment):
    import resource
    import subprocess

    require(tag in {'native', 'expanded'} and binary in {'baseline', 'trial'}, 'Unexpected workload')
    membership, = Path('/proc/self/cgroup').read_text().splitlines()
    require(membership.startswith('0::/') and membership.endswith('.scope'), 'Expected an isolated user scope')
    cgroup = Path('/sys/fs/cgroup') / membership[4:]
    require(cgroup.name.startswith('run-'), 'Unexpected scope')
    expected = json.loads(Path('expected.json').read_text())
    log = Path('calls.ndjson')
    log.write_text('')
    require(experiment in ('owners', 'selection'), 'Unknown experiment')
    # Use the exact same optimized GTK binary for both owner implementations.
    command = ['./catalog-trial' if experiment == 'owners' else './catalog-' + binary]
    choice = 'single' if experiment == 'owners' and binary == 'trial' else 'stock'
    env = dict(os.environ, QA_CATALOG=tag, QA_OWNER=choice)
    child = subprocess.run(command, env=env, stdout=subprocess.PIPE, text=True, timeout=160)
    print(child.stdout, end='', flush=True)
    child.check_returncode()
    peak = int((cgroup / 'memory.peak').read_text())
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    counts = dict(row.split() for row in (cgroup / 'cpu.stat').read_text().splitlines())
    record = parse(child.stdout, [json.loads(line) for line in log.read_text().splitlines()], expected)
    stale, = [int(line.split()[1]) for line in child.stdout.splitlines()
              if line.startswith('NEKO_CATALOG_STALE_FRAMES ')]
    require(stale == 0 or (experiment == 'selection' and binary == 'baseline'),
            'Old actions still visible while the query changed')
    record['stale_frames'] = stale
    record.update(workload=tag, variant=binary, scope_peak_bytes=peak,
                  scope_cpu_us=int(counts['usage_usec']), maxrss_kib=usage.ru_maxrss)
    print('NEKO_CATALOG_RESULT', json.dumps(record, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    require(os.getuid() == 1000 and Path.cwd().parent == Path.home() and
            Path.cwd().name.startswith('qa-catalog-'), 'Only inside an isolated QA user directory')
    if sys.argv[1:] in (['prepare', 'selection'], ['prepare', 'owners']):
        prepare(sys.argv[2] == 'owners')
    elif sys.argv[1] == 'cli':
        sys.exit(query(int(sys.argv[2]), sys.argv[3:]))
    elif sys.argv[1] == 'run' and len(sys.argv) == 5:
        run(*sys.argv[2:])
    else:
        sys.exit('Unknown catalog probe')
