"""Create the release signing key, and sign provider updates with it. Publishes nothing.

  python sign_provider_release.py new-key --key D:\\keys\\computetorrent-release.pem
  python sign_provider_release.py sign --key D:\\keys\\computetorrent-release.pem \\
      --installer dist\\ComputeTorrent_Seeder.exe --version 2027.1.2-new1 --output dist\\signed-release.json

Keep the private key off the coordinator and out of this repository. Whoever has it can
run programs on every provider PC. Back it up: without it, installed apps cannot update.
"""
import argparse
import base64
import getpass
import json
from pathlib import Path
import re
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import provider_update
import release_key

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
VALID_DAYS = 90


def build_envelope(key: Ed25519PrivateKey, installer: Path, version: str, sequence: int, now: int | None = None) -> dict:
    """Describe one installer and sign the description."""
    issued = int(time.time()) if now is None else now
    release = {
        "schema": provider_update.RELEASE_SCHEMA,
        "platform": provider_update.RELEASE_PLATFORM,
        "filename": installer.name,
        "version": version,
        "sequence": sequence,
        "issued": issued,
        "expires": issued + VALID_DAYS * 86400,
        "size": installer.stat().st_size,
        "sha256": provider_update._file_sha256(installer),
    }
    return {"release": release, "signature": base64.b64encode(key.sign(provider_update.signed_bytes(release))).decode()}


def new_key(args, parser) -> None:
    if args.key.exists():
        parser.error(f"{args.key} already exists; a new key would lock out installed apps")
    if release_key.RELEASE_PUBLIC_KEY and not args.replace:
        parser.error("This checkout already has a release key. Installed apps trust only that one; use --replace to change it")
    password = getpass.getpass("New signing key password (at least 12 characters): ")
    if len(password) < 12:
        parser.error("The password must have at least 12 characters")
    if getpass.getpass("Repeat the password: ") != password:
        parser.error("The passwords differ")
    key = Ed25519PrivateKey.generate()
    args.key.parent.mkdir(parents=True, exist_ok=True)
    with args.key.open("xb") as output:
        output.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.BestAvailableEncryption(password.encode())))
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    target = HERE / "release_key.py"
    text = re.sub(r'RELEASE_PUBLIC_KEY = "[0-9a-f]*"', f'RELEASE_PUBLIC_KEY = "{public}"', target.read_text(encoding="utf-8"))
    target.write_text(text, encoding="utf-8")
    print(f"Private key: {args.key} (make a backup)")
    print(f"Public key:  {public} (saved in release_key.py; commit it and build the installer)")


def sign(args, parser) -> None:
    password = getpass.getpass("Signing key password: ").encode()
    key = serialization.load_pem_private_key(args.key.read_bytes(), password)
    if not isinstance(key, Ed25519PrivateKey):
        parser.error("An Ed25519 signing key is required")
    envelope = build_envelope(key, args.installer, args.version, args.sequence or int(time.time()))
    # Refuse to publish something that the installed apps would reject.
    provider_update.verify_release(envelope)
    args.output.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    print(f"Signed {args.version} (sequence {envelope['release']['sequence']}, valid for {VALID_DAYS} days): {args.output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("new-key", help="Create the signing key once")
    create.add_argument("--key", type=Path, required=True, help="Where to write the encrypted private key")
    create.add_argument("--replace", action="store_true", help="Replace the key that this checkout trusts")
    release = commands.add_parser("sign", help="Sign one built installer")
    release.add_argument("--key", type=Path, required=True)
    release.add_argument("--installer", type=Path, required=True)
    release.add_argument("--version", required=True)
    release.add_argument("--sequence", type=int, help="Must rise with every release; the default is the current time")
    release.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.key.resolve().is_relative_to(REPO):
        parser.error("Keep the private signing key outside the repository")
    (new_key if args.command == "new-key" else sign)(args, parser)


if __name__ == "__main__":
    main()
