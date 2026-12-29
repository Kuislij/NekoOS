"""Check the read-only CLI with real PE files, without running any installer."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
import check_windows_components as audit
from arch_windows_kit import require

RUNTIMES = audit.SRC / 'runtime-sources.json'
CLIENTS = ('x86/Shared.exe', 'x64/Shared.exe', 'x86/v1/NoteMath.dll', 'x64/v2/NoteMath.dll',
           'managed/Classic.exe', 'managed/Classic.exe.config', 'managed/Modern.dll',
           'managed/Modern.runtimeconfig.json')
CONTROLS = ['wrong-size', 'wrong-digest', 'symbolic-link', 'hard-link', 'unknown-id', 'url', 'qa-disabled']
WINE = ['ntsync-autoload', 'wine']
MONO = WINE + ['wine-mono']


def catalog(root):
    data = json.loads((root / RUNTIMES).read_bytes())
    require(data['origins']['arch']['sha256'] == kit.EXTRA, 'Runtime snapshot differs')
    for entry, (filename, size, digest) in (kit.PACKAGES | kit.MONO_PACKAGES).items():
        package, version, release = entry.rsplit('-', 2)
        p = data['packages'][package]
        require(p['origin'] == 'arch' and p['algorithm'] == 'sha256' and p['digest'] == digest
                and p['bytes'] == size and p['version'] == version + '-' + release
                and p['url'] == f'{kit.MIRRORS[0]}/repos/{kit.SNAPSHOT}/extra/os/x86_64/{filename}',
                'Runtime payload not in the signed QA package set')
    return data


def invoke(tool, *args, refusal=None, text=False):
    p = subprocess.run([tool, *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    if refusal is not None:
        require(p.returncode == 2 and not p.stdout and p.stderr.startswith(b'neko-component-plan:')
                and refusal in p.stderr.decode('utf-8'),
                'Unexpected acceptance of a negative control')
        return
    require(p.returncode == 0 and not p.stderr, 'Runtime planner refused a sample ' + repr(p.stderr[:160]))
    return p.stdout.decode('utf-8') if text else json.loads(p.stdout)


def size(data, names):
    return sum(data['packages'][n]['bytes'] for n in names)


def cases():
    for cpu in ('x86', 'x64'):
        yield cpu, 'Shared.exe', cpu, {'vc14': ['wine', 'vc14-' + cpu]}, 'minimum-vc-runtime-version'
    yield 'framework', 'Classic.exe', 'anycpu', {'framework': ['wine-mono']}, 'confirm-mono-behaviour'
    yield 'unsupported', 'Modern.dll', 'x64', {}, 'dotnet-line-out-of-support'
    yield 'clr-only', 'Classic.exe', 'anycpu', {}, 'need-runtime-declaration'
    yield 'mismatch', 'Shared.exe', 'x64', {}, 'incompatible-local-dll'
    yield 'desktop', 'Modern.dll', 'x64', {'dotnet': ['net10-desktop-x64']}, 'confirm-dotnet-host-resolution'
    yield 'explicit', 'Modern.dll', 'x64', {}, 'explicit-runtime-policy'


def expected(data):
    result = []
    for case, name, arch, options, condition in cases():
        totals = {}
        for candidate in (n for group in options.values() for n in group):
            files = {'wine': WINE, 'wine-mono': MONO}.get(candidate, [candidate])
            totals[candidate] = dict(files=files, bytes=size(data, files))
        result.append(dict(case=case, file=name, process=arch, alternatives=options, review=condition, costs=totals))
    return result


def preview(tool, base, work, root=vm.ROOT):
    data = catalog(root)
    stamp = vm.sha256_file(root / RUNTIMES)
    paths = {cpu: [base / cpu / 'Shared.exe'] for cpu in ('x86', 'x64')}
    managed = base / 'managed'
    paths['framework'] = [managed / 'Classic.exe', managed / 'Classic.exe.config']
    paths['unsupported'] = [managed / 'Modern.dll', managed / 'Modern.runtimeconfig.json']
    paths['clr-only'] = paths['framework'][:1]
    with tempfile.TemporaryDirectory(dir=work) as folder:
        folder = Path(folder)
        for src in (paths['x64'][0], base / 'x86/v1/NoteMath.dll', paths['unsupported'][0]):
            shutil.copyfile(src, folder / src.name)
        paths['mismatch'] = [folder / 'Shared.exe', folder / 'NoteMath.dll']
        runtime = folder / 'Modern.runtimeconfig.json'
        paths['desktop'] = paths['explicit'] = [folder / 'Modern.dll', runtime]
        reviews = []
        for wanted in expected(data):
            case = wanted['case']
            if case in ('desktop', 'explicit'):
                # Only change the declaration in a private copy. The assembly
                # is never advertised as a .NET 10 program or executed here.
                config = dict(frameworks=[dict(name=n, version='10.0.0')
                                          for n in ('Microsoft.WindowsDesktop.App', 'Microsoft.NETCore.App')])
                if case == 'explicit':
                    config['rollForward'] = 'Disable'
                runtime.write_text(json.dumps(dict(runtimeOptions=config)))
            args = ['--', *paths[case]]
            plan = invoke(tool, 'plan', *args)
            readable = invoke(tool, 'explain', *args, text=True)
            row, = [v for v in plan['plans'] if v['file'] == wanted['file']]
            names = {n for c in wanted['costs'].values() for n in c['files']}
            packages = {n: data['packages'][n] for n in names}
            origins = {p['origin']: data['origins'][p['origin']] for p in packages.values()}
            require(plan['operation'] == 'review-only' and plan['catalog_sha256'] == stamp
                    and plan['reviewed'] == data['reviewed']
                    and all(plan[k] is False for k in ('network', 'executed', 'download_allowed', 'install_allowed'))
                    and plan['selected'] is None and plan['download_bytes'] is None
                    and len(plan['consent']) == 3 and row['process'] == wanted['process']
                    and row['alternatives'] == wanted['alternatives'] and wanted['review'] in row['review']
                    and plan['alternatives_on_qa_base'] == wanted['costs'] and plan['packages'] == packages
                    and plan['origins'] == origins and wanted['file'] in readable
                    and all(f"{c['bytes']} байт" in readable for c in wanted['costs'].values())
                    and all(p['terms'] in readable and p['url'] in readable for p in packages.values())
                    and all(o['approval'] in readable for o in origins.values())
                    and (not names or all(line in readable for line in plan['consent'])),
                    'Unexpected runtime choices or consent in ' + case)
            reviews.append(dict(case=case, file=row['file'], process=row['process'], alternatives=row['alternatives'],
                                review=wanted['review'], costs=plan['alternatives_on_qa_base']))
        # Sparse file. No copy of a Microsoft payload is needed to test rejection.
        file = folder / 'test.bin'
        file.write_bytes(b'wrong')
        regular = 'обычный файл указанного размера без ссылок'
        invoke(tool, 'verify', 'wine-mono', file, refusal=regular)
        with file.open('wb') as out:
            out.truncate(data['packages']['wine-mono']['bytes'])
        invoke(tool, 'verify', 'wine-mono', file, refusal='не совпадает с записью доверенного каталога')
        link = folder / 'link'
        link.symlink_to(file)
        invoke(tool, 'verify', 'wine-mono', link, refusal=regular)
        alias = folder / 'alias'
        alias.hardlink_to(file)
        invoke(tool, 'verify', 'wine-mono', file, refusal=regular)
        invoke(tool, 'verify', 'vcruntime140.dll', file, refusal='Нет такого пакета в каталоге')
        invoke(tool, 'verify', 'https://example.invalid/runtime', file, refusal='Нет такого пакета в каталоге')
        invoke(tool, 'qa', '--help', refusal='neko-component-plan [explain|plan]')
        return dict(cases=reviews, controls=CONTROLS)


def verify_payload(tool, package, path, root=vm.ROOT):
    data = catalog(root)
    info = invoke(tool, 'verify', package, path)
    require(info['operation'] == 'verify-only' and info['id'] == package
            and info['matches_catalog'] is True and info['catalog_sha256'] == vm.sha256_file(root / RUNTIMES)
            and info['package'] == data['packages'][package] and info['origin'] == data['origins']['arch']
            and all(info[k] is False for k in ('network', 'executed', 'checked_installer_signature', 'install_allowed')),
            'Unreviewed local runtime or overclaimed signature')
    return info['package']['digest']
