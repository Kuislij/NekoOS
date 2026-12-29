#!/usr/bin/env python3
"""Measure catalog frames, query count and peak memory in a disposable, offline development VM."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import textwrap

import arch_apps_test as apps
import arch_benchmark as benchmark
import arch_catalog_guest as probe
import arch_measure as measure
import arch_vm as vm

ROOT = vm.ROOT
CATALOG = apps.APP_DIR / 'catalog.c'
BASE_COMMIT = '1b1e750d8e3123c2e61dada2845f7ed0d5c0e697'
BASE_SHA = 'bf8a65a536744412894e854197ca4555cb43e5f4b48ec18cb5e47cd305319989'
PROBE = Path('tools/arch_catalog_probe.c')
DRIVER = Path('tools/arch_catalog_guest.py')
INPUTS = [*apps.INPUTS, CATALOG, apps.APP_DIR / 'build.sh', PROBE, DRIVER,
          Path('tools/arch_catalog_speed.py'), Path('tools/arch_inventories.py'),
          Path('tools/arch_benchmark.py'), Path('tools/arch_measure.py'), Path('scripts/arch.sh'),
          Path('tools/arch_catalog_report.py'), Path('tools/arch_report.py')]


def baseline():
    if vm.sha256_file(ROOT / CATALOG) == BASE_SHA:
        return vm.read_regular(ROOT / CATALOG)
    try:
        raw = subprocess.check_output(['git', 'show', BASE_COMMIT + ':' + str(CATALOG)],
                                      cwd=ROOT, stderr=subprocess.DEVNULL, timeout=30)
    except subprocess.CalledProcessError:
        raise RuntimeError(f'The comparison requires local Git history including {BASE_COMMIT}') from None
    if hashlib.sha256(raw).hexdigest() != BASE_SHA:
        raise RuntimeError('Unexpected source for the reference catalog')
    return raw


def deliver(target, payload):
    data = '\n'.join(textwrap.wrap(base64.b64encode(payload).decode('ascii'), 768))
    digest = hashlib.sha256(payload).hexdigest()
    return f"""base64 -d > {target} <<'PAYLOAD'
{data}
PAYLOAD
echo '{digest}  {target}' | sha256sum -c -
"""


def workload(pairs, compare):
    for number in range(pairs):
        for size in (('native', 'expanded') if number % 2 == 0 else ('expanded', 'native')):
            variants = ('baseline', 'trial') if compare else ('trial',)
            for variant in (variants if number % 2 == 0 else variants[::-1]):
                yield number, size, variant


def prepare(inputs, compare, owners=False):
    checks = ''.join(f'echo "{inputs[str(p)]}  /{p.relative_to("arch/airootfs")}" | sha256sum -c -\n'
                     for p in INPUTS if p.parts[0] == 'arch')
    script = checks + r"""
