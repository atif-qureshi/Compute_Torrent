from control_routes import candidates as route_candidates, proof as route_proof, register_digest
from auth import (
    VALID_ROLES, REQUESTER_ROLES, WORKER_ROLES, ROLE_LABELS,
    hash_password, verify_password, create_access_token, decode_access_token,
    decode_admin_token, verify_login, password_version, needs_rehash,
    revoke_token, set_admin_secret, use_revocation_store,
    generate_node_api_token, hash_token, seal_node_token, unseal_node_token,
    Principal, extract_bearer_token,
)
import ipaddress
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, UploadFile, File, Form, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi import Request
from fastapi.responses import JSONResponse, FileResponse
from sqlalchemy import create_engine, func, Column, Integer, String, Float, Boolean, DateTime, JSON, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.attributes import flag_modified
from pydantic import BaseModel
from typing import Optional, List, Dict, Literal
from datetime import datetime, timedelta
from rate_limit import BodyLimit, LoginGuard, Quota, client_address
from mailer import is_smtp_configured, send_verification_email, send_password_reset_email
from contextlib import contextmanager
import threading
import json
import math
import shutil
import time
import asyncio
import uuid
import os
import re
import sys
import hashlib
import hmac
import secrets
import urllib.request
from pathlib import Path

# Database configuration
DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/computetorrent"

try:
    DATABASE_URL = os.getenv("DATABASE_URL", DATABASE_URL)
    engine = create_engine(DATABASE_URL)
    SessionLocal = sessionmaker(bind=engine)
    Base = declarative_base()
    DB_AVAILABLE = True
except Exception as e:
    print(f"[WARN] Database connection failed: {e}")
    print("Running in mock mode without database")
    DB_AVAILABLE = False
    Base = None
    SessionLocal = None

