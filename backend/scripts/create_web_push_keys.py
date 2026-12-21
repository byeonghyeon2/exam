"""Create a new VAPID identity using py-vapid; never print the private key."""
import argparse
import base64
import json
import os
from pathlib import Path


def create_keys(path: Path) -> dict[str, str]:
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid02

    if path.is_symlink() or path.exists():
        raise FileExistsError('Existing push identity is never overwritten')
    vapid = Vapid02()
    vapid.generate_keys()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(vapid.private_pem())
    raw = vapid.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {'private_key_file': str(path.resolve()), 'public_key': base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-key-file', required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(create_keys(args.private_key_file)))


if __name__ == '__main__':
    main()
