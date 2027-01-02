"""Sign update manifests with a throwaway key, for the updater tests."""
import base64
import sys
import time
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "08-provider-node/05-desktop-app-shell"))
import provider_update
import release_key

KEY = Ed25519PrivateKey.generate()


def trust_key(test):
    """Make this test run as an app that was built with KEY."""
    active = patch.object(release_key, "RELEASE_PUBLIC_KEY", KEY.public_key().public_bytes_raw().hex())
    active.start()
    test.addCleanup(active.stop)


def signed(manifest, key=KEY, **changes):
    now = int(time.time())
    release = {"schema": 1, "platform": "windows-x64", "sequence": 10, "issued": now - 1, "expires": now + 300,
               **{field: manifest[field] for field in ("version", "filename", "sha256", "size")}, **changes}
    signature = base64.b64encode(key.sign(provider_update.signed_bytes(release))).decode()
    return {**manifest, "signed_release": {"release": release, "signature": signature}}
