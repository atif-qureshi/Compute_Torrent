"""Authentication, password hashing, HS256 JWT tokens, and encrypted node API tokens."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Optional

VALID_ROLES = {"requester", "worker", "full_node"}
REQUESTER_ROLES = {"requester", "full_node", "operator"}
WORKER_ROLES = {"worker", "full_node", "operator"}

ROLE_LABELS = {
    "requester": "Model Requester",
    "worker": "Worker Node",
    "full_node": "Full Node",
    "operator": "Workspace Operator",
    "admin": "Platform Administrator",
}

PBKDF2_ITERATIONS = 600_000
JWT_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
ADMIN_JWT_TTL_SECONDS = 60 * 60 * 12  # 12 hours
_FALLBACK_SECRET = secrets.token_hex(32)
_ADMIN_SECRET = {"value": ""}


def _jwt_secret() -> bytes:
    secret = (
        os.getenv("COMPUTETORRENT_JWT_SECRET", "").strip()
        or os.getenv("COMPUTETORRENT_SESSION_SECRET", "").strip()
        or os.getenv("COMPUTETORRENT_API_TOKEN", "").strip()
        or _FALLBACK_SECRET
    )
    return secret.encode("utf-8")


def set_admin_secret(secret: str) -> None:
    """Use this admin signing key unless COMPUTETORRENT_ADMIN_JWT_SECRET is set."""
    _ADMIN_SECRET["value"] = secret


def _admin_jwt_secret() -> bytes:
    """Never the user key: the web portals know that one, and could make themselves admin."""
    return (os.getenv("COMPUTETORRENT_ADMIN_JWT_SECRET", "").strip() or _ADMIN_SECRET["value"]
            or "admin|" + _FALLBACK_SECRET).encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash:
        return False
    try:
        algo, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(computed, expected)
    except (ValueError, TypeError):
        return False


# Checked when an email has no account, so both cases take equally long.
_NO_ACCOUNT_HASH = hash_password(secrets.token_hex(16))


def verify_login(password: str, stored_hash: Optional[str]) -> bool:
    """Check a password without showing, by its timing, whether the account exists."""
    matched = verify_password(password, stored_hash or _NO_ACCOUNT_HASH)
    missing = PBKDF2_ITERATIONS - hash_iterations(stored_hash or _NO_ACCOUNT_HASH)
    if missing > 0:  # An older, faster hash must not be recognizable by its speed.
        hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), b"same-time", missing)
    return matched and bool(stored_hash)


def hash_iterations(stored_hash: str) -> int:
    try:
        return int(stored_hash.split("$", 2)[1])
    except (AttributeError, IndexError, ValueError):
        return 0


def needs_rehash(stored_hash: str) -> bool:
    """True for hashes from before the work factor was raised. They keep working."""
    return hash_iterations(stored_hash) < PBKDF2_ITERATIONS


def password_version(password_hash: Optional[str]) -> str:
    """Identifies the current password inside a session token.

    It changes with every new password, which ends all sessions from before it.
    """
    key = hashlib.sha256(b"ct-password-version-v1|" + _jwt_secret()).digest()
    return hmac.new(key, (password_hash or "").encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def create_access_token(
    user_id: str,
    email: str,
    name: str,
    role: str,
    password_hash: str,
    ttl_seconds: int = JWT_TTL_SECONDS,
) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "email": email,
        "name": name,
        "role": role,
        "pwv": password_version(password_hash),
        "iat": now,
        "exp": now + ttl_seconds,
        "jti": secrets.token_hex(12),
    }
    signing_input = (
        _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    )
    sig = hmac.new(_jwt_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> Optional[dict]:
    if not token or not isinstance(token, str):
        return None
    parts = token.strip().split(".")
    if len(parts) != 3:
        return None
    signing_input = f"{parts[0]}.{parts[1]}"
    try:
        presented_sig = _b64url_decode(parts[2])
        expected_sig = hmac.new(_jwt_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(presented_sig, expected_sig):
            return None
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        if not payload.get("sub") or payload.get("role") not in VALID_ROLES:
            return None
        if str(payload.get("jti") or "") in revoked_tokens:
            return None
        return payload
    except Exception:
        return None


def generate_node_api_token() -> str:
    return f"ctnode_{secrets.token_urlsafe(28)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _derive_keystream(nonce: bytes, length: int) -> bytes:
    key = hashlib.sha256(b"ct-node-seal-v1|" + _jwt_secret()).digest()
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def seal_node_token(plaintext: str) -> str:
    """Encrypt a personal node API token for authenticated retrieval by its owner."""
    raw = plaintext.encode("utf-8")
    nonce = secrets.token_bytes(16)
    stream = _derive_keystream(nonce, len(raw))
    cipher = bytes(a ^ b for a, b in zip(raw, stream))
    tag_key = hashlib.sha256(b"ct-node-mac-v1|" + _jwt_secret()).digest()
    tag = hmac.new(tag_key, nonce + cipher, hashlib.sha256).digest()[:16]
    return _b64url_encode(nonce + tag + cipher)


def unseal_node_token(sealed: str) -> Optional[str]:
    if not sealed:
        return None
    try:
        blob = _b64url_decode(sealed)
        if len(blob) < 33:
            return None
        nonce, tag, cipher = blob[:16], blob[16:32], blob[32:]
        tag_key = hashlib.sha256(b"ct-node-mac-v1|" + _jwt_secret()).digest()
        expected_tag = hmac.new(tag_key, nonce + cipher, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, expected_tag):
            return None
        stream = _derive_keystream(nonce, len(cipher))
        raw = bytes(a ^ b for a, b in zip(cipher, stream))
        return raw.decode("utf-8")
    except Exception:
        return None


@dataclass
class Principal:
    user_id: str
    email: str
    name: str
    role: str
    is_operator: bool = False
    auth_type: str = "jwt"


def extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization or not isinstance(authorization, str):
        return ""
    if not authorization.startswith("Bearer "):
        return ""
    return authorization[7:].strip()


class RevokedTokens:
    """Signed-out tokens until they expire. main_production.py puts them in the database."""

    def __init__(self):
        self._until: dict[str, int] = {}

    def add(self, jti: str, expires: int) -> None:
        now = time.time()
        self._until = {known: until for known, until in self._until.items() if until > now}
        self._until[jti] = expires

    def __contains__(self, jti: str) -> bool:
        return self._until.get(jti, 0) > time.time()


revoked_tokens = RevokedTokens()


def use_revocation_store(store) -> None:
    global revoked_tokens
    revoked_tokens = store


def revoke_token(claims: Optional[dict]) -> None:
    """End one session, whatever token it came from."""
    if claims and claims.get("jti"):
        revoked_tokens.add(str(claims["jti"]), int(claims.get("exp") or 0))


def create_admin_token(
    email: str,
    name: str = "Platform Administrator",
    scope: str = "admin",
    ttl_seconds: int = ADMIN_JWT_TTL_SECONDS,
) -> tuple[str, int]:
    now = int(time.time())
    exp = now + ttl_seconds
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": "admin",
        "email": email,
        "name": name,
        "role": "admin",
        "scope": scope,
        "aud": "computetorrent-admin",
        "iat": now,
        "exp": exp,
        "jti": secrets.token_hex(16),
    }
    signing_input = (
        _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    )
    sig = hmac.new(_admin_jwt_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(sig)}", exp


def decode_admin_token(token: str, *, allow_ws_read: bool = False) -> Optional[dict]:
    if not token or not isinstance(token, str):
        return None
    parts = token.strip().split(".")
    if len(parts) != 3:
        return None
    signing_input = f"{parts[0]}.{parts[1]}"
    try:
        presented_sig = _b64url_decode(parts[2])
        expected_sig = hmac.new(_admin_jwt_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(presented_sig, expected_sig):
            return None
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if payload.get("role") != "admin" or payload.get("aud") != "computetorrent-admin":
            return None
        scope = payload.get("scope")
        allowed_scopes = {"admin", "ws-read"} if allow_ws_read else {"admin"}
        if scope not in allowed_scopes:
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        if str(payload.get("jti") or "") in revoked_tokens:
            return None
        return payload
    except Exception:
        return None