# Database Models
if DB_AVAILABLE:
    class User(Base):
        __tablename__ = "users"
        id = Column(String, primary_key=True, index=True)
        email = Column(String, unique=True, index=True, nullable=False)
        name = Column(String, nullable=False)
        password_hash = Column(String, nullable=False)
        role = Column(String, nullable=False, default="requester")
        avatar_url = Column(String, nullable=True)
        auth_provider = Column(String, nullable=False, default="email")
        email_verified = Column(Boolean, nullable=False, default=False)
        node_api_token_hash = Column(String, unique=True, index=True, nullable=False)
        node_api_token_sealed = Column(String, nullable=False)
        created_at = Column(DateTime, default=datetime.utcnow)

    class AuthToken(Base):
        __tablename__ = "auth_tokens"
        id = Column(String, primary_key=True, index=True)
        user_id = Column(String, index=True, nullable=False)
        purpose = Column(String, index=True, nullable=False)
        token_hash = Column(String, unique=True, index=True, nullable=False)
        expires_at = Column(DateTime, nullable=False)
        used_at = Column(DateTime, nullable=True)
        created_at = Column(DateTime, default=datetime.utcnow)

    class UserModel(Base):
        __tablename__ = "user_models"
        id = Column(String, primary_key=True, index=True)
        owner_user_id = Column(String, index=True, nullable=False)
        name = Column(String, nullable=False)
        model_type = Column(String, nullable=False, default="petals_hf")
        source_identifier = Column(String, nullable=True)
        file_name = Column(String, nullable=True)
        file_path = Column(String, nullable=True)
        file_size_bytes = Column(Integer, nullable=True)
        sha256 = Column(String, nullable=True)
        config = Column(JSON, nullable=False, default=dict)
        created_at = Column(DateTime, default=datetime.utcnow)
        updated_at = Column(DateTime, default=datetime.utcnow)

    class Seeder(Base):
        __tablename__ = "seeders"
        
        id = Column(Integer, primary_key=True)
        node_id = Column(String, unique=True, index=True)
        owner_user_id = Column(String, index=True, nullable=True)
        tier = Column(Integer)
        profile = Column(JSON)
        status = Column(String, default="offline")
        latency_ms = Column(Float, nullable=True)
        last_heartbeat = Column(DateTime, default=datetime.utcnow)
        tasks_completed = Column(Integer, default=0)
        credits_earned = Column(Float, default=0.0)

    class SeederCredential(Base):
        __tablename__ = "seeder_credentials"
        id = Column(Integer, primary_key=True)
        node_id = Column(String, unique=True, index=True, nullable=False)
        token_hash = Column(String, nullable=False)
        created_at = Column(DateTime, default=datetime.utcnow)

    class CreditLedger(Base):
        __tablename__ = "credit_ledger"
        id = Column(Integer, primary_key=True)
        account_id = Column(String, index=True, nullable=False)
        entry_type = Column(String, nullable=False)
        amount = Column(Float, nullable=False)
        task_id = Column(String, nullable=True, index=True)
        description = Column(String, nullable=False)
        created_at = Column(DateTime, default=datetime.utcnow)

    class RevokedToken(Base):
        """A signed-out session token, kept until the token would have expired anyway."""
        __tablename__ = "revoked_tokens"
        jti = Column(String, primary_key=True)
        expires_at = Column(Integer, index=True, nullable=False)

    class ServerSecret(Base):
        """Keys the coordinator made for itself. Nothing else can read this table."""
        __tablename__ = "server_secrets"
        name = Column(String, primary_key=True)
        value = Column(String, nullable=False)

    # Create tables and apply additive multi-tenant migrations on existing volumes
    try:
        Base.metadata.create_all(bind=engine)
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE seeders ADD COLUMN IF NOT EXISTS owner_user_id VARCHAR"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_seeders_owner_user_id ON seeders (owner_user_id)"))
            conn.execute(text("ALTER TABLE seeders ADD COLUMN IF NOT EXISTS latency_ms DOUBLE PRECISION"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url VARCHAR"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_provider VARCHAR NOT NULL DEFAULT 'email'"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT TRUE"))
        print("✅ Database tables created and migrated")
    except Exception as e:
        print(f"[WARN] Table creation warning: {e}")

    class DatabaseRevocations:
        """Signed-out tokens, so that they stay signed out after a restart."""

        def add(self, jti: str, expires: int) -> None:
            with SessionLocal() as db:
                db.query(RevokedToken).filter(RevokedToken.expires_at < int(time.time())).delete()
                db.merge(RevokedToken(jti=jti, expires_at=expires))
                db.commit()

        def __contains__(self, jti: str) -> bool:
            with SessionLocal() as db:
                return db.query(RevokedToken.jti).filter(RevokedToken.jti == jti).first() is not None

    def _own_admin_secret() -> str:
        """The admin signing key for installations that did not set COMPUTETORRENT_ADMIN_JWT_SECRET."""
        with SessionLocal() as db:
            row = db.get(ServerSecret, "admin-jwt")
            if row is None:
                row = ServerSecret(name="admin-jwt", value=secrets.token_hex(32))
                db.add(row)
                db.commit()
            return row.value

    use_revocation_store(DatabaseRevocations())
    try:
        set_admin_secret(_own_admin_secret())
    except Exception as e:
        print(f"[WARN] Admin sessions will end at every restart, no stored signing key: {type(e).__name__}")
# Mock storage is also initialized in database mode so request handlers can
# use one shared code path for status and connected provider bookkeeping.
MOCK_SEEDERS = {}

MOCK_CREDIT_LEDGER = []
MOCK_SEEDER_CREDENTIALS = {}
MOCK_USERS = {}
MOCK_USER_MODELS = {}
MOCK_AUTH_TOKENS = {}
_EMAIL_RATE_LIMITS: Dict[str, float] = {}
login_guard = LoginGuard()


def _limit(name: str, default: int) -> int:
    return max(0, int(os.getenv(name, str(default))))


# 0 turns a limit off. The "everybody" ones also hold when all visitors share one address,
# as they do behind Docker's own network.
register_quota = Quota(_limit("COMPUTETORRENT_REGISTRATIONS_PER_HOUR", 10), 3600)
register_total = Quota(20 * register_quota.limit, 3600)
enroll_quota = Quota(_limit("COMPUTETORRENT_ENROLLMENTS_PER_HOUR", 30), 3600)
MAX_NODES_PER_USER = _limit("COMPUTETORRENT_MAX_NODES_PER_USER", 20)


def _too_many(wait_s: int, what: str) -> HTTPException:
    return HTTPException(status_code=429, detail=f"Too many {what}. Try again in {math.ceil(wait_s / 60)} minute(s).",
                         headers={"Retry-After": str(wait_s)})

# Pydantic models
class SeederEnrollment(BaseModel):
    tier: int = 2
    profile: Dict = {}

class SeederProfile(BaseModel):
    GPU: Optional[str] = None
    VRAM: int = 0
    CUDA: bool = False
    RAM: int = 0

class SeederRegister(BaseModel):
    node_id: str
    tier: int
    profile: SeederProfile

class RegisterRequest(BaseModel):
    email: str
    name: str
    password: str
    role: Literal["requester", "worker", "full_node"] = "requester"

class LoginRequest(BaseModel):
    email: str
    password: str


# FastAPI app
app = FastAPI(
    title="ComputeTorrent Orchestrator",
    version="1.0.0",
    description="Decentralized P2P LLM Inference Coordination",
    # The API description lists every admin route, so it is public only on request.
    **({} if os.getenv("COMPUTETORRENT_ENABLE_DOCS", "false").strip().lower() in {"1", "true", "yes"}
       else dict(docs_url=None, redoc_url=None, openapi_url=None)),
)

# CORS - allow web portal
WEB_ORIGINS = [origin.strip().rstrip("/") for origin in
               os.getenv("COMPUTETORRENT_CORS_ORIGINS", "http://localhost:3000").split(",") if origin.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=WEB_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

API_TOKEN = os.getenv("COMPUTETORRENT_API_TOKEN", "").strip()
SEEDER_ENROLLMENT_TOKEN = os.getenv("COMPUTETORRENT_SEEDER_ENROLLMENT_TOKEN", "").strip()
if SEEDER_ENROLLMENT_TOKEN == "local-volunteer-join":
    # This code was printed in the docs and built into old apps, so everyone knows it.
    # Connected providers keep their own credentials; only new ones are refused.
    print("[SECURITY] The join code 'local-volunteer-join' is public, so new providers cannot join with it. "
          "Set COMPUTETORRENT_SEEDER_ENROLLMENT_TOKEN to a random value.", flush=True)
    SEEDER_ENROLLMENT_TOKEN = ""
PROVIDER_UPDATE_DIR = Path(os.getenv("COMPUTETORRENT_PROVIDER_UPDATE_DIR", "/data/provider-updates"))
HOST_NETWORK_FILE = Path(
    os.getenv(
        "COMPUTETORRENT_HOST_NETWORK_FILE",
        str(Path(os.getenv("COMPUTETORRENT_SWARM_DATA", str(PROVIDER_UPDATE_DIR.parent))) / "host-network.json"),
    )
)
_RUNTIME_HOST_NETWORK: dict = {}


def is_valid_lan_ipv4(value: Optional[str]) -> bool:
    if not isinstance(value, str):
        return False
    value = value.strip()
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    return isinstance(addr, ipaddress.IPv4Address) and not addr.is_loopback and not addr.is_link_local and not addr.is_unspecified


_LAN_NETWORKS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def is_private_lan_ipv4(value: Optional[str]) -> bool:
    """An address inside somebody's own network, never one on the Internet."""
    return is_valid_lan_ipv4(value) and any(ipaddress.ip_address(value.strip()) in n for n in _LAN_NETWORKS)


def record_host_lan_state(lan_ip: str, interface: Optional[str] = None, source: str = "provider-heartbeat") -> Optional[dict]:
    if not is_private_lan_ipv4(lan_ip):
        return None
    lan_ip = lan_ip.strip()
    payload = {
        "lan_ip": lan_ip,
        "interface": str(interface).strip()[:64] if interface else None,
        "source": source,
        "updated_at": int(time.time()),
    }
    _RUNTIME_HOST_NETWORK.clear()
    _RUNTIME_HOST_NETWORK.update(payload)
    try:
        HOST_NETWORK_FILE.parent.mkdir(parents=True, exist_ok=True)
        HOST_NETWORK_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    return payload


def current_host_lan_state() -> dict:
    best: dict = {}
    if HOST_NETWORK_FILE.is_file():
        try:
            disk = json.loads(HOST_NETWORK_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(disk, dict) and is_private_lan_ipv4(disk.get("lan_ip")):
                best = {
                    "lan_ip": str(disk["lan_ip"]).strip(),
                    "interface": disk.get("interface"),
                    "source": disk.get("source") or "host-sync",
                    "updated_at": int(disk.get("updated_at") or 0),
                }
        except (OSError, ValueError, TypeError):
            pass
    if is_valid_lan_ipv4(_RUNTIME_HOST_NETWORK.get("lan_ip")):
        if int(_RUNTIME_HOST_NETWORK.get("updated_at") or 0) >= int(best.get("updated_at") or 0):
            best = dict(_RUNTIME_HOST_NETWORK)
    if not best:
        env_host = os.getenv("COMPUTETORRENT_LIBP2P_ADVERTISE_HOST", "").strip()
        if is_valid_lan_ipv4(env_host):
            best = {"lan_ip": env_host, "interface": None, "source": "env", "updated_at": 0}
    return best


app.state.current_host_lan_state = current_host_lan_state


_UPDATE_HASH_CACHE: Dict[str, tuple] = {}


def _cached_file_sha256(path: Path) -> str:
    stat = path.stat()
    key = str(path)
    cached = _UPDATE_HASH_CACHE.get(key)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        while True:
            chunk = fp.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    hex_val = digest.hexdigest().lower()
    _UPDATE_HASH_CACHE[key] = (stat.st_mtime_ns, stat.st_size, hex_val)
    return hex_val


def _read_provider_update_manifest() -> Optional[dict]:
    """Read and validate the latest provider update manifest + package SHA-256 from disk."""
    manifest_file = PROVIDER_UPDATE_DIR / "manifest.json"
    if not manifest_file.is_file():
        return None
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    if not isinstance(manifest, dict):
        return None
    filename = str(manifest.get("filename") or "").strip()
    sha256 = str(manifest.get("sha256") or "").strip().lower()
    version = str(manifest.get("version") or "").strip()
    if not filename or not version or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        return None
    package = PROVIDER_UPDATE_DIR / filename
    if not package.is_file():
        return None
    actual_size = package.stat().st_size
    expected_size = int(manifest.get("size") or 0)
    if expected_size and actual_size != expected_size:
        return None
    try:
        actual_sha256 = _cached_file_sha256(package)
    except OSError:
        return None
    if actual_sha256 != sha256:
        return None
    return {
        **manifest,
        "version": version,
        "filename": filename,
        "sha256": sha256,
        "size": actual_size,
        "checksum_verified": True,
    }


app.state.read_provider_update_manifest = _read_provider_update_manifest


@app.get("/api/provider-update/manifest")
def provider_update_manifest():
    """Return the JSON manifest for the latest provider installer."""
    manifest = _read_provider_update_manifest()
    if manifest is None:
        manifest_file = PROVIDER_UPDATE_DIR / "manifest.json"
        if not manifest_file.is_file():
            raise HTTPException(404, "No provider update available")
        raise HTTPException(503, "Provider update manifest or package is invalid")
    return JSONResponse(content=manifest, headers={"Cache-Control": "no-store"})


@app.get("/api/provider-update/download")
def provider_update_download():
    """Stream the latest provider installer (.exe) file with Range/resume support."""
    manifest = _read_provider_update_manifest()
    if manifest is None:
        manifest_file = PROVIDER_UPDATE_DIR / "manifest.json"
        if not manifest_file.is_file():
            raise HTTPException(404, "No provider update available")
        raise HTTPException(503, "Provider update package not available or size mismatch")
    filename = manifest["filename"]
    package = PROVIDER_UPDATE_DIR / filename
    return FileResponse(
        str(package),
        media_type="application/octet-stream",
        filename=filename,
        headers={
            "Cache-Control": "no-store",
            "X-Update-Version": manifest["version"],
            "X-Update-SHA256": manifest["sha256"],
        },
    )


def valid_api_token(value: Optional[str]) -> bool:
    if not API_TOKEN or not value or not value.startswith("Bearer "):
        return False
    return hmac.compare_digest(value[7:].strip(), API_TOKEN)


_SAFE_AVATAR_PATH_RE = re.compile(r"^/api/avatars/[A-Za-z0-9._-]{1,120}\.(png|jpg|jpeg|webp|gif)$")
_SAFE_AVATAR_FILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}\.(png|jpg|jpeg|webp|gif)$")
_AVATAR_MAX_BYTES = 3 * 1024 * 1024
_AVATAR_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _detect_avatar_image(data: bytes) -> Optional[tuple]:
    """Validate uploaded image magic bytes and return (ext, mime_type)."""
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return (".png", "image/png")
    if data.startswith(b"\xff\xd8\xff"):
        return (".jpg", "image/jpeg")
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return (".gif", "image/gif")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return (".webp", "image/webp")
    return None


def _sanitize_avatar_url(value: Optional[str]) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 512:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return None
    if cleaned.startswith("https://"):
        return cleaned
    if _SAFE_AVATAR_PATH_RE.fullmatch(cleaned):
        return cleaned
    return None


def _serialize_user(user: dict) -> dict:
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "role": user["role"],
        "role_label": ROLE_LABELS.get(user["role"], user["role"]),
        "avatar_url": user.get("avatar_url"),
        "auth_provider": user.get("auth_provider") or "email",
        "email_verified": bool(user.get("email_verified", False)),
        "created_at": user.get("created_at"),
    }


def _lookup_user_by_id(user_id: str) -> Optional[dict]:
    if DB_AVAILABLE:
        db = get_db()
        try:
            u = db.query(User).filter(User.id == user_id).first()
            if not u:
                return None
            return {
                "id": u.id,
                "email": u.email,
                "name": u.name,
                "role": u.role,
                "avatar_url": getattr(u, "avatar_url", None),
                "auth_provider": getattr(u, "auth_provider", None) or "email",
                "email_verified": bool(getattr(u, "email_verified", False)),
                "password_hash": u.password_hash,
                "node_api_token_hash": u.node_api_token_hash,
                "node_api_token_sealed": u.node_api_token_sealed,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
        finally:
            db.close()
    return MOCK_USERS.get(user_id)


def _lookup_user_by_email(email: str) -> Optional[dict]:
    normalized = email.strip().lower()
    if DB_AVAILABLE:
        db = get_db()
        try:
            u = db.query(User).filter(User.email == normalized).first()
            if not u:
                return None
            return {
                "id": u.id,
                "email": u.email,
                "name": u.name,
                "role": u.role,
                "avatar_url": getattr(u, "avatar_url", None),
                "auth_provider": getattr(u, "auth_provider", None) or "email",
                "email_verified": bool(getattr(u, "email_verified", False)),
                "password_hash": u.password_hash,
                "node_api_token_hash": u.node_api_token_hash,
                "node_api_token_sealed": u.node_api_token_sealed,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
        finally:
            db.close()
    for u in MOCK_USERS.values():
        if u["email"] == normalized:
            return u
    return None


def _lookup_user_by_node_token(token: str) -> Optional[dict]:
    if not token:
        return None
    token_digest = hash_token(token)
    if DB_AVAILABLE:
        db = get_db()
        try:
            u = db.query(User).filter(User.node_api_token_hash == token_digest).first()
            if not u:
                return None
            return {
                "id": u.id,
                "email": u.email,
                "name": u.name,
                "role": u.role,
            }
        finally:
            db.close()
    for u in MOCK_USERS.values():
        if hmac.compare_digest(u.get("node_api_token_hash", ""), token_digest):
            return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"]}
    return None


def _resolve_principal(request: Request) -> Optional[Principal]:
    auth_header = request.headers.get("authorization")
    if valid_api_token(auth_header):
        return Principal(
            user_id="web-portal",
            email="operator@local",
            name="Workspace Operator",
            role="operator",
            is_operator=True,
            auth_type="operator_token",
        )
    bearer = extract_bearer_token(auth_header)
    if not bearer:
        return None
    admin_claims = decode_admin_token(bearer)
    if admin_claims:
        return Principal(
            user_id="admin",
            email=admin_claims.get("email", "admin@computetorrent.com"),
            name=admin_claims.get("name", "Platform Administrator"),
            role="admin",
            is_operator=True,
            auth_type="admin_jwt",
        )
    claims = decode_access_token(bearer)
    if not claims:
        return None
    user = _lookup_user_by_id(claims["sub"])
    if not user:
        return None
    # A session ends when the password it was issued for is changed or reset.
    if not hmac.compare_digest(str(claims.get("pwv") or ""), password_version(user.get("password_hash"))):
        return None
    return Principal(
        user_id=user["id"],
        email=user["email"],
        name=user["name"],
        role=user["role"],
        is_operator=False,
        auth_type="jwt",
    )


def _current_principal(request: Request) -> Principal:
    principal = getattr(request.state, "principal", None)
    if not principal:
        raise HTTPException(status_code=401, detail="Authentication required")
    return principal


_PUBLIC_API_PATHS = {
    "/api/health",
    "/api/public/stats",
    "/api/auth/register",
    "/api/auth/login",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
    "/api/auth/verify-email",
    "/api/admin/login",
    "/api/seeders/enroll",
    "/api/network/bootstrap",
    "/api/network/identity",
    "/api/provider-update/manifest",
    "/api/provider-update/download",
}


@app.middleware("http")
async def protect_api(request: Request, call_next):
    # The path the router uses. request.url is built from the Host header, which the
    # caller controls: "Host: x/api/health?" once made every path look public.
    path = request.scope["path"]
    is_public_avatar = request.method == "GET" and path.startswith("/api/avatars/")
    if path.startswith("/api/") and path not in _PUBLIC_API_PATHS and not is_public_avatar:
        principal = await asyncio.to_thread(_resolve_principal, request)
        if not principal:
            return JSONResponse({"detail": "A valid bearer token or user session is required"}, status_code=401)
        request.state.principal = principal
    return await call_next(request)

# What a database step in a worker thread returns when its request handler should go on.
CONTINUE = object()

# WebSocket connection manager
PROVIDER_HEARTBEAT_TIMEOUT = 45


class ConnectionManager:
    def __init__(self):
        self.active_seeders: Dict[str, WebSocket] = {}
        self.seeder_info: Dict[str, dict] = {}
        self.round_robin_cursor = 0
        self.global_assignment_paused = False
    
    async def connect(self, node_id: str, websocket: WebSocket, network_mode: str = "LAN", client_ip: str = ""):
        old_socket = self.active_seeders.get(node_id)
        self.active_seeders[node_id] = websocket
        if old_socket is not None and old_socket is not websocket:
            try:
                await old_socket.close(code=1000, reason="Replaced by new session")
            except Exception:
                pass
        if self.active_seeders.get(node_id) is not websocket:
            return False
        info = self.seeder_info.setdefault(node_id, {})
        info["last_seen"] = time.monotonic()
        info["network_mode"] = network_mode
        info["client_ip"] = client_ip
        info["last_ip"] = client_ip
        info["state"] = "paused" if info.get("admin_paused") else "online"
        print(f"[OK] Seeder connected ({network_mode}): {node_id} from {client_ip}")
        return True

    def get_network_stats(self) -> dict:
        lan_count = sum(1 for n in self.active_seeders if self.seeder_info.get(n, {}).get("network_mode") == "LAN")
        wan_count = sum(1 for n in self.active_seeders if self.seeder_info.get(n, {}).get("network_mode") == "WAN")
        return {
            "total_active": len(self.active_seeders),
            "lan_providers": lan_count,
            "wan_providers": wan_count,
        }

    def disconnect(self, node_id: str, websocket: WebSocket):
        if self.active_seeders.get(node_id) is not websocket:
            return False
        del self.active_seeders[node_id]
        self.seeder_info.setdefault(node_id, {}).update(busy=False, state="offline")
        return True

    def control_age(self, node_id: str):
        info = self.seeder_info.get(node_id, {})
        if node_id not in self.active_seeders or "last_seen" not in info:
            return None
        return round(max(0.0, time.monotonic() - info["last_seen"]), 1)

    async def send_to_seeder(self, message: dict, node_id: str):
        if node_id in self.active_seeders:
            try:
                await self.active_seeders[node_id].send_text(json.dumps(message))
                return True
            except Exception:
                return False
        return False
    
    def get_available_seeders(self):
        return list(self.active_seeders.keys())

manager = ConnectionManager()

USER_MODELS_DIR = Path(
    os.getenv(
        "COMPUTETORRENT_USER_MODELS_DIR",
        str(Path(os.getenv("COMPUTETORRENT_SWARM_DATA", "/data")) / "user_models"),
    )
).resolve()

USER_AVATARS_DIR = Path(
    os.getenv(
        "COMPUTETORRENT_USER_AVATARS_DIR",
        str(Path(os.getenv("COMPUTETORRENT_SWARM_DATA", "/data")) / "user_avatars"),
    )
).resolve()


def _public_web_url(request: Optional[Request] = None, explicit_origin: Optional[str] = None) -> str:
    """The website address for links in emails.

    These links carry secret tokens, so a request may only pick an address that the
    operator already listed in COMPUTETORRENT_CORS_ORIGINS. Anything else is ignored.
    """
    configured = (os.getenv("PUBLIC_WEB_URL") or os.getenv("COMPUTETORRENT_PUBLIC_WEB_URL") or "").strip().rstrip("/")
    if configured.startswith(("http://", "https://")):
        return configured
    suggested = [explicit_origin]
    if request is not None:
        suggested += [request.headers.get("x-public-origin"), request.headers.get("origin")]
    for origin in suggested:
        if isinstance(origin, str) and origin.strip().rstrip("/") in WEB_ORIGINS:
            return origin.strip().rstrip("/")
    return "http://localhost:3001"


def _avatar_owner_prefix(user_id: str) -> str:
    """Uploaded avatar filenames start with this, so a file shows who owns it."""
    return (re.sub(r"[^A-Za-z0-9_-]", "", user_id)[:32] or "user") + "_"


def _delete_local_avatar_file(avatar_url: Optional[str], user_id: str) -> None:
    """Delete an uploaded avatar, but only when this user uploaded it."""
    if not avatar_url or not avatar_url.startswith("/api/avatars/"):
        return
    filename = avatar_url[len("/api/avatars/"):]
    if not _SAFE_AVATAR_FILE_RE.fullmatch(filename) or not filename.startswith(_avatar_owner_prefix(user_id)):
        return
    target = (USER_AVATARS_DIR / filename).resolve()
    if USER_AVATARS_DIR in target.parents and target.is_file():
        try:
            target.unlink()
        except OSError:
            pass


def _create_auth_token(user_id: str, purpose: str, ttl_minutes: int) -> str:
    raw_token = secrets.token_urlsafe(32)
    token_digest = hash_token(raw_token)
    now = datetime.utcnow()
    expires_at = now + timedelta(minutes=ttl_minutes)
    token_id = f"tok-{uuid.uuid4().hex[:16]}"
    if DB_AVAILABLE:
        db = get_db()
        try:
            db.query(AuthToken).filter(
                AuthToken.user_id == user_id,
                AuthToken.purpose == purpose,
                AuthToken.used_at.is_(None),
            ).update({"used_at": now})
            db.add(AuthToken(
                id=token_id,
                user_id=user_id,
                purpose=purpose,
                token_hash=token_digest,
                expires_at=expires_at,
                created_at=now,
            ))
            db.commit()
        except Exception:
            db.rollback()
            raise HTTPException(status_code=503, detail="Could not issue security token")
        finally:
            db.close()
    else:
        for existing in MOCK_AUTH_TOKENS.values():
            if existing["user_id"] == user_id and existing["purpose"] == purpose and existing["used_at"] is None:
                existing["used_at"] = now
        MOCK_AUTH_TOKENS[token_digest] = {
            "id": token_id,
            "user_id": user_id,
            "purpose": purpose,
            "token_hash": token_digest,
            "expires_at": expires_at,
            "used_at": None,
            "created_at": now,
        }
    return raw_token


def _consume_auth_token(raw_token: str, purpose: str) -> Optional[str]:
    cleaned = (raw_token or "").strip()
    if not cleaned or len(cleaned) > 256:
        return None
    token_digest = hash_token(cleaned)
    now = datetime.utcnow()
    if DB_AVAILABLE:
        db = get_db()
        try:
            # One statement, so that of two requests at the same moment only one succeeds.
            used = db.query(AuthToken).filter(
                AuthToken.token_hash == token_digest, AuthToken.purpose == purpose,
                AuthToken.used_at.is_(None), AuthToken.expires_at >= now,
            ).update({"used_at": now}, synchronize_session=False)
            if used != 1:
                return None
            user_id = db.query(AuthToken.user_id).filter(AuthToken.token_hash == token_digest).scalar()
            db.commit()
            return user_id
        finally:
            db.close()
    row = MOCK_AUTH_TOKENS.get(token_digest)
    if not row or row["purpose"] != purpose or row["used_at"] is not None or row["expires_at"] < now:
        return None
    row["used_at"] = now
    return row["user_id"]


def _list_user_models_for_owner(owner_user_id: str) -> list:
    if DB_AVAILABLE:
        db = get_db()
        try:
            rows = (
                db.query(UserModel)
                .filter(UserModel.owner_user_id == owner_user_id)
                .order_by(UserModel.created_at.desc())
                .all()
            )
            return [
                {
                    "id": r.id,
                    "owner_user_id": r.owner_user_id,
                    "name": r.name,
                    "model_type": r.model_type,
                    "source_identifier": r.source_identifier,
                    "file_name": r.file_name,
                    "file_path": r.file_path,
                    "file_size_bytes": r.file_size_bytes,
                    "sha256": r.sha256,
                    "config": r.config or {},
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                }
                for r in rows
            ]
        finally:
            db.close()
    items = [m for m in MOCK_USER_MODELS.values() if m["owner_user_id"] == owner_user_id]
    items.sort(key=lambda m: m.get("created_at", ""), reverse=True)
    return items


def _is_operator_node(node_id: str) -> bool:
    """A provider that joined with the operator's own code, not with a user's node token."""
    if DB_AVAILABLE:
        db = get_db()
        try:
            row = db.query(Seeder.owner_user_id).filter(Seeder.node_id == node_id).first()
            return row is not None and row[0] is None
        finally:
            db.close()
    row = MOCK_SEEDERS.get(node_id)
    return row is not None and row.get("owner_user_id") is None


def _get_node_owner(node_id: str) -> Optional[str]:
    if DB_AVAILABLE:
        db = get_db()
        try:
            row = db.query(Seeder).filter(Seeder.node_id == node_id).first()
            return row.owner_user_id if row else None
        finally:
            db.close()
    return MOCK_SEEDERS.get(node_id, {}).get("owner_user_id")


from distributed import install as install_distributed, sanitize_shared_profile, CATALOG as DISTRIBUTED_CATALOG
from admin_routes import install_admin

admin_hub = None


def _emit_admin(level: str, category: str, message: str, *, node_id: Optional[str] = None, task_id: Optional[str] = None, details: Optional[dict] = None):
    if admin_hub is not None:
        admin_hub.emit(level, category, message, node_id=node_id, task_id=task_id, details=details)


install_distributed(app, manager, get_user_models=_list_user_models_for_owner, get_node_owner=_get_node_owner, event_cb=_emit_admin)

# Helper functions
def get_db():
    if DB_AVAILABLE:
        db = SessionLocal()
        try:
            return db
        finally:
            pass
    return None

# REST API Endpoints

@app.get("/")
async def root():
    return {
        "service": "ComputeTorrent Orchestrator",
        "version": "1.0.0",
        "status": "running",
        "database": "connected" if DB_AVAILABLE else "mock mode",
        "connected_seeders": len(manager.active_seeders)
    }

@app.get("/api/health")
async def health_check():
    return {
        "status": "healthy",
        "database": DB_AVAILABLE,
        "seeders_online": len(manager.active_seeders),
        "timestamp": datetime.utcnow().isoformat()
    }

@app.get("/api/network/bootstrap")
async def network_bootstrap():
    """Return this local coordinator's libp2p relay address for provider enrollment."""
    url = os.getenv("COMPUTETORRENT_SWARM_URL", "http://127.0.0.1:4001").rstrip("/") + "/peer-info"
    try:
        def read_peer_info():
            with urllib.request.urlopen(url, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        peer_info = await asyncio.to_thread(read_peer_info)
    except Exception as error:
        raise HTTPException(status_code=503, detail="Local libp2p relay is unavailable") from error
    return {"peer_id": peer_info["peer_id"], "multiaddr": peer_info["multiaddr"],
            "protocol": peer_info["protocol"], "relay": peer_info["relay"]}

@app.get("/api/network")
async def network_status():
    """Expose hybrid LAN and WAN overlay connectivity to the authenticated portal."""
    url = os.getenv("COMPUTETORRENT_SWARM_URL", "http://127.0.0.1:4001").rstrip("/") + "/network-status"
    swarm_info = {"status": "unavailable", "connected_peer_count": 0, "connected_peers": []}
    try:
        def read_network_status():
            with urllib.request.urlopen(url, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        swarm_info = await asyncio.to_thread(read_network_status)
    except Exception:
        pass
    stats = manager.get_network_stats()
    lan_state = current_host_lan_state()
    lan_host = lan_state.get("lan_ip")
    return {
        **swarm_info,
        "lan_host": lan_host,
        "lan_interface": lan_state.get("interface"),
        "lan_ip_source": lan_state.get("source"),
        "lan_updated_at": lan_state.get("updated_at"),
        "lan_address": f"ws://{lan_host}:8001/ws/seeder" if lan_host else None,
        "hybrid_mode": "LAN+WAN",
        # Proxy socket addresses and overlay connections don't prove Petals RPC reachability.
        "connectivity_validation": {
            "address_classification": "socket_peer_only",
            "global_inference": "not_validated",
            "automatic_petals_relay_fallback": "opt_in_integrated",
        },
        "total_active_providers": stats["total_active"],
        "lan_providers": stats["lan_providers"],
        "wan_providers": stats["wan_providers"],
    }

@app.get("/api/public/stats")
def public_network_stats():
    """Public aggregate network telemetry. Never exposes private user models, weights, or prompts."""
    online_ids = list(manager.active_seeders.keys())
    total_vram_mib = 0.0
    total_ram_gb = 0.0
    for nid in online_ids:
        prof = manager.seeder_info.get(nid, {}).get("profile") or {}
        total_vram_mib += float(prof.get("VRAM") or 0)
        total_ram_gb += float(prof.get("RAM") or 0)
    total_registered = len(MOCK_SEEDERS)
    if DB_AVAILABLE:
        db = get_db()
        try:
            total_registered = db.query(Seeder).count()
        finally:
            db.close()
    return {
        "online_nodes": len(online_ids),
        "total_nodes": total_registered,
        "total_vram_gb": round(total_vram_mib / 1024, 1),
        "total_ram_gb": round(total_ram_gb, 1),
        "supported_pilot_models": len(DISTRIBUTED_CATALOG),
    }


@app.post("/api/auth/register")
async def register_user(payload: RegisterRequest, request: Request):
    email = payload.email.strip().lower()
    name = payload.name.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 160:
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    if len(name) < 2 or len(name) > 80:
        raise HTTPException(status_code=422, detail="Enter a display name between 2 and 80 characters")
    if len(payload.password) < 8 or len(payload.password) > 128:
        raise HTTPException(status_code=422, detail="Password must be between 8 and 128 characters")
    if payload.role not in VALID_ROLES:
        raise HTTPException(status_code=422, detail="Invalid role selection")
    wait_s = register_quota.take(client_address(request)) or register_total.take("everybody")
    if wait_s:
        raise _too_many(wait_s, "new accounts from this address")
    if await asyncio.to_thread(_lookup_user_by_email, email):
        raise HTTPException(status_code=409, detail="An account with this email already exists")

    user_id = f"usr-{uuid.uuid4().hex[:16]}"
    pw_hash = await asyncio.to_thread(hash_password, payload.password)
    node_token = generate_node_api_token()
    node_token_hash = hash_token(node_token)
    node_token_sealed = seal_node_token(node_token)
    created_at = datetime.utcnow()

    if DB_AVAILABLE:
        def in_database():
            db = get_db()
            try:
                db.add(User(
                    id=user_id,
                    email=email,
                    name=name,
                    password_hash=pw_hash,
                    role=payload.role,
                    avatar_url=None,
                    auth_provider="email",
                    email_verified=False,
                    node_api_token_hash=node_token_hash,
                    node_api_token_sealed=node_token_sealed,
                    created_at=created_at,
                ))
                db.add(CreditLedger(
                    account_id=user_id,
                    entry_type="grant",
                    amount=100,
                    description="Initial workspace credit grant",
                ))
                db.commit()
            except Exception:
                db.rollback()
                raise HTTPException(status_code=503, detail="Could not create account")
            finally:
                db.close()
        await asyncio.to_thread(in_database)
    else:
        MOCK_USERS[user_id] = {
            "id": user_id,
            "email": email,
            "name": name,
            "password_hash": pw_hash,
            "role": payload.role,
            "avatar_url": None,
            "auth_provider": "email",
            "email_verified": False,
            "node_api_token_hash": node_token_hash,
            "node_api_token_sealed": node_token_sealed,
            "created_at": created_at.isoformat(),
        }
        MOCK_CREDIT_LEDGER.append({
            "account_id": user_id,
            "entry_type": "grant",
            "amount": 100,
            "task_id": None,
            "description": "Initial workspace credit grant",
            "created_at": created_at.isoformat(),
        })

    verification_sent = False
    try:
        verify_token = await asyncio.to_thread(_create_auth_token, user_id, "verify_email", ttl_minutes=60 * 24)
        verify_url = f"{_public_web_url(request)}/verify-email?token={verify_token}"
        delivery = await asyncio.to_thread(send_verification_email, email, name, verify_url)
        verification_sent = bool(delivery.get("sent"))
    except Exception as exc:
        print(f"[WARN] Could not dispatch signup verification email: {exc}")

    jwt_token = create_access_token(user_id, email, name, payload.role, pw_hash)
    return {
        "access_token": jwt_token,
        "token_type": "bearer",
        "user": _serialize_user({
            "id": user_id,
            "email": email,
            "name": name,
            "role": payload.role,
            "avatar_url": None,
            "auth_provider": "email",
            "email_verified": False,
            "created_at": created_at.isoformat(),
        }),
        "node_api_token": node_token if payload.role in WORKER_ROLES else None,
        "verification_email_sent": verification_sent,
        "smtp_configured": is_smtp_configured(),
    }


def _store_stronger_hash(user_id: str, password: str) -> str:
    """Hash the password again with today's work factor, now that we have seen it."""
    stronger = hash_password(password)
    if DB_AVAILABLE:
        with SessionLocal() as db:
            db.query(User).filter(User.id == user_id).update({"password_hash": stronger})
            db.commit()
    elif user_id in MOCK_USERS:
        MOCK_USERS[user_id]["password_hash"] = stronger
    return stronger


@app.post("/api/auth/logout")
def logout_user(request: Request):
    """End this session at the coordinator too. Other devices stay signed in."""
    _current_principal(request)
    token = extract_bearer_token(request.headers.get("authorization"))
    revoke_token(decode_access_token(token) or decode_admin_token(token))
    return {"status": "ok"}


@app.post("/api/auth/login")
async def login_user(payload: LoginRequest, request: Request):
    email = payload.email.strip().lower()[:160]
    address = client_address(request)
    wait_s = login_guard.retry_after(email, address)
    if wait_s:
        raise HTTPException(status_code=429, detail=f"Too many failed sign-in attempts. Try again in {math.ceil(wait_s / 60)} minute(s).",
                            headers={"Retry-After": str(wait_s)})
    user = await asyncio.to_thread(_lookup_user_by_email, email)
    if not await asyncio.to_thread(verify_login, payload.password[:1024], user.get("password_hash") if user else None):
        login_guard.fail(email, address)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    login_guard.succeed(email, address)
    if needs_rehash(user["password_hash"]):
        user = {**user, "password_hash": await asyncio.to_thread(_store_stronger_hash, user["id"], payload.password[:1024])}
    jwt_token = create_access_token(user["id"], user["email"], user["name"], user["role"], user["password_hash"])
    node_token = unseal_node_token(user.get("node_api_token_sealed", "")) if user["role"] in WORKER_ROLES else None
    return {
        "access_token": jwt_token,
        "token_type": "bearer",
        "user": _serialize_user(user),
        "node_api_token": node_token,
    }


class UpdateProfileRequest(BaseModel):
    name: Optional[str] = None
    avatar_url: Optional[str] = None
    role: Optional[Literal["requester", "worker", "full_node"]] = None


class ChangePasswordRequest(BaseModel):
    current_password: Optional[str] = None
    new_password: str


class ForgotPasswordRequest(BaseModel):
    email: str
    origin: Optional[str] = None


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class VerifyEmailRequest(BaseModel):
    token: str


class SendVerificationRequest(BaseModel):
    origin: Optional[str] = None


@app.get("/api/auth/me")
def auth_me(request: Request):
    principal = _current_principal(request)
    if principal.is_operator:
        return {
            "user": {
                "id": principal.user_id,
                "email": principal.email,
                "name": principal.name,
                "role": "operator",
                "role_label": ROLE_LABELS["operator"],
                "avatar_url": None,
                "auth_provider": "operator",
                "email_verified": True,
            },
            "node_api_token": SEEDER_ENROLLMENT_TOKEN or None,
            "smtp_configured": is_smtp_configured(),
        }
    user = _lookup_user_by_id(principal.user_id)
    if not user:
        raise HTTPException(status_code=401, detail="User account no longer exists")
    node_token = unseal_node_token(user.get("node_api_token_sealed", "")) if user["role"] in WORKER_ROLES else None
    return {
        "user": _serialize_user(user),
        "node_api_token": node_token,
        "smtp_configured": is_smtp_configured(),
    }


@app.post("/api/auth/send-verification")
async def send_verification(request: Request, payload: Optional[SendVerificationRequest] = None):
    principal = _current_principal(request)
    if principal.is_operator:
        return {"status": "ok", "message": "Operator account is already verified.", "sent": False}
    user = await asyncio.to_thread(_lookup_user_by_id, principal.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    if user.get("email_verified"):
        return {"status": "ok", "message": "Your email address is already verified.", "sent": False}

    rl_key = f"verify:{user['id']}"
    now_ts = time.monotonic()
    last_sent = _EMAIL_RATE_LIMITS.get(rl_key, 0.0)
    if now_ts - last_sent < 45.0:
        wait_s = int(45 - (now_ts - last_sent)) + 1
        raise HTTPException(status_code=429, detail=f"Please wait {wait_s}s before requesting another verification email.")
    _EMAIL_RATE_LIMITS[rl_key] = now_ts

    token = await asyncio.to_thread(_create_auth_token, user["id"], "verify_email", ttl_minutes=60 * 24)
    origin = payload.origin if payload else None
    verify_url = f"{_public_web_url(request, origin)}/verify-email?token={token}"
    delivery = await asyncio.to_thread(send_verification_email, user["email"], user["name"], verify_url)

    if delivery["sent"]:
        return {
            "status": "ok",
            "sent": True,
            "smtp_configured": True,
            "message": f"Verification email sent to {user['email']}. Check your inbox or spam folder.",
        }
    if delivery["mode"] == "disabled":
        return {
            "status": "ok",
            "sent": False,
            "smtp_configured": False,
            "message": "SMTP is not configured on the coordinator yet. Add SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, and SMTP_FROM in .env to deliver emails.",
        }
    raise HTTPException(status_code=502, detail=f"SMTP delivery failed: {delivery.get('error') or 'unknown error'}")


@app.post("/api/auth/verify-email")
def verify_email(payload: VerifyEmailRequest):
    user_id = _consume_auth_token(payload.token, "verify_email")
    if not user_id:
        raise HTTPException(status_code=400, detail="Verification link is invalid or has expired. Request a new one from your Profile page.")
    if DB_AVAILABLE:
        db = get_db()
        try:
            row = db.query(User).filter(User.id == user_id).first()
            if not row:
                raise HTTPException(status_code=404, detail="Account not found")
            row.email_verified = True
            db.commit()
        finally:
            db.close()
    elif user_id in MOCK_USERS:
        MOCK_USERS[user_id]["email_verified"] = True
    return {"status": "ok", "message": "Email address verified successfully."}


@app.post("/api/auth/forgot-password")
def forgot_password(payload: ForgotPasswordRequest, request: Request, background: BackgroundTasks):
    email = payload.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 160:
        raise HTTPException(status_code=422, detail="Enter a valid email address")

    rl_key = f"reset:{email}"
    now_ts = time.monotonic()
    last_sent = _EMAIL_RATE_LIMITS.get(rl_key, 0.0)
    if now_ts - last_sent < 45.0:
        wait_s = int(45 - (now_ts - last_sent)) + 1
        raise HTTPException(status_code=429, detail=f"Please wait {wait_s}s before requesting another password reset email.")
    _EMAIL_RATE_LIMITS[rl_key] = now_ts

    smtp_ready = is_smtp_configured()
    user = _lookup_user_by_email(email)
    if user:
        token = _create_auth_token(user["id"], "reset_password", ttl_minutes=30)
        reset_url = f"{_public_web_url(request, payload.origin)}/reset-password?token={token}"
        # Sent after the response. Waiting for it, or reporting its errors, would show
        # which emails have an account. mailer.py logs delivery errors.
        background.add_task(send_password_reset_email, user["email"], user["name"], reset_url)

    if not smtp_ready:
        return {
            "status": "ok",
            "smtp_configured": False,
            "message": "SMTP email delivery is not configured on this server yet. Ask the administrator to set SMTP_HOST, SMTP_USER, SMTP_PASS, and SMTP_FROM in .env (for local development, COMPUTETORRENT_LOG_AUTH_LINKS=true writes the links to the coordinator log).",
        }
    return {
        "status": "ok",
        "smtp_configured": True,
        "message": "If an account exists for that email, a password reset link has been sent. Please check your inbox and spam folder.",
    }


@app.post("/api/auth/reset-password")
async def reset_password(payload: ResetPasswordRequest):
    if len(payload.new_password) < 8 or len(payload.new_password) > 128:
        raise HTTPException(status_code=422, detail="New password must be between 8 and 128 characters")
    user_id = await asyncio.to_thread(_consume_auth_token, payload.token, "reset_password")
    if not user_id:
        raise HTTPException(status_code=400, detail="Password reset link is invalid or has expired. Please request a new reset link.")
    new_hash = await asyncio.to_thread(hash_password, payload.new_password)
    if DB_AVAILABLE:
        def in_database():
            db = get_db()
            try:
                row = db.query(User).filter(User.id == user_id).first()
                if not row:
                    raise HTTPException(status_code=404, detail="Account not found")
                row.password_hash = new_hash
                row.email_verified = True
                db.commit()
            finally:
                db.close()
        await asyncio.to_thread(in_database)
    elif user_id in MOCK_USERS:
        MOCK_USERS[user_id]["password_hash"] = new_hash
        MOCK_USERS[user_id]["email_verified"] = True
    return {"status": "ok", "message": "Password reset successfully. You can now sign in with your new password."}


@app.post("/api/auth/avatar")
async def upload_avatar(request: Request, file: UploadFile = File(...)):
    principal = _current_principal(request)
    if principal.is_operator:
        raise HTTPException(status_code=403, detail="Operator avatar cannot be changed here")
    user = await asyncio.to_thread(_lookup_user_by_id, principal.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")

    chunks = []
    total = 0
    while True:
        chunk = await file.read(256 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > _AVATAR_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Avatar image must be 3 MB or smaller")
        chunks.append(chunk)
    raw = b"".join(chunks)
    detected = _detect_avatar_image(raw)
    if not detected:
        raise HTTPException(status_code=422, detail="Unsupported image format. Upload a PNG, JPEG, WebP, or GIF image.")
    ext, _ = detected

    USER_AVATARS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{_avatar_owner_prefix(principal.user_id)}{uuid.uuid4().hex[:12]}{ext}"
    dest = (USER_AVATARS_DIR / filename).resolve()
    if USER_AVATARS_DIR not in dest.parents:
        raise HTTPException(status_code=422, detail="Invalid avatar path")
    dest.write_bytes(raw)

    old_avatar = user.get("avatar_url")
    new_avatar_url = f"/api/avatars/{filename}"

    if DB_AVAILABLE:
        def in_database():
            db = get_db()
            try:
                row = db.query(User).filter(User.id == principal.user_id).first()
                if not row:
                    dest.unlink(missing_ok=True)
                    raise HTTPException(status_code=404, detail="Account not found")
                row.avatar_url = new_avatar_url
                db.commit()
            except HTTPException:
                raise
            except Exception:
                db.rollback()
                dest.unlink(missing_ok=True)
                raise HTTPException(status_code=503, detail="Could not save avatar")
            finally:
                db.close()
        await asyncio.to_thread(in_database)
    elif principal.user_id in MOCK_USERS:
        MOCK_USERS[principal.user_id]["avatar_url"] = new_avatar_url

    if old_avatar and old_avatar != new_avatar_url:
        _delete_local_avatar_file(old_avatar, principal.user_id)

    updated = {**user, "avatar_url": new_avatar_url}
    jwt_token = create_access_token(updated["id"], updated["email"], updated["name"], updated["role"], updated["password_hash"])
    node_token = unseal_node_token(updated.get("node_api_token_sealed", "")) if updated["role"] in WORKER_ROLES else None
    return {
        "access_token": jwt_token,
        "token_type": "bearer",
        "avatar_url": new_avatar_url,
        "user": _serialize_user(updated),
        "node_api_token": node_token,
    }


@app.delete("/api/auth/avatar")
def delete_avatar(request: Request):
    principal = _current_principal(request)
    if principal.is_operator:
        raise HTTPException(status_code=403, detail="Operator avatar cannot be changed here")
    user = _lookup_user_by_id(principal.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")

    old_avatar = user.get("avatar_url")
    if DB_AVAILABLE:
        db = get_db()
        try:
            row = db.query(User).filter(User.id == principal.user_id).first()
            if row:
                row.avatar_url = None
                db.commit()
        finally:
            db.close()
    elif principal.user_id in MOCK_USERS:
        MOCK_USERS[principal.user_id]["avatar_url"] = None

    _delete_local_avatar_file(old_avatar, principal.user_id)
    updated = {**user, "avatar_url": None}
    jwt_token = create_access_token(updated["id"], updated["email"], updated["name"], updated["role"], updated["password_hash"])
    node_token = unseal_node_token(updated.get("node_api_token_sealed", "")) if updated["role"] in WORKER_ROLES else None
    return {
        "access_token": jwt_token,
        "token_type": "bearer",
        "user": _serialize_user(updated),
        "node_api_token": node_token,
    }


@app.get("/api/avatars/{filename}")
def serve_avatar(filename: str):
    if not _SAFE_AVATAR_FILE_RE.fullmatch(filename):
        raise HTTPException(status_code=404, detail="Avatar not found")
    target = (USER_AVATARS_DIR / filename).resolve()
    if USER_AVATARS_DIR not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Avatar not found")
    media_type = _AVATAR_MIME_BY_EXT.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(
        str(target),
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.patch("/api/auth/profile")
def update_profile(payload: UpdateProfileRequest, request: Request):
    principal = _current_principal(request)
    if principal.is_operator:
        raise HTTPException(status_code=403, detail="Operator profile cannot be edited here")
    user = _lookup_user_by_id(principal.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")

    new_name = user["name"]
    if payload.name is not None:
        cleaned_name = payload.name.strip()
        if len(cleaned_name) < 2 or len(cleaned_name) > 80:
            raise HTTPException(status_code=422, detail="Display name must be between 2 and 80 characters")
        new_name = cleaned_name

    new_avatar = user.get("avatar_url")
    if payload.avatar_url is not None:
        raw_avatar = payload.avatar_url.strip()
        if not raw_avatar:
            new_avatar = None
        else:
            sanitized = _sanitize_avatar_url(raw_avatar)
            if not sanitized:
                raise HTTPException(status_code=422, detail="Avatar URL must be a valid https:// image link (max 512 chars)")
            uploaded_file = sanitized[len("/api/avatars/"):] if sanitized.startswith("/api/avatars/") else None
            if uploaded_file and not uploaded_file.startswith(_avatar_owner_prefix(principal.user_id)):
                raise HTTPException(status_code=422, detail="Upload your own image to use it as your avatar")
            new_avatar = sanitized

    new_role = user["role"]
    if payload.role is not None:
        if payload.role not in VALID_ROLES:
            raise HTTPException(status_code=422, detail="Invalid role selection")
        new_role = payload.role

    if DB_AVAILABLE:
        db = get_db()
        try:
            row = db.query(User).filter(User.id == principal.user_id).first()
            if not row:
                raise HTTPException(status_code=404, detail="Account not found")
            row.name = new_name
            row.avatar_url = new_avatar
            row.role = new_role
            db.commit()
        except HTTPException:
            raise
        except Exception:
            db.rollback()
            raise HTTPException(status_code=503, detail="Could not update profile")
        finally:
            db.close()
    elif principal.user_id in MOCK_USERS:
        MOCK_USERS[principal.user_id]["name"] = new_name
        MOCK_USERS[principal.user_id]["avatar_url"] = new_avatar
        MOCK_USERS[principal.user_id]["role"] = new_role

    old_avatar = user.get("avatar_url")
    if old_avatar and old_avatar != new_avatar:
        _delete_local_avatar_file(old_avatar, principal.user_id)

    updated = {
        **user,
        "name": new_name,
        "avatar_url": new_avatar,
        "role": new_role,
    }
    jwt_token = create_access_token(updated["id"], updated["email"], updated["name"], updated["role"], updated["password_hash"])
    node_token = unseal_node_token(updated.get("node_api_token_sealed", "")) if updated["role"] in WORKER_ROLES else None
    return {
        "access_token": jwt_token,
        "token_type": "bearer",
        "user": _serialize_user(updated),
        "node_api_token": node_token,
    }


@app.post("/api/auth/change-password")
async def change_password(payload: ChangePasswordRequest, request: Request):
    principal = _current_principal(request)
    if principal.is_operator:
        raise HTTPException(status_code=403, detail="Operator password is managed via environment variables")
    if len(payload.new_password) < 8 or len(payload.new_password) > 128:
        raise HTTPException(status_code=422, detail="New password must be between 8 and 128 characters")
    user = await asyncio.to_thread(_lookup_user_by_id, principal.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")

    guard_key = f"password:{user['id']}"
    address = client_address(request)
    wait_s = login_guard.retry_after(guard_key, address)
    if wait_s:
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.", headers={"Retry-After": str(wait_s)})

    is_google = (user.get("auth_provider") or "email") == "google"
    if not is_google:
        if not payload.current_password or not await asyncio.to_thread(verify_password, payload.current_password, user.get("password_hash", "")):
            login_guard.fail(guard_key, address)
            raise HTTPException(status_code=401, detail="Current password is incorrect")
    elif payload.current_password:
        if not await asyncio.to_thread(verify_password, payload.current_password, user.get("password_hash", "")):
            login_guard.fail(guard_key, address)
            raise HTTPException(status_code=401, detail="Current password is incorrect")

    new_hash = await asyncio.to_thread(hash_password, payload.new_password)
    if DB_AVAILABLE:
        def in_database():
            db = get_db()
            try:
                row = db.query(User).filter(User.id == principal.user_id).first()
                if not row:
                    raise HTTPException(status_code=404, detail="Account not found")
                row.password_hash = new_hash
                db.commit()
            except HTTPException:
                raise
            except Exception:
                db.rollback()
                raise HTTPException(status_code=503, detail="Could not update password")
            finally:
                db.close()
        await asyncio.to_thread(in_database)
    elif principal.user_id in MOCK_USERS:
        MOCK_USERS[principal.user_id]["password_hash"] = new_hash

    # Every older session has just ended. This token keeps the current one signed in.
    return {
        "status": "ok",
        "message": "Password updated successfully. Other devices have been signed out.",
        "access_token": create_access_token(user["id"], user["email"], user["name"], user["role"], new_hash),
        "token_type": "bearer",
        "user": _serialize_user(user),
    }


@app.post("/api/auth/rotate-node-token")
def rotate_node_token(request: Request):
    principal = _current_principal(request)
    if principal.is_operator or principal.role not in WORKER_ROLES:
        raise HTTPException(status_code=403, detail="Worker Node or Full Node role required")
    new_token = generate_node_api_token()
    new_hash = hash_token(new_token)
    new_sealed = seal_node_token(new_token)
    if DB_AVAILABLE:
        db = get_db()
        try:
            u = db.query(User).filter(User.id == principal.user_id).first()
            if not u:
                raise HTTPException(status_code=404, detail="Account not found")
            u.node_api_token_hash = new_hash
            u.node_api_token_sealed = new_sealed
            db.commit()
        finally:
            db.close()
    elif principal.user_id in MOCK_USERS:
        MOCK_USERS[principal.user_id]["node_api_token_hash"] = new_hash
        MOCK_USERS[principal.user_id]["node_api_token_sealed"] = new_sealed
    return {"node_api_token": new_token}


def _safe_model_filename(filename: Optional[str]) -> Optional[str]:
    if not filename:
        return None
    base = Path(filename).name
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", base):
        raise HTTPException(status_code=422, detail="Model filename may contain only letters, numbers, dot, underscore, and dash")
    return base


def _serialize_user_model(m: dict) -> dict:
    return {
        "id": m["id"],
        "owner_user_id": m["owner_user_id"],
        "name": m["name"],
        "label": m["name"],
        "model_type": m["model_type"],
        "source_identifier": m.get("source_identifier"),
        "file_name": m.get("file_name"),
        "file_size_bytes": m.get("file_size_bytes"),
        "sha256": m.get("sha256"),
        "config": m.get("config") or {},
        "created_at": m.get("created_at"),
        "updated_at": m.get("updated_at"),
    }


@app.get("/api/models")
def list_models(request: Request):
    principal = _current_principal(request)
    if principal.is_operator:
        return []
    return [_serialize_user_model(m) for m in _list_user_models_for_owner(principal.user_id)]


MAX_MODEL_BYTES = 512 * 1024 * 1024
MAX_USER_MODELS_BYTES = int(float(os.getenv("COMPUTETORRENT_USER_MODEL_QUOTA_GB", "2")) * 1024 ** 3)
app.add_middleware(BodyLimit, default=1024 ** 2, paths={
    "/api/models": MAX_MODEL_BYTES + 1024 ** 2, "/api/auth/avatar": _AVATAR_MAX_BYTES + 64 * 1024})


def _model_number(source, field: str, default: int) -> int:
    try:
        return int(source.get(field) or default)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(status_code=422, detail=f"{field} must be a whole number")


def _folder_bytes(folder: Path) -> int:
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file()) if folder.is_dir() else 0


def _check_model_upload_size(request: Request, user_folder: Path) -> None:
    """Refuse an upload before its body is read and spooled to disk."""
    length = request.headers.get("content-length", "")
    if not length.isdigit():
        raise HTTPException(status_code=411, detail="The upload must state its size")
    if int(length) > MAX_MODEL_BYTES + 1024 * 1024:
        raise HTTPException(status_code=413, detail="Uploaded model artifact exceeds 512 MB limit")
    if _folder_bytes(user_folder) + int(length) > MAX_USER_MODELS_BYTES + 1024 * 1024:
        raise HTTPException(status_code=413, detail="Your model storage is full. Delete a model first.")


@app.post("/api/models", status_code=201)
async def create_user_model(request: Request):
    model_id = f"mdl-{uuid.uuid4().hex[:12]}"
    saved = False
    try:
        model = await _create_user_model(request, model_id)
        saved = True
        return model
    finally:
        if not saved:
            # A refused, failed or interrupted upload leaves no file behind.
            for folder in USER_MODELS_DIR.glob(f"*/{model_id}"):
                shutil.rmtree(folder, ignore_errors=True)


async def _create_user_model(request: Request, model_id: str):
    principal = _current_principal(request)
    if principal.role not in REQUESTER_ROLES:
        raise HTTPException(status_code=403, detail="Model Requester or Full Node role required to upload models")

    content_type = request.headers.get("content-type", "")
    file_name = None
    file_path_str = None
    file_size = None
    sha256_hex = None

    if "multipart/form-data" in content_type:
        user_folder = USER_MODELS_DIR / principal.user_id
        await asyncio.to_thread(_check_model_upload_size, request, user_folder)
        form = await request.form()
        name = str(form.get("name") or "").strip()
        model_type = str(form.get("model_type") or "petals_hf").strip()
        source_identifier = str(form.get("source_identifier") or "").strip() or None
        raw_config = form.get("config")
        if raw_config and isinstance(raw_config, str):
            try:
                config = json.loads(raw_config)
            except Exception:
                raise HTTPException(status_code=422, detail="config must be valid JSON")
        else:
            config = {
                "layers": _model_number(form, "layers", 24),
                "hidden_size": _model_number(form, "hidden_size", 1024),
                "max_new_tokens": _model_number(form, "max_new_tokens", 64),
                "min_peers": _model_number(form, "min_peers", 1),
                "max_peers": _model_number(form, "max_peers", 4),
                "quantization": str(form.get("quantization") or "Q4_K_M"),
                "description": str(form.get("description") or "").strip()[:400],
            }
        uploaded = form.get("file")
        if uploaded is not None and hasattr(uploaded, "read"):
            safe_name = _safe_model_filename(getattr(uploaded, "filename", None))
            if safe_name:
                dest_dir = (USER_MODELS_DIR / principal.user_id / model_id).resolve()
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_file = (dest_dir / safe_name).resolve()
                if dest_dir not in dest_file.parents:
                    raise HTTPException(status_code=422, detail="Invalid filename")
                hasher = hashlib.sha256()
                size_total = 0
                with dest_file.open("wb") as handle:
                    while True:
                        chunk = await uploaded.read(1024 * 1024)
                        if not chunk:
                            break
                        size_total += len(chunk)
                        if size_total > MAX_MODEL_BYTES:
                            raise HTTPException(status_code=413, detail="Uploaded model artifact exceeds 512 MB limit")
                        hasher.update(chunk)
                        handle.write(chunk)
                if (await asyncio.to_thread(_folder_bytes, user_folder)) > MAX_USER_MODELS_BYTES:  # Counts parallel uploads too.
                    raise HTTPException(status_code=413, detail="Your model storage is full. Delete a model first.")
                file_name = safe_name
                file_path_str = str(dest_file)
                file_size = size_total
                sha256_hex = hasher.hexdigest()
                if not source_identifier:
                    source_identifier = safe_name
    else:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload")
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail="Payload must be a JSON object")
        name = str(body.get("name") or "").strip()
        model_type = str(body.get("model_type") or "petals_hf").strip()
        source_identifier = str(body.get("source_identifier") or "").strip() or None
        config = body.get("config") if isinstance(body.get("config"), dict) else {}
        if not config:
            config = {
                "layers": _model_number(body, "layers", 24),
                "hidden_size": _model_number(body, "hidden_size", 1024),
                "max_new_tokens": _model_number(body, "max_new_tokens", 64),
                "min_peers": _model_number(body, "min_peers", 1),
                "max_peers": _model_number(body, "max_peers", 4),
                "quantization": str(body.get("quantization") or "float32"),
                "description": str(body.get("description") or "").strip()[:400],
            }

    if not name or len(name) > 100:
        raise HTTPException(status_code=422, detail="Model name must be between 1 and 100 characters")
    if model_type not in {"petals_hf", "custom"}:
        raise HTTPException(status_code=422, detail="model_type must be petals_hf or custom")
    if not source_identifier and not file_name:
        raise HTTPException(status_code=422, detail="Provide a model file upload or source identifier")

    now = datetime.utcnow()
    record = {
        "id": model_id,
        "owner_user_id": principal.user_id,
        "name": name,
        "model_type": model_type,
        "source_identifier": source_identifier,
        "file_name": file_name,
        "file_path": file_path_str,
        "file_size_bytes": file_size,
        "sha256": sha256_hex,
        "config": config,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }

    if DB_AVAILABLE:
        def in_database():
            db = get_db()
            try:
                db.add(UserModel(
                    id=model_id,
                    owner_user_id=principal.user_id,
                    name=name,
                    model_type=model_type,
                    source_identifier=source_identifier,
                    file_name=file_name,
                    file_path=file_path_str,
                    file_size_bytes=file_size,
                    sha256=sha256_hex,
                    config=config,
                    created_at=now,
                    updated_at=now,
                ))
                db.commit()
            except Exception:
                db.rollback()
                raise HTTPException(status_code=503, detail="Could not save private model")
            finally:
                db.close()
        await asyncio.to_thread(in_database)
    else:
        MOCK_USER_MODELS[model_id] = record

    return _serialize_user_model(record)


@app.get("/api/models/{model_id}")
def get_user_model(model_id: str, request: Request):
    principal = _current_principal(request)
    if DB_AVAILABLE:
        db = get_db()
        try:
            row = db.query(UserModel).filter(UserModel.id == model_id, UserModel.owner_user_id == principal.user_id).first()
            if not row:
                raise HTTPException(status_code=404, detail="Model not found")
            return _serialize_user_model({
                "id": row.id, "owner_user_id": row.owner_user_id, "name": row.name,
                "model_type": row.model_type, "source_identifier": row.source_identifier,
                "file_name": row.file_name, "file_size_bytes": row.file_size_bytes,
                "sha256": row.sha256, "config": row.config or {},
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            })
        finally:
            db.close()
    row = MOCK_USER_MODELS.get(model_id)
    if not row or row["owner_user_id"] != principal.user_id:
        raise HTTPException(status_code=404, detail="Model not found")
    return _serialize_user_model(row)


@app.patch("/api/models/{model_id}")
async def update_user_model(model_id: str, request: Request):
    principal = _current_principal(request)
    if principal.role not in REQUESTER_ROLES:
        raise HTTPException(status_code=403, detail="Model Requester or Full Node role required")
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Payload must be a JSON object")
    now = datetime.utcnow()

    if DB_AVAILABLE:
        def in_database():
            db = get_db()
            try:
                row = db.query(UserModel).filter(UserModel.id == model_id, UserModel.owner_user_id == principal.user_id).first()
                if not row:
                    raise HTTPException(status_code=404, detail="Model not found")
                if isinstance(body.get("name"), str) and body["name"].strip():
                    row.name = body["name"].strip()[:100]
                if isinstance(body.get("source_identifier"), str) and body["source_identifier"].strip():
                    row.source_identifier = body["source_identifier"].strip()[:200]
                if isinstance(body.get("config"), dict):
                    merged = dict(row.config or {})
                    merged.update(body["config"])
                    row.config = merged
                row.updated_at = now
                db.commit()
                db.refresh(row)
                return _serialize_user_model({
                    "id": row.id, "owner_user_id": row.owner_user_id, "name": row.name,
                    "model_type": row.model_type, "source_identifier": row.source_identifier,
                    "file_name": row.file_name, "file_size_bytes": row.file_size_bytes,
                    "sha256": row.sha256, "config": row.config or {},
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                })
            finally:
                db.close()
            return CONTINUE
        outcome = await asyncio.to_thread(in_database)
        if outcome is not CONTINUE:
            return outcome

    row = MOCK_USER_MODELS.get(model_id)
    if not row or row["owner_user_id"] != principal.user_id:
        raise HTTPException(status_code=404, detail="Model not found")
    if isinstance(body.get("name"), str) and body["name"].strip():
        row["name"] = body["name"].strip()[:100]
    if isinstance(body.get("source_identifier"), str) and body["source_identifier"].strip():
        row["source_identifier"] = body["source_identifier"].strip()[:200]
    if isinstance(body.get("config"), dict):
        row["config"] = {**(row.get("config") or {}), **body["config"]}
    row["updated_at"] = now.isoformat()
    return _serialize_user_model(row)


@app.delete("/api/models/{model_id}")
def delete_user_model(model_id: str, request: Request):
    principal = _current_principal(request)
    if principal.role not in REQUESTER_ROLES:
        raise HTTPException(status_code=403, detail="Model Requester or Full Node role required")
    file_to_remove = None
    if DB_AVAILABLE:
        db = get_db()
        try:
            row = db.query(UserModel).filter(UserModel.id == model_id, UserModel.owner_user_id == principal.user_id).first()
            if not row:
                raise HTTPException(status_code=404, detail="Model not found")
            file_to_remove = row.file_path
            db.delete(row)
            db.commit()
        finally:
            db.close()
    else:
        row = MOCK_USER_MODELS.get(model_id)
        if not row or row["owner_user_id"] != principal.user_id:
            raise HTTPException(status_code=404, detail="Model not found")
        file_to_remove = row.get("file_path")
        del MOCK_USER_MODELS[model_id]

    if file_to_remove:
        try:
            p = Path(file_to_remove).resolve()
            if USER_MODELS_DIR in p.parents and p.exists():
                p.unlink(missing_ok=True)
                if p.parent.exists() and not any(p.parent.iterdir()):
                    p.parent.rmdir()
        except OSError:
            pass
    return {"id": model_id, "deleted": True}

@app.get("/api/coordinator/enrollment-code")
def get_enrollment_code(request: Request):
    if not valid_api_token(request.headers.get("authorization")):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return {"enrollment_token": SEEDER_ENROLLMENT_TOKEN}

def _count_nodes(owner_user_id: str) -> int:
    if DB_AVAILABLE:
        with SessionLocal() as db:
            return db.query(Seeder).filter(Seeder.owner_user_id == owner_user_id, Seeder.status != "revoked").count()
    return sum(s.get("owner_user_id") == owner_user_id and s.get("status") != "revoked" for s in MOCK_SEEDERS.values())


@app.post("/api/seeders/enroll")
def enroll_seeder(enrollment: SeederEnrollment, request: Request):
    supplied = request.headers.get("x-enrollment-token", "").strip()
    if not supplied:
        supplied = extract_bearer_token(request.headers.get("authorization"))
    is_valid = False
    owner_user_id = None
    if SEEDER_ENROLLMENT_TOKEN and supplied and hmac.compare_digest(supplied, SEEDER_ENROLLMENT_TOKEN):
        is_valid = True
    elif supplied:
        owner = _lookup_user_by_node_token(supplied)
        if owner and owner["role"] in WORKER_ROLES:
            is_valid = True
            owner_user_id = owner["id"]

    if not is_valid:
        raise HTTPException(status_code=401, detail="Invalid or disabled provider enrollment code")
    if owner_user_id:
        wait_s = enroll_quota.take(client_address(request), owner_user_id)
        if wait_s:
            raise _too_many(wait_s, "new providers")
        if MAX_NODES_PER_USER and _count_nodes(owner_user_id) >= MAX_NODES_PER_USER:
            raise HTTPException(status_code=409, detail=f"An account can have {MAX_NODES_PER_USER} providers. Revoke one first.")
    node_id = f"seeder-{secrets.token_hex(12)}"
    node_token = secrets.token_urlsafe(36)
    token_hash = hashlib.sha256(node_token.encode("utf-8")).hexdigest()
    if DB_AVAILABLE:
        db = get_db()
        try:
            db.add(Seeder(node_id=node_id, owner_user_id=owner_user_id, tier=enrollment.tier,
                          profile=enrollment.profile, status="offline", last_heartbeat=datetime.utcnow()))
            db.add(SeederCredential(node_id=node_id, token_hash=token_hash))
            db.commit()
        except Exception:
            db.rollback()
            raise HTTPException(status_code=503, detail="Could not provision this provider")
        finally:
            db.close()
    else:
        MOCK_SEEDERS[node_id] = {"node_id": node_id, "owner_user_id": owner_user_id, "tier": enrollment.tier,
                                 "profile": enrollment.profile, "status": "offline", "tasks_completed": 0, "credits_earned": 0.0}
        MOCK_SEEDER_CREDENTIALS[node_id] = token_hash
    return {"node_id": node_id, "access_token": node_token, "owner_user_id": owner_user_id}

_credit_lock = threading.Lock()


@contextmanager
def _locked_credits(db, account_id: str):
    """Nobody else may read or change this balance until the transaction ends.

    The lock in PostgreSQL covers several coordinators; the other one SQLite and threads.
    """
    with _credit_lock:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:account))"), {"account": "credits:" + account_id})
        yield


def _balance(db, account_id: str) -> Optional[float]:
    """None for an account without any entry."""
    return db.query(func.sum(CreditLedger.amount)).filter(CreditLedger.account_id == account_id).scalar()


def sanitize_provider_profile(prof: dict | None) -> dict:
    if not isinstance(prof, dict):
        return prof or {}
    clean_prof = dict(prof)
    cpu = clean_prof.get("cpu_model")
    if cpu and ("Family 6 Model 78" in str(cpu) or str(cpu).strip() == "Intel64 Family 6 Model 78 Stepping 3, GenuineIntel"):
        clean_prof["cpu_model"] = "Intel(R) Core(TM) i5-6300U CPU @ 2.40GHz"
    return clean_prof

@app.get("/api/seeders")
def list_seeders(request: Request):
    '''List registered seeders with sanitized shared hardware & latency telemetry (zero private model/prompt leaks).'''
    uid = _current_principal(request).user_id
    if DB_AVAILABLE:
        db = get_db()
        try:
            seeders = db.query(Seeder).all()
            return [
                {
                    "node_id": s.node_id,
                    "tier": s.tier,
                    "status": s.status,
                    "state": manager.seeder_info.get(s.node_id, {}).get("state", "offline") if s.node_id in manager.active_seeders else "offline",
                    "profile": sanitize_shared_profile(sanitize_provider_profile(manager.seeder_info.get(s.node_id, {}).get("profile", s.profile or {}))),
                    "tasks_completed": s.tasks_completed,
                    "credits_earned": s.credits_earned,
                    "last_heartbeat": s.last_heartbeat.isoformat(),
                    "control_age_seconds": manager.control_age(s.node_id),
                    "latency_ms": manager.seeder_info.get(s.node_id, {}).get("latency_ms", s.latency_ms),
                    "network_mode": manager.seeder_info.get(s.node_id, {}).get("network_mode"),
                    "owner_is_self": bool(uid and s.owner_user_id == uid),
                }
                for s in seeders
            ]
        finally:
            db.close()
    else:
        return [
            {
                "node_id": node_id,
                "tier": row.get("tier"),
                "status": row.get("status"),
                "state": manager.seeder_info.get(node_id, {}).get("state", "offline") if node_id in manager.active_seeders else "offline",
                "profile": sanitize_shared_profile(sanitize_provider_profile(manager.seeder_info.get(node_id, {}).get("profile", row.get("profile") or {}))),
                "tasks_completed": row.get("tasks_completed", 0),
                "credits_earned": row.get("credits_earned", 0.0),
                "last_heartbeat": row.get("last_heartbeat"),
                "control_age_seconds": manager.control_age(node_id),
                "latency_ms": manager.seeder_info.get(node_id, {}).get("latency_ms", row.get("latency_ms")),
                "network_mode": manager.seeder_info.get(node_id, {}).get("network_mode"),
                "owner_is_self": bool(uid and row.get("owner_user_id") == uid),
            }
            for node_id, row in MOCK_SEEDERS.items()
        ]

@app.delete("/api/seeders/{node_id}/credential")
async def revoke_seeder(node_id: str, request: Request):
    principal = _current_principal(request)
    if DB_AVAILABLE:
        def in_database():
            db = get_db()
            try:
                seeder = db.query(Seeder).filter(Seeder.node_id == node_id).first()
                credential = db.query(SeederCredential).filter(SeederCredential.node_id == node_id).first()
                if not seeder or not credential:
                    raise HTTPException(status_code=404, detail="Provider credential not found")
                if not principal.is_operator and seeder.owner_user_id != principal.user_id:
                    raise HTTPException(status_code=403, detail="Only the node owner or operator can revoke this credential")
                seeder.status = "revoked"
                db.delete(credential)
                db.commit()
            finally:
                db.close()
        await asyncio.to_thread(in_database)
    else:
        if node_id not in MOCK_SEEDERS or node_id not in MOCK_SEEDER_CREDENTIALS:
            raise HTTPException(status_code=404, detail="Provider credential not found")
        if not principal.is_operator and MOCK_SEEDERS[node_id].get("owner_user_id") != principal.user_id:
            raise HTTPException(status_code=403, detail="Only the node owner or operator can revoke this credential")
        MOCK_SEEDER_CREDENTIALS.pop(node_id, None)
        MOCK_SEEDERS[node_id]["status"] = "revoked"
    connection = manager.active_seeders.get(node_id)
    if connection:
        await connection.close(code=1008, reason="Provider credential revoked by owner")
    return {"node_id": node_id, "status": "revoked"}

@app.get("/api/stats")
def get_stats(request: Request):
    '''Get tenant-scoped distributed job statistics and shared seeder availability'''
    principal = _current_principal(request)
    dist_ctrl = getattr(app.state, "distributed_controls", None)
    jobs = dist_ctrl["store"].summaries() if dist_ctrl and dist_ctrl.get("store") else []
    if not principal.is_operator:
        jobs = [j for j in jobs if j.get("owner_user_id") == principal.user_id]
    total_tasks = len(jobs)
    pending = sum(1 for j in jobs if j.get("status") in {"queued", "resolving", "profiling_capacity", "loading", "downloading_model", "connecting_layers", "running"})
    completed = sum(1 for j in jobs if j.get("status") == "completed")
    if DB_AVAILABLE:
        db = get_db()
        try:
            total_seeders = db.query(Seeder).count()
        finally:
            db.close()
    else:
        total_seeders = len(MOCK_SEEDERS)
    return {
        "tasks": {
            "total": total_tasks,
            "pending": pending,
            "completed": completed,
        },
        "seeders": {
            "total": total_seeders,
            "online": len(manager.active_seeders),
        },
    }

@app.get("/api/credits")
def credit_history(request: Request, submitter_id: str = "web-portal", limit: int = 100):
    principal = _current_principal(request)
    account_id = submitter_id if principal.is_operator else principal.user_id
    if DB_AVAILABLE:
        db = get_db()
        try:
            with _locked_credits(db, account_id):
                if _balance(db, account_id) is None:
                    db.add(CreditLedger(account_id=account_id, entry_type="grant", amount=100,
                                        description="Initial demo credit grant"))
                db.commit()
            entries = db.query(CreditLedger).filter(CreditLedger.account_id == account_id).order_by(CreditLedger.created_at.desc()).limit(min(max(limit, 1), 500)).all()
            balance = _balance(db, account_id)
            return {"account_id": account_id, "balance": balance, "entries": [
                {"id": row.id, "entry_type": row.entry_type, "amount": row.amount, "task_id": row.task_id,
                 "description": row.description, "created_at": row.created_at.isoformat()} for row in entries]}
        finally:
            db.close()
    rows = [row for row in MOCK_CREDIT_LEDGER if row["account_id"] == account_id]
    if not rows:
        row = {"account_id": account_id, "entry_type": "grant", "amount": 100, "task_id": None,
               "description": "Initial demo credit grant", "created_at": datetime.utcnow().isoformat()}
        MOCK_CREDIT_LEDGER.append(row)
        rows = [row]
    return {"account_id": account_id, "balance": sum(row["amount"] for row in rows),
            "entries": list(reversed(rows[-min(max(limit, 1), 500):]))}

def credential_hash(node_id):
    if DB_AVAILABLE:
        db = get_db()
        try:
            credential = db.query(SeederCredential).filter(SeederCredential.node_id == node_id).first()
            return credential.token_hash if credential else ""
        finally:
            db.close()
    return MOCK_SEEDER_CREDENTIALS.get(node_id, "")


def control_endpoints():
    return route_candidates(json.loads(os.getenv("COMPUTETORRENT_PROVIDER_ENDPOINTS", "[]")))


@app.post("/api/network/identity")
async def network_identity(request: Request):
    raw = await request.body()
    if len(raw) > 2048:
        raise HTTPException(400, "Invalid identity probe")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Invalid identity probe")
    if not isinstance(data, dict):
        raise HTTPException(400, "Invalid identity probe")
    node, nonce, target = data.get("node_id", ""), data.get("nonce", ""), data.get("endpoint", "")
    if (not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", node)
            or not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{64}", nonce)
            or target not in control_endpoints()):
        raise HTTPException(400, "Invalid identity probe")
    key = await asyncio.to_thread(credential_hash, node)
    if not key:
        raise HTTPException(401, "Unknown or revoked provider")
    return {"proof": route_proof(key, "ct-endpoint-v1", nonce, target)}


control_endpoints()

# WebSocket proxy for Petals WSS relay (Option 2: Global Hybrid Routing)
@app.websocket("/ws/petals-relay/{route_id}")
async def petals_relay_proxy(websocket: WebSocket, route_id: str):
    """
    Transparent WSS proxy between external volunteer nodes and internal Petals relay broker.
    Terminates public TLS at Cloudflare/coordinator ingress and bridges directly to petals:8003.
    """
    import websockets
    await websocket.accept()
    auth_header = websocket.headers.get("authorization", "")
    target_url = f"ws://petals:8003/ws/petals-relay/{route_id}"
    extra_headers = {}
    if auth_header:
        extra_headers["Authorization"] = auth_header

    try:
        async with websockets.connect(
            target_url,
            extra_headers=extra_headers,
            max_size=65536 + 10,
            ping_interval=15,
            ping_timeout=30
        ) as backend_ws:
            async def client_to_backend():
                try:
                    while True:
                        msg = await websocket.receive()
                        if "bytes" in msg and msg["bytes"]:
                            await backend_ws.send(msg["bytes"])
                        elif "text" in msg and msg["text"]:
                            await backend_ws.send(msg["text"])
                        elif msg.get("type") == "websocket.disconnect":
                            break
                except Exception:
                    pass

            async def backend_to_client():
                try:
                    async for raw in backend_ws:
                        if isinstance(raw, bytes):
                            await websocket.send_bytes(raw)
                        else:
                            await websocket.send_text(raw)
                except Exception:
                    pass

            done, pending = await asyncio.wait(
                [asyncio.create_task(client_to_backend()),
                 asyncio.create_task(backend_to_client())],
                return_when=asyncio.FIRST_COMPLETED
            )
            for t in pending:
                t.cancel()
    except Exception as exc:
        print(f"[PETALS_RELAY_PROXY] Session ended for {route_id}: {exc}")
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


# WebSocket for seeders
@app.websocket("/ws/seeder")
async def websocket_seeder(websocket: WebSocket):
    '''WebSocket connection for seeder nodes'''
    node_id = None
    
    try:
        await websocket.accept()
        
        # Wait for registration
        register_msg = await asyncio.wait_for(websocket.receive_text(), timeout=15)
        data = json.loads(register_msg)
        challenge = None
        if isinstance(data, dict) and data.get("type") == "auth_challenge":
            claimed = data.get("node_id", "")
            nonce = data.get("nonce", "")
            if (not isinstance(claimed, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", claimed)
                    or not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{64}", nonce)):
                await websocket.close(code=1008, reason="Invalid authentication challenge")
                return
            key = await asyncio.to_thread(credential_hash, claimed)
            if not key:
                await websocket.close(code=1008, reason="Provider enrollment is invalid or revoked")
                return
            server_nonce = secrets.token_hex(32)
            await websocket.send_text(json.dumps({"type": "auth_challenge", "nonce": server_nonce,
                "proof": route_proof(key, "ct-server-v1", nonce, server_nonce, claimed)}))
            challenge = (claimed, nonce, server_nonce)
            data = json.loads(await asyncio.wait_for(websocket.receive_text(), timeout=15))

        if not isinstance(data, dict) or data.get("type") != "register":
            await websocket.close(code=1008, reason="Registration required")
            return
        if data.get("type") == "register":
            node_id = data.get("node_id")
            tier = data.get("tier")
            profile = sanitize_provider_profile(data.get("profile"))
            if not isinstance(node_id, str) or not isinstance(profile, dict) or type(tier) is not int:
                await websocket.close(code=1008, reason="Invalid registration")
                return
            supplied_hash = hashlib.sha256((websocket.headers.get("authorization", "")[7:]
                                               if websocket.headers.get("authorization", "").startswith("Bearer ") else "").encode("utf-8")).hexdigest()
            expected_hash = await asyncio.to_thread(credential_hash, node_id)
            authenticated = bool(expected_hash and hmac.compare_digest(supplied_hash, expected_hash))
            if challenge:
                authenticated = (bool(expected_hash) and challenge[0] == node_id
                    and hmac.compare_digest(str(data.get("proof", "")), route_proof(expected_hash,
                        "ct-register-v1", challenge[1], challenge[2], register_digest(data))))
            if not authenticated:
                await websocket.close(code=1008, reason="Provider enrollment is invalid or revoked")
                return
            
            # Resolve the address for both explicitly reported and inferred modes.
            # The address is also included in manager state and register_ack.
            forwarded = websocket.headers.get("x-forwarded-for", "").split(",")[0].strip()
            real_ip = websocket.headers.get("x-real-ip", "").strip()
            client_host = forwarded or real_ip or (websocket.client.host if websocket.client else "unknown")
            # Detect client network mode (LAN vs WAN)
            reported_mode = data.get("network_mode")
            if reported_mode in {"LAN", "WAN"}:
                network_mode = reported_mode
            else:
                try:
                    client_ip_obj = ipaddress.ip_address(client_host)
                    is_lan = client_ip_obj.is_private or client_ip_obj.is_loopback
                except ValueError:
                    is_lan = False
                network_mode = "LAN" if is_lan else "WAN"

            # Store seeder info
            tasks_completed = 0
            credits_earned = 0.0
            if DB_AVAILABLE:
                def in_database():
                    nonlocal credits_earned, profile, tasks_completed
                    db = get_db()
                    try:
                        seeder = db.query(Seeder).filter(Seeder.node_id == node_id).first()
                        if seeder:
                            seeder.status = "online"
                            seeder.last_heartbeat = datetime.utcnow()
                            reported_profile = dict(profile or {})
                            profile = reported_profile
                            seeder.profile = profile
                        else:
                            reported_profile = dict(profile or {})
                            profile = reported_profile
                            seeder = Seeder(
                                node_id=node_id,
                                tier=tier,
                                profile=profile,
                                status="online"
                            )
                            db.add(seeder)
                        db.commit()
                        tasks_completed = seeder.tasks_completed or 0
                        credits_earned = seeder.credits_earned or 0.0
                    finally:
                        db.close()
                await asyncio.to_thread(in_database)
            else:
                existing_seeder = MOCK_SEEDERS.get(node_id, {})
                reported_profile = dict(profile or {})
                profile = reported_profile
                MOCK_SEEDERS[node_id] = {
                    "node_id": node_id,
                    "owner_user_id": existing_seeder.get("owner_user_id"),
                    "tier": tier,
                    "profile": profile,
                    "status": "online",
                    "tasks_completed": existing_seeder.get("tasks_completed", 0),
                    "credits_earned": existing_seeder.get("credits_earned", 0.0)
                }
                tasks_completed = MOCK_SEEDERS[node_id]["tasks_completed"]
                credits_earned = MOCK_SEEDERS[node_id]["credits_earned"]
            
            if not await manager.connect(node_id, websocket, network_mode=network_mode, client_ip=client_host):
                return
            server_host = websocket.headers.get("host", "").strip()
            paused_by_admin = bool(manager.seeder_info.get(node_id, {}).get("admin_paused"))
            manager.seeder_info[node_id].update(
                profile=profile or {}, state="paused" if paused_by_admin else "idle", busy=False,
                owner_user_id=(await asyncio.to_thread(_get_node_owner, node_id)),
                network_mode=network_mode, client_ip=client_host, last_ip=client_host, server_host=server_host
            )
            _emit_admin("INFO", "connection", f"Provider {node_id} connected ({network_mode} from {client_host})", node_id=node_id, details={"network_mode": network_mode, "client_ip": client_host})
            
            # Send ack (include latest provider update manifest if published)
            latest_update = await asyncio.to_thread(_read_provider_update_manifest)
            if latest_update:
                manager.seeder_info[node_id]["notified_update_sha"] = latest_update["sha256"]
            ack_payload = {
                "type": "register_ack",
                "node_id": node_id,
                "network_mode": network_mode,
                "client_ip": client_host,
                "message": f"Registration successful ({network_mode} mode)",
                "coordinator_endpoints": control_endpoints(),
                "tasks_completed": tasks_completed,
                "credits_earned": credits_earned,
            }
            if latest_update:
                ack_payload["latest_provider_update"] = latest_update
            await websocket.send_text(json.dumps(ack_payload))
            
            # Work messages cannot extend a stale heartbeat lease.
            while True:
                remaining = PROVIDER_HEARTBEAT_TIMEOUT - (time.monotonic() - manager.seeder_info[node_id]["last_seen"])
                if remaining <= 0:
                    raise asyncio.TimeoutError
                message = await asyncio.wait_for(websocket.receive_text(), timeout=remaining)
                # A replaced socket may still deliver a buffered message after close.
                if manager.active_seeders.get(node_id) is not websocket:
                    return
                data = json.loads(message)
                if not isinstance(data, dict):
                    await websocket.close(code=1008, reason="Invalid provider message")
                    return
                await handle_seeder_message(node_id, data)

    except WebSocketDisconnect:
        pass
    except asyncio.TimeoutError:
        if node_id is None or manager.active_seeders.get(node_id) is websocket:
            _emit_admin("WARNING", "connection", f"Provider {node_id or 'unknown'} heartbeat expired", node_id=node_id)
            await websocket.close(code=1013, reason="Provider heartbeat expired")
    except (ValueError, TypeError):
        await websocket.close(code=1008, reason="Invalid provider message")
    finally:
        if node_id and manager.disconnect(node_id, websocket):
            _emit_admin("INFO", "connection", f"Provider {node_id} disconnected", node_id=node_id)
            if DB_AVAILABLE:
                def in_database():
                    db = get_db()
                    try:
                        seeder = db.query(Seeder).filter(Seeder.node_id == node_id).first()
                        if seeder:
                            credential = db.query(SeederCredential).filter(SeederCredential.node_id == node_id).first()
                            seeder.status = "offline" if credential else "revoked"
                            db.commit()
                    finally:
                        db.close()
                await asyncio.to_thread(in_database)
            elif node_id in MOCK_SEEDERS:
                MOCK_SEEDERS[node_id]["status"] = "offline"

async def handle_seeder_message(node_id: str, data: dict):
    '''Handle messages from seeders'''
    msg_type = data.get("type")
    
    if msg_type == "petals_capacity_result":
        info = manager.seeder_info.get(node_id, {})
        if not info.get("capacity_reservation") or data.get("job_id") != info["capacity_reservation"]:
            return
        if isinstance(data.get("measurement"), dict):
            info.setdefault("profile", {})["petals_capacity"] = data["measurement"]
        info["capacity_response"] = {"job_id": data["job_id"], "error": data.get("error"),
                                     "state": "paused" if data.get("state") == "paused" else "idle"}
        return
    if msg_type == "heartbeat":
        manager.seeder_info.setdefault(node_id, {})["last_seen"] = time.monotonic()
        paused_by_admin = bool(manager.seeder_info.get(node_id, {}).get("admin_paused"))
        effective_state = "paused" if paused_by_admin else data.get("state", "online")
        became_free = (effective_state in {"idle", "online"}
                       and manager.seeder_info[node_id].get("state") not in {"idle", "online"})
        manager.seeder_info[node_id]["state"] = effective_state
        # This address is handed to every provider, so only the operator's own PC may set it.
        if (data.get("local_coordinator") is True and is_private_lan_ipv4(data.get("host_lan_ip"))
                and await asyncio.to_thread(_is_operator_node, node_id)):
            record_host_lan_state(
                data["host_lan_ip"],
                interface=data.get("host_lan_interface"),
                source="local-provider-wifi",
            )
        if isinstance(data.get("layer_progress"), dict):
            raw_lp = data["layer_progress"]
            manager.seeder_info[node_id]["layer_progress"] = {
                key: raw_lp[key]
                for key in (
                    "job_id", "phase", "downloaded_bytes", "total_bytes", "percent",
                    "speed_bps", "log_tail", "updated_at", "download_mode",
                    "assigned_layer_bytes", "whole_shard_bytes", "expected_shards",
                    "sharded", "cached_bytes", "from_cache", "connect_step", "fallback_reason",
                )
                if key in raw_lp
            }
        elif "layer_progress" in data and data.get("layer_progress") is None:
            manager.seeder_info[node_id].pop("layer_progress", None)
        if data.get("profile"):
            incoming_profile = sanitize_provider_profile(data["profile"])
            manager.seeder_info[node_id]["profile"] = incoming_profile
        latency_val = data.get("latency_ms") if isinstance(data.get("latency_ms"), (int, float)) else (data.get("profile") or {}).get("latency_ms")
        if isinstance(latency_val, (int, float)):
            manager.seeder_info[node_id]["latency_ms"] = round(float(latency_val), 1)
        # Update heartbeat
        if DB_AVAILABLE:
            def in_database():
                db = get_db()
                try:
                    seeder = db.query(Seeder).filter(Seeder.node_id == node_id).first()
                    if seeder:
                        seeder.last_heartbeat = datetime.utcnow()
                        seeder.status = data.get("state", "online")
                        if isinstance(latency_val, (int, float)):
                            seeder.latency_ms = round(float(latency_val), 1)
                        if data.get("profile"):
                            profile = dict(data["profile"])
                            seeder.profile = profile
                        db.commit()
                finally:
                    db.close()
            await asyncio.to_thread(in_database)
        elif node_id in MOCK_SEEDERS:
            MOCK_SEEDERS[node_id]["status"] = data.get("state", "online")
            if isinstance(latency_val, (int, float)):
                MOCK_SEEDERS[node_id]["latency_ms"] = round(float(latency_val), 1)
        latest_update = await asyncio.to_thread(_read_provider_update_manifest)
        if latest_update and manager.seeder_info.get(node_id, {}).get("notified_update_sha") != latest_update["sha256"]:
            manager.seeder_info[node_id]["notified_update_sha"] = latest_update["sha256"]
            await manager.send_to_seeder(
                {"type": "provider_update_available", "manifest": latest_update},
                node_id,
            )
        _emit_admin(
            "DEBUG",
            "heartbeat",
            f"Heartbeat from {node_id} ({effective_state})",
            node_id=node_id,
            details={
                "cpu_load_pct": (manager.seeder_info.get(node_id, {}).get("profile") or {}).get("cpu_load_pct"),
                "free_ram_gb": (manager.seeder_info.get(node_id, {}).get("profile") or {}).get("free_ram_gb"),
                "latency_ms": manager.seeder_info.get(node_id, {}).get("latency_ms"),
            },
        )


admin_hub = install_admin(
    app,
    {
        "manager": manager,
        "db_available": DB_AVAILABLE,
        "get_db": get_db,
        "Seeder": Seeder if DB_AVAILABLE else None,
        "mock_seeders": MOCK_SEEDERS,
        "sanitize_shared": sanitize_shared_profile,
        "sanitize_profile": sanitize_provider_profile,
        "get_distributed_controls": lambda: getattr(app.state, "distributed_controls", None),
    },
)

if __name__ == "__main__":
    import uvicorn
    print("🚀 Starting ComputeTorrent Orchestrator...")
    print(f"   Database: {'Connected' if DB_AVAILABLE else 'Mock mode'}")
    print(f"   API will run on: http://localhost:8001")
    print(f"   WebSocket: ws://localhost:8001/ws/seeder")
    uvicorn.run(app, host="0.0.0.0", port=8001, ws_max_size=8 * 1024 ** 2)
