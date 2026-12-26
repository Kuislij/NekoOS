#!/usr/bin/env python3
"""Verify the local testing catalog against the separately installed trust policy."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import arch_vm as vm

ROOT = Path(__file__).resolve().parents[1]
CATALOG = 'arch/releases/testing.json'
APPROVAL = 'arch/releases/testing.approval.json'
POLICY = 'arch/trust/testing.json'
INPUTS = (CATALOG, APPROVAL, POLICY, 'tools/arch_release.py')
CHANNEL = 'testing'
ARCHITECTURE = 'x86_64'
NAMESPACE = 'nekoos.release.v1'
PRINCIPAL = 'nekoos-testing'
CHECKPOINT = f'accepted-{CHANNEL}-{ARCHITECTURE}.json'
SHA = re.compile('[0-9a-f]{64}')
STAMP = '%Y-%m-%dT%H:%M:%SZ'
UTC = datetime.timezone.utc


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def read(path):
    require(vm.safe_regular(path).st_size <= 32768, f'Oversized release metadata: {path.name}')
    return vm.read_json(path)


def envelope(value, fields, name):
    require(isinstance(value, dict) and set(value) == {'format', *fields}
            and type(value['format']) is int and value['format'] == 1, f'Invalid {name} format')


def target(value):
    require(value['channel'] == CHANNEL and value['architecture'] == ARCHITECTURE,
            'Unexpected release channel or architecture')


def serial(value):
    require(type(value) is int and 1 <= value < 2**63, 'Invalid release sequence')


def key_id(value):
    require(isinstance(value, str) and re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', value),
            'Invalid release key identifier')


def release_record(value):
    envelope(value, ('channel', 'architecture', 'snapshot', 'databases'), 'testing release')
    target(value)
    require(isinstance(value['snapshot'], str) and re.fullmatch('[0-9]{4}/[0-9]{2}/[0-9]{2}', value['snapshot'])
            and isinstance(value['databases'], dict) and set(value['databases']) == {'core', 'extra'}
            and all(isinstance(item, str) and SHA.fullmatch(item) for item in value['databases'].values()),
            'Invalid pinned testing release')
    datetime.datetime.strptime(value['snapshot'], '%Y/%m/%d')
    return value


def expiry(value):
    require(isinstance(value, str) and re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', value),
            'Invalid release expiry')
    return datetime.datetime.strptime(value, STAMP).replace(tzinfo=UTC)


def payload(release, metadata):
    """Canonical JSON bytes, without a trailing newline. All fields are strictly typed."""
    envelope(metadata, ('sequence', 'expires_utc', 'key_id'), 'release approval')
    serial(metadata['sequence'])
    expiry(metadata['expires_utc'])
    key_id(metadata['key_id'])
    record = {'approval': metadata, 'release': release_record(release)}
    return json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def trusted_key(policy, metadata):
    envelope(policy, ('channel', 'architecture', 'min_sequence', 'keys'), 'trust policy')
    target(policy)
    serial(policy['min_sequence'])
    require(metadata['sequence'] >= policy['min_sequence'], 'Release is below the trusted sequence floor')
    keys = policy['keys']
    require(isinstance(keys, dict) and keys, 'Empty testing trust policy')
    seen = set()
    for name, entry in keys.items():
        key_id(name)
        require(isinstance(entry, dict) and set(entry) == {'state', 'public_key'}
                and entry['state'] in ('active', 'revoked')
                and isinstance(entry['public_key'], str)
                and re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/]{68}', entry['public_key']),
                'Invalid Ed25519 public key or status in trust policy')
        require(entry['public_key'] not in seen, 'Duplicate key in trust policy')
        seen.add(entry['public_key'])
    selected = keys.get(metadata['key_id'])
    require(selected is not None, 'Unknown release key')
    require(selected['state'] == 'active', 'Revoked release key')
    return selected['public_key']


def verify_signature(public_key, message, signature):
    require(isinstance(signature, str) and re.fullmatch(
        r'-----BEGIN SSH SIGNATURE-----\n(?:[A-Za-z0-9+/=]{1,76}\n)+-----END SSH SIGNATURE-----\n',
        signature), 'Invalid release signature encoding')
    with tempfile.TemporaryDirectory(prefix='neko-verify-') as name:
        allowed = Path(name) / 'allowed_signers'
        signed = Path(name) / 'release.sig'
        allowed.write_text(f'{PRINCIPAL} {public_key}\n', encoding='ascii')
        signed.write_text(signature, encoding='ascii')
        result = subprocess.run(['ssh-keygen', '-Y', 'verify', '-I', PRINCIPAL, '-n', NAMESPACE,
                                 '-f', str(allowed), '-s', str(signed)],
                                input=message, capture_output=True, timeout=15)
    require(result.returncode == 0, 'Testing release signature verification failed')


def verify(root, now=None):
    release = read(root / CATALOG)
    approval = read(root / APPROVAL)
    envelope(approval, ('key_id', 'sequence', 'expires_utc', 'signature'), 'release approval')
    signature = approval.pop('signature')
    message = payload(release, approval)
    public_key = trusted_key(read(root / POLICY), approval)
    verify_signature(public_key, message, signature)
    require((now or datetime.datetime.now(UTC)) < expiry(approval['expires_utc']),
            f"Testing release expired at {approval['expires_utc']}")
    return release, {**approval, 'sha256': hashlib.sha256(message).hexdigest()}


def checkpoint(metadata):
    return {'format': 1, 'channel': CHANNEL, 'architecture': ARCHITECTURE,
            'sequence': metadata['sequence'], 'sha256': metadata['sha256']}


def check_history(directory, metadata):
    """Read only. The caller holds the managed lock through any later write."""
    path = directory / CHECKPOINT
    if not os.path.lexists(path):
        return False
    vm.safe_regular(path, writable=True)
    previous = read(path)
    envelope(previous, ('channel', 'architecture', 'sequence', 'sha256'), 'accepted release')
    target(previous)
    serial(previous['sequence'])
    require(isinstance(previous['sha256'], str) and SHA.fullmatch(previous['sha256']),
            'Invalid accepted release digest')
    require(previous['sequence'] <= metadata['sequence'], 'Refusing replay of an older testing catalog')
    if previous['sequence'] == metadata['sequence']:
        require(previous == checkpoint(metadata), 'Different catalog for an already accepted sequence')
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('verify', help='verify the source release without touching a VM or its history')
    signing = commands.add_parser('payload', help='write the exact bytes for an offline signer')
    signing.add_argument('--sequence', type=int, required=True)
    signing.add_argument('--expires-utc', required=True)
    signing.add_argument('--key-id', required=True)
    args = parser.parse_args()
    if args.command == 'verify':
        release, approval = verify(ROOT)
        print(json.dumps({'release': release, 'approval': approval}, indent=2))
    else:
        metadata = {'format': 1, 'sequence': args.sequence, 'expires_utc': args.expires_utc, 'key_id': args.key_id}
        sys.stdout.buffer.write(payload(read(ROOT / CATALOG), metadata))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_RELEASE_FAILED: {error}')
