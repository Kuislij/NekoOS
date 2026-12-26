"""Short-lived signing fixtures for disposable testing checkouts."""
import datetime
from pathlib import Path
import subprocess
import tempfile

import arch_release as catalog


def signed_fixture(release, sequence, name='qa', *, expires=None, namespace=catalog.NAMESPACE):
    expires = expires or (datetime.datetime.now(catalog.UTC) + datetime.timedelta(days=1)).strftime(catalog.STAMP)
    metadata = {'format': 1, 'key_id': name, 'sequence': sequence, 'expires_utc': expires}
    message = catalog.payload(release, metadata)
    with tempfile.TemporaryDirectory(prefix='neko-test-key-') as tmp:
        key = Path(tmp) / 'signing'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'nekoos-testing', '-f', str(key)],
                       stdin=subprocess.DEVNULL, check=True, timeout=15)
        public = ' '.join(key.with_suffix('.pub').read_text(encoding='ascii').split()[:2])
        result = subprocess.run(['ssh-keygen', '-Y', 'sign', '-n', namespace, '-f', str(key)],
                                input=message, capture_output=True, check=True, timeout=15)
    policy = {'format': 1, 'channel': catalog.CHANNEL, 'architecture': catalog.ARCHITECTURE, 'min_sequence': 1,
              'keys': {name: {'state': 'active', 'public_key': public}}}
    return policy, {**metadata, 'signature': result.stdout.decode('ascii')}
