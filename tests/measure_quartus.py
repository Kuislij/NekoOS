"""#56. Collect a Windows reference for a synthetic FPGA design, with no board or programming step.

The raw Quartus logs stay in a new private test folder. Only the small derived
report is suitable for sharing. Verification on other hosts never invokes Quartus.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'compat/windows/quartus'
DESIGN = 'neko_counter'
FILES = tuple(DESIGN + ext for ext in ('.v', '.qpf', '.qsf', '.sdc'))
TOOLS = ('quartus', 'quartus_sh', 'quartus_map', 'quartus_fit', 'quartus_asm', 'quartus_sta')
STAGES = ('Analysis & Synthesis', 'Fitter', 'Assembler', 'Timing Analyzer')
TRIALS = [('first', 'counter', 25000), ('edit', 'counter', 12500),
          ('spaces', 'Counter Project', 25000), ('unicode', 'Проект счётчика', 25000)]
CHECKS = ('Setup', 'Hold', 'Minimum Pulse Width')
MODELS = ('Slow 1200mV 85C', 'Slow 1200mV 0C', 'Fast 1200mV 0C')
CONSTRAINTS = ('Illegal Clocks', 'Unconstrained Clocks', 'Unconstrained Input Ports',
               'Unconstrained Input Port Paths', 'Unconstrained Output Ports', 'Unconstrained Output Port Paths')
VERSION = r'(?:24\.1std\.0 Build 1077|25\.1std\.0 Build 1129) \d\d/\d\d/\d{4} SC Lite Edition'
DEVICE = 'EP4CE6E22C8'


def require(value, message):
    if not value:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def valid(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value)


def design(half):
    files = {path: (SOURCE / path).read_bytes() for path in FILES}
    key = b'localparam integer HALF_CYCLES = 25000;'
    name = DESIGN + '.v'
    require(half in (25000, 12500) and files[name].count(key) == 1, 'Unexpected divider source')
    files[name] = files[name].replace(key, key.replace(b'25000', str(half).encode()))
    return files


def by_name(data):
    return {key: sha(content) for key, content in data.items()}


def refusal(label, status, raw):
    """Only recognize this observed native project-name error, never a crash."""
    require(label in ('spaces', 'unicode') and status == 3 and b"ERROR: Can't create project:" in raw
            and b'Specify a legal project name.' in raw and b'Error (23031):' in raw
            and b'Full Compilation was successful' not in raw, 'Unexpected compiler failure')
    return 'project-name-23031'


def timing(summary, analysis):
    """Require all three corners, the constrained reference and every TNS field."""
    clocks = re.findall(r'(?m)^;\s*ref50\s*;\s*Base\s*;\s*([\d.]+)\s*;\s*([\d.]+) MHz\s*;.*$', analysis)
    require(len(clocks) == 1 and tuple(map(float, clocks[0])) == (20.0, 50.0), 'Missing 50 MHz clock')
    for field in CONSTRAINTS:
        values = re.findall(r'(?m)^;\s*' + re.escape(field) + r'\s*;\s*(\d+)\s*;\s*(\d+)\s*;\s*$', analysis)
        require(values == [('0', '0')], 'Unconstrained paths or missing row: ' + field)
    rows = re.findall(r"Type\s*:\s*([^\r\n]+?) Model (Setup|Hold|Minimum Pulse Width) 'ref50'\s*"
                      r"Slack\s*:\s*(-?\d+\.\d{3})\s*TNS\s*:\s*(-?\d+\.\d{3})", summary)
    require(len(rows) == len(MODELS) * len(CHECKS) and summary.count('Type ') == len(rows),
            'Incomplete timing summary')
    slack = {}
    for model, kind, value, tns in rows:
        require(model in MODELS and kind not in slack.setdefault(model, {}), 'Duplicate or unknown timing corner')
        require(float(tns) == 0 and float(value) >= 0, 'Timing violation')
        slack[model][kind] = round(float(value) * 1000)
    return slack


def compile_metrics(directory, log, version):
    output = directory / 'output_files'

    def read(suffix):
        path = output / (DESIGN + suffix)
        require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= 16 * 1024**2,
                'Missing Quartus output ' + suffix)
        return path.read_bytes()

    flow = read('.flow.rpt').decode('ascii', errors='replace')
    fields = {k.strip(): v.strip() for k, v in re.findall(r'(?m)^;([^;\r\n]+);([^;\r\n]+);\s*$', flow)}
    require(fields.get('Flow Status', '').startswith('Successful -') and fields.get('Device') == DEVICE
            and fields.get('Family') == 'Cyclone IV E' and fields.get('Revision Name') == DESIGN
            and fields.get('Quartus Prime Version') == version, 'Unexpected project, device or toolchain')
    result = re.findall(r'Quartus Prime Full Compilation was successful\. 0 errors, (\d+) warnings?', log)
    warnings = re.findall(r'(?m)^Warning \((\d+)\):', log)
    require(len(result) == 1 and int(result[0]) == len(warnings) and 'Critical Warning' not in log,
            'Unverified flow, critical warning or unexpected warning count')
    memory = {}
    for stage in STAGES:
        peaks = re.findall(r'(?m)^;\s*' + re.escape(stage) + r'\s*;\s*\d+:\d+:\d+\s*;[^;]+;\s*(\d+) MB\s*;', flow)
        require(len(peaks) == 1, 'Missing memory data for ' + stage)
        memory[stage] = int(peaks[0])
    fit = read('.fit.summary').decode('ascii', errors='replace')
    used = re.findall(r'Total logic elements\s*:\s*([\d,]+) /', fit)
    require(len(used) == 1, 'Missing logic utilization')
    slack = timing(read('.sta.summary').decode('ascii'), read('.sta.rpt').decode('ascii', errors='replace'))
    image = read('.sof')
    return dict(device=DEVICE, clock_period_ps=20000, unconstrained=0, slack_ps=slack, tns_ps=0,
                logic_elements=int(used[0].replace(',', '')), peak_virtual_mb=memory, warnings=warnings,
                sof_bytes=len(image), sof_sha256=sha(image))


def signed_tools(folder):
    files = {name: folder / (name + '.exe') for name in TOOLS}
    signatures = r'''
$ErrorActionPreference='Stop'
$env:PSModulePath="$PSHOME\Modules"
Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1"
foreach($file in ($env:NEKO_REFERENCE_TOOLS -split ';')){
    $check=Get-AuthenticodeSignature -LiteralPath $file
    if($check.Status -ne 'Valid'){throw 'Invalid tool signature'}
    $signer=$check.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false)
    if($signer -notin @('Intel Corporation','Altera Corporation')){throw 'Wrong publisher'}
    $signer
}
'''
    data = {}
    for name, path in files.items():
        require(path.is_file() and not path.is_symlink() and ';' not in str(path), 'Missing original ' + name)
        raw = path.read_bytes()
        offset = struct.unpack_from('<I', raw, 60)[0]
        require(raw[:2] == b'MZ' and raw[offset:offset+6] == b'PE\0\0\x64\x86', 'Expected x64 executable')
        data[name] = dict(machine='x64', sha256=sha(raw))
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    output = subprocess.check_output([shell, '-NoProfile', '-NonInteractive', '-Command', signatures],
                                     env=dict(os.environ, NEKO_REFERENCE_TOOLS=';'.join(map(str, files.values()))),
                                     creationflags=subprocess.CREATE_NO_WINDOW, timeout=120, text=True)
    for name, signer in zip(TOOLS, output.splitlines(), strict=True):
        data[name]['signer'] = signer
    return data


def verify(data):
    require(data['suite'] == 'quartus-windows-reference-1' and data['host'] == 'Windows'
            and type(data['build']) is int and data['build'] > 0 and re.fullmatch(VERSION, data['version'])
            and data['launch'] == ['quartus_sh.exe', '--flow', 'compile', DESIGN]
            and data['gui'] == data['installer'] == data['hardware'] == 'untested', 'Wrong reference scope')
    require(set(data) == {'suite', 'host', 'build', 'version', 'launch', 'gui', 'installer',
                          'hardware', 'tools', 'cases'}, 'Unexpected host data')
    tools = data['tools']
    require(set(tools) == set(TOOLS) and len({v['sha256'] for v in tools.values()}) == len(TOOLS)
            and all(set(row) == {'machine', 'sha256', 'signer'} and row['machine'] == 'x64' and valid(row['sha256'])
                    and row['signer'] in ('Intel Corporation', 'Altera Corporation') for row in tools.values()),
            'Missing Windows executable identity')
    require(len(data['cases']) == len(TRIALS), 'Incomplete build series')
    successes = {}
    for trial, (label, _, half) in zip(data['cases'], TRIALS, strict=True):
        require(set(trial) == {'case', 'elapsed_ms', 'exit_code', 'inputs', 'status', 'log_sha256',
                               'diagnostic' if trial['exit_code'] else 'metrics'}, 'Unexpected trial data')
        require(trial['case'] == label and type(trial['elapsed_ms']) is int and trial['elapsed_ms'] > 0
                and type(trial['exit_code']) is int and trial['inputs'] == by_name(design(half))
                and valid(trial['log_sha256']), 'Unexpected trial or source change')
        if trial['exit_code'] != 0:
            require(label in ('spaces', 'unicode') and trial['status'] == 'refused'
                    and trial['exit_code'] == 3 and trial['diagnostic'] == 'project-name-23031',
                    'Unsupported or unrecorded refusal')
            continue
        row = trial['metrics']
        require(set(row) == {'device', 'clock_period_ps', 'unconstrained', 'slack_ps', 'tns_ps', 'logic_elements',
                             'peak_virtual_mb', 'warnings', 'sof_bytes', 'sof_sha256'}, 'Unexpected compilation data')
        require(trial['status'] == 'compiled' and row['device'] == DEVICE and row['clock_period_ps'] == 20000
                and all(type(row[k]) is int and row[k] == 0 for k in ('unconstrained', 'tns_ps'))
                and type(row['logic_elements']) is int
                and 0 < row['logic_elements'] <= 6272 and valid(row['sof_sha256'])
                and type(row['sof_bytes']) is int and row['sof_bytes'] > 0, 'Invalid FPGA or output file')
        require(set(row['slack_ps']) == set(MODELS)
                and all(set(values) == set(CHECKS) and all(type(n) is int and n >= 0 for n in values.values())
                        for values in row['slack_ps'].values()), 'Invalid timing margin')
        require(set(row['peak_virtual_mb']) == set(STAGES)
                and all(type(n) is int and n > 0 for n in row['peak_virtual_mb'].values())
                and isinstance(row['warnings'], list) and all(re.fullmatch('[0-9]+', n) for n in row['warnings']),
                'Missing resource use or diagnostics')
        successes[label] = row
    require(successes['first']['sof_sha256'] != successes['edit']['sof_sha256'], 'Repeated programming file')
    return dict(compiled=list(successes), refused=[k for k, _, _ in TRIALS if k not in successes])


def run(root, shell):
    require(sys.platform == 'win32' and shell.is_absolute() and shell.name.lower() == 'quartus_sh.exe',
            'Run the reference on Windows with the absolute path to the installed quartus_sh.exe')
    require(root.is_absolute() and root.resolve() == root and not root.exists(), 'Choose a new local directory')
    tools = signed_tools(shell.parent)
    root.mkdir(mode=0o700)
    profile, temp = root / 'profile', root / 'temp'
    env = dict(os.environ, HOME=str(profile), USERPROFILE=str(profile), TEMP=str(temp), TMP=str(temp),
               APPDATA=str(profile / 'AppData/Roaming'), LOCALAPPDATA=str(profile / 'AppData/Local'))
    for key in ('APPDATA', 'LOCALAPPDATA', 'TEMP'):
        Path(env[key]).mkdir(parents=True)
    env['QUARTUS_ROOTDIR'] = str(shell.parent.parent)
    version = subprocess.check_output([shell, '--version'], env=env, cwd=root, stderr=subprocess.STDOUT,
                                      creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
    versions = re.findall(r'(?m)^Version (' + VERSION + r')\s*$', version.decode('ascii', errors='replace'))
    require(len(versions) == 1, 'Expected one known Quartus Prime Lite build')
    data = dict(suite='quartus-windows-reference-1', host='Windows', build=sys.getwindowsversion().build,
                launch=['quartus_sh.exe', '--flow', 'compile', DESIGN], version=versions[0], tools=tools, cases=[],
                gui='untested', hardware='untested', installer='untested')
    for label, name, half in TRIALS:
        directory = root / name
        inputs = design(half)
        if label == 'edit':
            # Reuse the compiled project. An old bitstream must never satisfy the next build.
            image = directory / 'output_files' / (DESIGN + '.sof')
            require(image.is_file() and sha(image.read_bytes()) == data['cases'][0]['metrics']['sof_sha256'],
                    'Unexpected output before edit')
            image.rename(root / 'first.sof')
            source = directory / (DESIGN + '.v')
            require(not source.is_symlink() and source.read_bytes() == design(25000)[source.name],
                    'Project changed before edit')
            source.write_bytes(inputs[source.name])
        else:
            directory.mkdir()
            for filename, payload in inputs.items():
                with (directory / filename).open('xb') as stream:
                    stream.write(payload)
        # Quartus may append LAST_QUARTUS_VERSION to the QSF on first use.
        for filename, payload in inputs.items():
            current = (directory / filename).read_bytes().replace(b'\r\n', b'\n')
            if label == 'edit' and filename.endswith('.qsf'):
                current = re.sub(rb'\n+set_global_assignment -name LAST_QUARTUS_VERSION "[.0-9a-zA-Z ]+"\s*$',
                                 b'\n', current)
            require(current.rstrip() == payload.rstrip(), 'Unexpected edited input: ' + filename)
        print('NEKO_QUARTUS_START', label, flush=True)
        log = root / (label + '.log')
        with log.open('xb') as stream:
            start = time.monotonic_ns()
            p = subprocess.run([shell, *data['launch'][1:]], cwd=directory, env=env, timeout=1200,
                               creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                               stdout=stream, stderr=subprocess.STDOUT)
            elapsed = (time.monotonic_ns() - start) // 1_000_000
        raw = log.read_bytes()
        record = dict(case=label, inputs=by_name(inputs), elapsed_ms=elapsed, exit_code=p.returncode,
                      status='compiled' if not p.returncode else 'refused', log_sha256=sha(raw))
        if not p.returncode:
            record['metrics'] = compile_metrics(directory, raw.decode('ascii', errors='replace'), versions[0])
        else:
            record['diagnostic'] = refusal(label, p.returncode, raw)
            require(not (directory / 'output_files' / (DESIGN + '.sof')).exists(), 'Unexpected bitstream on failure')
        data['cases'].append(record)
        print('NEKO_QUARTUS_RESULT', label, p.returncode, elapsed, flush=True)
    require(signed_tools(shell.parent) == tools, 'Windows tools changed during the reference')
    result = verify(data)
    with (root / 'summary.json').open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write('\n')
    return result


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument('--run', type=Path, help='new scratch directory for the four Windows compiles')
    action.add_argument('--verify', type=Path, help='recheck the small recorded summary only')
    cli.add_argument('--shell', type=Path, help='full path to the installed quartus_sh.exe')
    args = cli.parse_args()
    if bool(args.shell) != bool(args.run):
        cli.error('--run requires --shell and --verify must not launch software')
    try:
        if args.run:
            outcome = run(args.run, args.shell)
        else:
            require(args.verify.is_file() and not args.verify.is_symlink()
                    and args.verify.stat().st_size <= 256 * 1024, 'Invalid summary')
            outcome = verify(json.loads(args.verify.read_bytes()))
        print(json.dumps(outcome))
    except (OSError, KeyError, TypeError, IndexError, ValueError, AttributeError, struct.error,
            subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_QUARTUS_FAILED: {error}')