desktop_environment
test "$(id -u)" = 1000
umask 077
cd "$(mktemp -d "$HOME/qa-catalog-XXXXXXXX")"
""" + deliver('catalog-qa.c', vm.read_regular(ROOT / PROBE)) + deliver(
        'catalog-qa.py', vm.read_regular(ROOT / DRIVER))
    script += r'''
build() {
    local variant="$1" code="$2"
    local start end
    read -r -a flags <<< "$(pkg-config --cflags --libs gtk+-3.0 jansson)"
    options=(-std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now
             -fstack-protector-strong -D_FORTIFY_SOURCE=3)
    start=$(date +%s%N)
    cc "${options[@]}" -o "$variant-plain" "$code/catalog.c" "${flags[@]}"
    end=$(date +%s%N)
    deps=$(LC_ALL=C readelf -d "$variant-plain" | awk '/NEEDED/ { print $NF }' | sort | paste -sd, -)
    echo "NEKO_CATALOG_COMPILE $variant $(( (end-start)/1000 )) $(stat -c '%s' "$variant-plain") $deps"
    cc "${options[@]}" -I"$code" -o "catalog-$variant" catalog-qa.c "${flags[@]}"
}
'''
    if compare and not owners:
        script += 'mkdir baseline\n' + deliver('baseline/catalog.c', baseline()) + 'build baseline baseline\n'
    experiment = 'owners' if owners else 'selection'
    return script + f'''
build trial /usr/local/lib/nekoos/apps
python3 -IB ./catalog-qa.py prepare {experiment}
sleep 6
'''


def records(guest, name):
    return [line[len(name) + 1:] for line in guest.content().splitlines() if line.startswith(name + ' ')]


def metrics(item):
    steps = item['paints']
    burst = item['by_step']['5']
    if set(steps) != {str(stage) for stage in probe.SEQUENCE}:
        raise ValueError('Missing workload steps')
    for step, expected in probe.SEQUENCE.items():
        frame = steps[str(step)]
        if frame['id'] != expected or not frame['version'] or frame['from_first_us'] < frame['from_last_us']:
            raise ValueError('Unexpected frame')
    if (steps['8']['requests'] != 0 or steps['7']['version'] != steps['8']['version']
            or burst['client'] != steps['5']['requests']):
        raise ValueError('Stale response or missing requests')
    values = dict(start_us=steps['0']['from_first_us'], ru_us=steps['1']['from_last_us'],
                  en_us=steps['2']['from_last_us'], typing_us=steps['3']['from_last_us'],
                  burst_us=steps['5']['from_last_us'], whole_burst_us=steps['5']['from_first_us'],
                  burst_plans=burst['client'], burst_pacman=burst['pacman'], burst_children=burst['children'],
                  stale_frames=item['stale_frames'], peak_bytes=item['scope_peak_bytes'],
                  cpu_us=item['scope_cpu_us'], **item['processes'])
    if any(type(n) is not int or n < 0 for n in values.values()) or not values['peak_bytes']:
        raise ValueError('Invalid workload counters')
    return values


def summarize(runs, pairs, compare):
    if [(item['pair'], item['workload'], item['variant']) for item in runs] != list(workload(pairs, compare)):
        raise ValueError('Incomplete workload or wrong pairing')
    result = {}
    for size in ('native', 'expanded'):
        values = {}
        for variant in (('baseline', 'trial') if compare else ('trial',)):
            rows = [metrics(item) for item in runs if item['workload'] == size and item['variant'] == variant]
            values[variant] = {key: [row[key] for row in rows] for key in rows[0]}
        entry = result[size] = {}
        for key, trial in values['trial'].items():
            summary = entry[key] = {}
            for name, group in values.items():
                summary[name] = dict(median=statistics.median(group[key]),
                                     p95=sorted(group[key])[math.ceil(.95 * pairs) - 1])
            if compare:
                saved = [before - after for before, after in zip(values['baseline'][key], trial)]
                summary.update(paired_saved_median=statistics.median(saved), wins=sum(v > 0 for v in saved))
    return result


def run(pairs, compare, timeout, template=ROOT, tag='pilot', owners=False):
    if not 1 <= pairs <= 30 or not 1 <= timeout <= 7200 or not re.fullmatch('[a-z0-9][a-z0-9-]{0,40}', tag):
        raise ValueError('Use a lowercase tag, 1 to 30 repetitions and a positive timeout up to 7200 seconds')
    if owners and not compare:
        raise ValueError('The owner prototype needs paired runs')
    experiment = 'owners' if owners else 'selection'
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    report = logs / f'arch-catalog-{tag}.json'
    if os.path.lexists(report):
        raise RuntimeError('Choose an unused report tag')
    verified = vm.verify_images(template)
    images, hashes, mode = verified
    apps.check_template(hashes['packages.lock'])
    if mode != 'grub':
        raise RuntimeError('Expected development disk with GRUB')
    inputs = {str(path): vm.sha256_file(ROOT / path) for path in INPUTS}
    machine = benchmark.machine(verified)
    machine.update(guest_cache='one offline guest, alternating order after CLI verification',
                   storage='qcow2 over verified raw', guest_idle_seconds=6)
    data = dict(format=1, scenario='catalog', result='running', pairs=pairs, compare=compare,
                inputs_sha256=inputs, runs=[], machine=machine, packages_sha256=hashes['packages.lock'],
                started_utc=measure.utc_now(), **measure.commit(ROOT),
                experiment=experiment, reference_sha256=BASE_SHA if compare and not owners else None,
                system_sha256=hashes['system-template.img'])

    def save():
        with vm.open_guarded_log(report) as output:
            output.write((json.dumps(data, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='cat-', dir=ROOT / 'build') as name:
        disk = Path(name) / 'disk.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        cmd = vm.qemu_command(disk, mode, headless=True, offline=True, no_reboot=True)
        with vm.Guest(cmd, logs / f'arch-catalog-{tag}.log', timeout=timeout) as guest:
            guest.wait_for_shell()
            guest.check(vm.DESKTOP_CHECK, 'NEKO_CATALOG_SHELL')
            guest.check(prepare(inputs, compare, owners), 'NEKO_CATALOG_PREPARED')
            fixture, = records(guest, 'NEKO_CATALOG_FIXTURE')
            data['fixture'] = json.loads(fixture)
            data['compiler'] = {}
            for entry in records(guest, 'NEKO_CATALOG_COMPILE'):
                build, duration, size, libs = entry.split()
                data['compiler'][build] = dict(time_us=int(duration), installed_bytes=int(size), needed=libs.split(','))
            if set(data['compiler']) != ({'baseline', 'trial'} if compare and not owners else {'trial'}):
                raise RuntimeError('Missing compilation data')
            save()
            for index, (pair, size, variant) in enumerate(workload(pairs, compare)):
                script = f'''desktop_environment
cd "$HOME"/qa-catalog-????????
systemd-run --user --scope --quiet --property=MemoryAccounting=yes python3 -IB ./catalog-qa.py run {size} {variant} {experiment}'''
                guest.check(script, f'NEKO_CATALOG_DONE_{index}')
                results = records(guest, 'NEKO_CATALOG_RESULT')
                if len(results) != index + 1:
                    raise RuntimeError('Missing or duplicated result')
                item = json.loads(results[-1])
                if item['workload'] != size or item['variant'] != variant:
                    raise RuntimeError('Wrong run order')
                if owners:
                    # Every valid Thunar and Mousepad lookup used the selected implementation.
                    expected = 1 if variant == 'trial' else 2
                    if any(item['by_step'][k]['pacman'] != expected for k in ('2', '3', '7')):
                        raise RuntimeError('Wrong ownership query count')
                data['runs'].append(dict(pair=pair, **item))
                save()
                last = item['paints']['5']
                print(f"NEKO_CATALOG_RUN {pair} {size} {variant} {last['requests']} {last['from_last_us']}", flush=True)
            guest.poweroff()
    if any(vm.sha256_file(ROOT / path) != inputs[str(path)] for path in INPUTS):
        raise RuntimeError('Benchmark inputs changed')
    if vm.sha256_file(images / 'system-template.img') != data['system_sha256']:
        raise RuntimeError('Base image changed')
    data.update(result='passed', summary=summarize(data['runs'], pairs, compare), finished_utc=measure.utc_now())
    save()
    print('NEKO_CATALOG_PASSED', report.name)


def main(args):
    with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
        run(args.pairs, args.compare or args.compare_owner, args.timeout,
            tag=args.tag, owners=args.compare_owner)
