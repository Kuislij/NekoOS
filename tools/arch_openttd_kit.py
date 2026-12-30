"""Pinned public OpenTTD inputs for a disposable offline Windows game test (#59)."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile

import arch_vm as vm
from arch_report import require

# These are test inputs, never a dispatch table. The user-facing program does
# not import this module. Retain the three digests from each publisher page.
ORIGIN = 'https://cdn.openttd.org/'
INPUTS = (
    ('openttd-releases/16.0/openttd-16.0-windows-win64.exe', 9306968,
     '0eedc0cc763c96b13ff10d0b9449a366098cf00d99d4976fec7e7b906a30eba7',
     'b387d6fb285ea6aa09c7af0487b8fa33', '846154f7d882e1ecc92281400bc20efaadca6a42'),
    ('openttd-releases/16.0/openttd-16.0-windows-win64.zip', 11807788,
     'db4a41bb5f5c4fa331a4fa0fd3a35222d3c61465351955c67001d701b435038a',
     '93633ce8d43506ceb1b17f003400c2af', 'd0f9f195a3609ccbf1d39db0cef40fc0f2d7c923'),
    ('opengfx-releases/8.0/opengfx-8.0-all.zip', 3583152,
     '43a0c1dabf39cb865394f3a6cc36d4da5c10ecfaaf55652043104806810903be',
     '8e4098870ba520f9f615a7b57208c922', '53d34a307b7888ffc413fafd689e06344b9e5089'),
    ('opensfx-releases/1.0.3/opensfx-1.0.3-all.zip', 11566000,
     'e0a218b7dd9438e701503b0f84c25a97c1c11b7c2f025323fb19d6db16ef3759',
     '4cd2a4f8b2e160f8754736beb4d31ccd', '46355a94b99cd046d974a5034bb27a85dcf6be93'),
)
MAIN = 'openttd-16.0-windows-win64'
EXE = '90c82ddd0136088cd705c95cbe3e249dd9455a5a2fc142693286e23b118e0af7'
BASESETS = {
    'opengfx-8.0.tar': (5396480, '9389bcb0807058c80bd95121e978f05d9ef86b4b1bc3ac2da8da8bb02456043c'),
    'opensfx-1.0.3.tar': (13291520, '531a243c5f0742e34d53704263302bbb847a3dc1e618831097ee940088b7b879'),
}


def verify(path, spec):
    _, length, digest, legacy_md5, legacy_sha1 = spec
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY), 'rb') as f:
        initial = os.fstat(f.fileno())
        require(stat.S_ISREG(initial.st_mode) and initial.st_nlink == 1 and initial.st_uid == os.getuid()
                and initial.st_size == length, 'Unexpected test input metadata')
        data = f.read(length + 1)
    require(len(data) == length and hashlib.sha256(data).hexdigest() == digest
            and hashlib.md5(data, usedforsecurity=False).hexdigest() == legacy_md5
            and hashlib.sha1(data, usedforsecurity=False).hexdigest() == legacy_sha1, 'Wrong upstream input')
    return data


def stage(cache, destination, *, download=False):
    """Keep the original archives and installer intact. Never run or unpack an EXE on the host."""
    require(os.geteuid() and all('..' not in p.parts and not str(p.absolute()).startswith('/mnt/')
                                for p in (cache, destination)), 'Use a fresh Linux staging area')
    cache = vm.safe_directory(cache.absolute(), create=True)
    destination = vm.safe_directory(destination.absolute())
    require(cache != destination and not any(destination.iterdir()), 'Use a fresh Linux staging area')
    files = {}
    with vm.file_lock(cache / '.openttd.lock'):
        for spec in INPUTS:
            relative, size, digest, _, _ = spec
            name = Path(relative).name
            stored = cache / name
            if not os.path.lexists(stored):
                require(download, 'Missing approved input in offline cache: ' + name)
                with tempfile.TemporaryDirectory(prefix='.download-', dir=cache) as tmp:
                    scratch = Path(tmp) / 'pending'
                    subprocess.run(['curl', '--disable', '--proto', '=https', '--proto-redir', '=https',
                                    '--fail', '--location', '--max-redirs', '4', '--max-filesize', str(size),
                                    '--connect-timeout', '15', '--max-time', '180', '--silent', '--show-error',
                                    '--output', scratch, ORIGIN + relative],
                                   stdin=subprocess.DEVNULL, check=True, timeout=195)
                    contents = verify(scratch, spec)
                    with stored.open('xb') as f:
                        os.fchmod(f.fileno(), 0o600)
                        f.write(contents)
            data = verify(stored, spec)
            with (destination / name).open('xb') as f:
                os.fchmod(f.fileno(), 0o644)
                f.write(data)
            require(vm.sha256_file(destination / name) == digest, 'Changed input during staging')
            files[name] = dict(bytes=size, sha256=digest, url=ORIGIN + relative)
    return files
