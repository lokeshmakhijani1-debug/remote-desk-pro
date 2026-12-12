from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import asyncio, json, logging, secrets, time, math, os, re
from urllib.parse import urlsplit
from collections import defaultdict
from pathlib import Path
from typing import Any
from fastapi import FastAPI, Depends, HTTPException, WebSocket, WebSocketDisconnect, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from .config import settings, build_ice_servers
from .ice import resolve_ice_servers
from .database import SessionLocal, init_db, User, Device, AuditEvent, CommunityWorkflow, SavedWorkflow, verify_database_connection, DATABASE_KIND
from .security import hash_secret, verify_secret, issue_token, read_token, new_device_id, new_dynamic_password

logger = logging.getLogger("uvicorn.error")

@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.app_env == "production" and (
        len(settings.app_secret_key) < 32
        or settings.app_secret_key in (
            "development-only-change-me",
            "development-only-change-me-use-32-bytes-minimum",
            "replace-with-a-long-random-secret",
        )
    ):
        raise RuntimeError("APP_SECRET_KEY must be a unique random secret of at least 32 characters in production")
    init_db()
    yield

app = FastAPI(title="Remote Desk Pro API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_list, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Apply a restrictive, deployment-aware browser security policy."""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(self), microphone=(self), display-capture=(self), geolocation=(), payment=(), usb=()",
    )
    connect_sources = {"'self'"}
    for configured in [settings.public_base_url, *settings.cors_list]:
        parsed = urlsplit(configured)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            continue
        connect_sources.add(f"{parsed.scheme}://{parsed.netloc}")
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        connect_sources.add(ws_scheme + "://" + parsed.netloc)
    csp = "; ".join([
        "default-src 'self'", "script-src 'self'", "script-src-elem 'self'",
        "script-src-attr 'none'", "style-src 'self'", "style-src-elem 'self'",
        "style-src-attr 'unsafe-inline'", "img-src 'self' data: blob:",
        "font-src 'self' data:", "connect-src " + " ".join(sorted(connect_sources)),
        "media-src 'self' blob:", "worker-src 'self' blob:", "manifest-src 'self'",
        "frame-src 'none'", "frame-ancestors 'none'", "object-src 'none'",
        "base-uri 'self'", "form-action 'self'",
    ])
    response.headers.setdefault("Content-Security-Policy", csp)
    response.headers.setdefault("Cross-Origin-Embedder-Policy", "credentialless")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response

def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def current_user(authorization: str | None, db: Session) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Authentication required")
    try:
        payload = read_token(authorization.split(" ", 1)[1])
        user_id = int(payload["sub"])
    except Exception:
        raise HTTPException(401, "Invalid or expired token")
    user = db.get(User, user_id)
    if not user or not user.active:
        raise HTTPException(401, "Account unavailable")
    return user

class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)

class LoginIn(BaseModel):
    email: EmailStr
    password: str

class PairIn(BaseModel):
    name: str = Field(default="This computer", min_length=1, max_length=120)

class ConnectIn(BaseModel):
    device_id: str = Field(pattern=r"^\d{9}$")
    password: str = Field(pattern=r"^\d{4,8}$")

class RefreshSessionIn(BaseModel):
    device_id: str = Field(pattern=r"^\d{9}$")
    session_token: str = Field(min_length=32, max_length=4096)

class WorkflowPublishIn(BaseModel):
    workflow: dict[str, Any]

class WorkflowSaveIn(BaseModel):
    workflow: dict[str, Any]
    description: str = Field(default="", max_length=1000)
    source_recording: str | None = Field(default=None, max_length=255)

class WorkflowRunIn(BaseModel):
    device_id: str = Field(min_length=8, max_length=64)
    variables: dict[str, Any] = Field(default_factory=dict)
    batch_records: list[dict[str, Any]] | None = Field(default=None, max_length=1000)
    csv_data: str | None = Field(default=None, max_length=2_000_000)
    run_id: str | None = Field(default=None, min_length=8, max_length=80)
    resume: bool = False


_attempts: dict[str, list[float]] = defaultdict(list)

def enforce_rate_limit(key: str, limit: int = 8):
    now = time.monotonic()
    recent = [stamp for stamp in _attempts[key] if now - stamp < 300]
    if len(recent) >= limit:
        raise HTTPException(429, "Too many attempts. Try again in five minutes.")
    recent.append(now)
    _attempts[key] = recent

def audit(db: Session, action: str, user_id: int | None = None, device_id: str | None = None, detail: str = ""):
    db.add(AuditEvent(user_id=user_id, device_id=device_id, action=action, detail=detail[:500]))
    db.commit()

@app.get("/api/ice-servers")
def get_ice_server_configuration(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    """Return short-lived WebRTC ICE credentials; never expose Twilio account credentials."""
    current_user(authorization, db)
    return {"ice_servers": resolve_ice_servers()}


@app.get("/health", include_in_schema=False)
@app.get("/api/health")
def health():
    try:
        database = verify_database_connection()
    except Exception:
        raise HTTPException(503, "Database connection unavailable")
    return {"status":"ok","service":"remote-desk-pro","version":"0.1.0","transport":["websocket","webrtc-signaling"],"database":database,"capacity_target":settings.max_concurrent_sessions}

@app.get("/api/manifest")
def manifest():
    git_sha = (os.getenv("RAILWAY_GIT_COMMIT_SHA") or os.getenv("RENDER_GIT_COMMIT") or os.getenv("GITHUB_SHA") or "unknown")
    return {
        "name":"Remote Desk Pro",
        "git_sha":git_sha,
        "api_version":"0.1.0",
        "features":{"websocket_binary_relay":True,"webrtc_ice_config":True,"device_pairing":True,"rbac":["admin","technician","read_only"],"file_transfer":True,"clipboard_sync":True,"recording":True,"privacy_banner":True},
        "limits":{"max_concurrent_viewers":settings.max_concurrent_sessions,"one_viewer_per_device":True},
        "deployment":{"environment":settings.app_env,"database_dialect":DATABASE_KIND,"database_table_prefix":"rdp_","persistent_disk_required_for_sqlite":True,"git_sha":git_sha}
    }

@app.post("/api/auth/register")
def register(data: RegisterIn, db: Session = Depends(db_session)):
    if db.scalar(select(User).where(User.email == data.email.lower())):
        raise HTTPException(409, "Email already registered")
    count = db.scalar(select(func.count()).select_from(User)) or 0
    role = "admin" if count == 0 else "technician"
    user = User(email=data.email.lower(), password_hash=hash_secret(data.password), role=role)
    db.add(user)
    db.commit()
    db.refresh(user)
    audit(db, "user.registered", user.id)
    return {"access_token":issue_token(str(user.id), user.role),"token_type":"bearer","user":{"id":user.id,"email":user.email,"role":user.role}}

@app.post("/api/auth/login")
def login(data: LoginIn, request: Request, db: Session = Depends(db_session)):
    enforce_rate_limit("login:" + (request.client.host if request.client else "unknown"))
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if not user or not user.active or not verify_secret(user.password_hash, data.password):
        raise HTTPException(401, "Invalid email or password")
    return {"access_token":issue_token(str(user.id), user.role),"token_type":"bearer","user":{"id":user.id,"email":user.email,"role":user.role}}

@app.get("/api/me")
def me(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    return {"id":user.id,"email":user.email,"role":user.role}

@app.post("/api/devices/pair")
def pair(data: PairIn, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    if user.role not in ("admin","technician"):
        raise HTTPException(403, "Read-only users cannot pair devices")
    device_id = new_device_id()
    while db.scalar(select(Device).where(Device.device_id == device_id)):
        device_id = new_device_id()
    secret = secrets.token_urlsafe(32)
    password = new_dynamic_password()
    expires = datetime.now(timezone.utc) + timedelta(seconds=settings.device_password_ttl_seconds)
    device = Device(device_id=device_id, owner_id=user.id, name=data.name, secret_hash=hash_secret(secret), password_hash=hash_secret(password), password_expires_at=expires)
    db.add(device)
    db.commit()
    audit(db, "device.paired", user.id, device_id)
    return {"device_id":device_id,"agent_secret":secret,"dynamic_password":password,"password_expires_at":expires.isoformat(),"agent_warning":"Agent secret is displayed once. Store it securely."}

def _get_unattended_pin_hash(db: Session, device_id: str) -> str | None:
    row = db.scalar(select(AuditEvent).where(AuditEvent.device_id == device_id, AuditEvent.action == "device.unattended_pin_hash").order_by(AuditEvent.id.desc()))
    return row.detail if (row and row.detail) else None

def _set_unattended_pin_hash(db: Session, user_id: int | None, device_id: str, pin_hash: str) -> None:
    db.add(AuditEvent(user_id=user_id, device_id=device_id, action="device.unattended_pin_hash", detail=pin_hash))
    db.commit()

class UnattendedPinIn(BaseModel):
    pin: str = Field(default="", max_length=8)

class AgentUnattendedPinIn(BaseModel):
    agent_secret: str = Field(min_length=16, max_length=256)
    pin: str = Field(default="", max_length=8)

@app.post("/api/devices/{device_id}/unattended-pin")
def set_unattended_pin(device_id: str, data: UnattendedPinIn, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    device = db.scalar(select(Device).where(Device.device_id == device_id))
    if not device or (user.role != "admin" and device.owner_id != user.id):
        raise HTTPException(404, "Device not found")
    pin = data.pin.strip()
    if pin and (len(pin) < 4 or len(pin) > 8 or not pin.isdigit()):
        raise HTTPException(400, "Trusted PIN must be 4-8 digits")
    _set_unattended_pin_hash(db, user.id, device_id, hash_secret(pin) if pin else "")
    audit(db, "device.unattended_pin_updated", user.id, device_id)
    return {"device_id": device_id, "unattended_enabled": bool(pin)}

@app.post("/api/devices/{device_id}/agent-unattended-pin")
def agent_set_unattended_pin(device_id: str, data: AgentUnattendedPinIn, db: Session = Depends(db_session)):
    device = db.scalar(select(Device).where(Device.device_id == device_id))
    if not device or not verify_secret(device.secret_hash, data.agent_secret):
        raise HTTPException(401, "Invalid device credentials")
    pin = data.pin.strip()
    if pin and (len(pin) < 4 or len(pin) > 8 or not pin.isdigit()):
        raise HTTPException(400, "Trusted PIN must be 4-8 digits")
    _set_unattended_pin_hash(db, device.owner_id, device_id, hash_secret(pin) if pin else "")
    audit(db, "device.unattended_pin_synced", device.owner_id, device_id)
    return {"device_id": device_id, "unattended_enabled": bool(pin)}

@app.post("/api/devices/{device_id}/rotate-password")
def rotate_password(device_id: str, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    device = db.scalar(select(Device).where(Device.device_id == device_id))
    if not device or (user.role != "admin" and device.owner_id != user.id):
        raise HTTPException(404, "Device not found")
    password = new_dynamic_password()
    expires = datetime.now(timezone.utc) + timedelta(seconds=settings.device_password_ttl_seconds)
    device.password_hash = hash_secret(password)
    device.password_expires_at = expires
    db.commit()
    audit(db, "device.password_rotated", user.id, device_id)
    return {"device_id":device_id,"dynamic_password":password,"password_expires_at":expires.isoformat()}

@app.get("/api/devices")
def devices(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    query = select(Device)
    if user.role != "admin":
        query = query.where(Device.owner_id == user.id)
    rows = db.scalars(query.order_by(Device.created_at.desc())).all()
    return [{"device_id":d.device_id,"name":d.name,"online":d.online,"password_expires_at":d.password_expires_at.isoformat()} for d in rows]

@app.post("/api/devices/connect")
def connect(data: ConnectIn, request: Request, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    source_ip = request.client.host if request.client else "unknown"
    enforce_rate_limit("connect:" + source_ip)
    enforce_rate_limit("connect-device:" + source_ip + ":" + data.device_id)
    user = current_user(authorization, db)
    device = db.scalar(select(Device).where(Device.device_id == data.device_id))
    if not device:
        raise HTTPException(404, "Device not found")
    saved_pin_hash = _get_unattended_pin_hash(db, device.device_id)
    pin_ok = bool(saved_pin_hash and verify_secret(saved_pin_hash, data.password))
    if not pin_ok:
        if datetime.now(timezone.utc) > device.password_expires_at.replace(tzinfo=timezone.utc):
            raise HTTPException(401, "Dynamic password expired; ask the device owner to rotate it")
        if not verify_secret(device.password_hash, data.password):
            raise HTTPException(401, "Invalid dynamic password or Trusted PIN")
    # Sliding idle expiry: a valid connection refreshes the password's 24-hour
    # inactivity window. Rotation or the host agent's next launch still replaces it.
    device.password_expires_at = datetime.now(timezone.utc) + timedelta(seconds=settings.device_password_ttl_seconds)
    db.commit()
    token = issue_token(f"viewer:{user.id}:{device.device_id}", user.role, settings.session_ttl_seconds)
    audit(db, "session.requested", user.id, device.device_id)
    ice_servers = resolve_ice_servers()
    return {"session_token":token,"device_id":device.device_id,"ice_servers":ice_servers}

@app.post("/api/devices/refresh-session")
def refresh_device_session(data: RefreshSessionIn, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    """Rotate an existing viewer token without prompting for the device password again."""
    user = current_user(authorization, db)
    device = db.scalar(select(Device).where(Device.device_id == data.device_id))
    if not device:
        raise HTTPException(404, "Device not found")
    try:
        previous = read_token(data.session_token)
    except Exception:
        raise HTTPException(401, "Viewer session expired; reconnect with the device password")
    if previous.get("sub") != f"viewer:{user.id}:{device.device_id}" or previous.get("role") != user.role:
        raise HTTPException(403, "Viewer session does not belong to this account and device")
    token = issue_token(f"viewer:{user.id}:{device.device_id}", user.role, settings.session_ttl_seconds)
    access_token = issue_token(str(user.id), user.role, settings.session_ttl_seconds)
    return {"session_token": token, "access_token": access_token, "device_id": device.device_id}

@app.get("/api/admin/audit")
def audit_logs(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    if user.role != "admin":
        raise HTTPException(403, "Admin role required")
    rows = db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(200)).all()
    return [{"action":r.action,"user_id":r.user_id,"device_id":r.device_id,"detail":r.detail,"at":r.created_at.isoformat()} for r in rows]


def _validate_workflow_steps(steps: list[dict[str, Any]], allow_browser_host_actions: bool = False,
                            allow_runtime_text: bool = False) -> None:
    allowed_actions = {"mouse_down", "key_down", "key_up", "mouse_scroll", "clear_input", "checkpoint", "paste_text", "shortcut"}
    if allow_browser_host_actions:
        allowed_actions.update({"mouse_move", "text"})
    if allow_runtime_text:
        allowed_actions.add("paste_text")
    safe_keys = {"ctrl", "alt", "shift", "win", "enter", "tab", "esc", "backspace",
                 "delete", "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "space"}
    for step in steps:
        if not isinstance(step, dict) or step.get("action") not in allowed_actions:
            raise HTTPException(422, "Workflow contains an unsupported action")
        delay = step.get("delay_ms", 0)
        if type(delay) is not int or not 0 <= delay <= 30000:
            raise HTTPException(422, "Workflow delay must be an integer between 0 and 30000 ms")
        action = step["action"]
        if action in {"mouse_down", "mouse_move"}:
            x, y = step.get("x"), step.get("y")
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or not (math.isfinite(x) and math.isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1):
                raise HTTPException(422, "Workflow pointer coordinates must be normalized")
            if action == "mouse_down" and step.get("button", "left") not in {"left", "middle", "right"}:
                raise HTTPException(422, "Workflow mouse button is invalid")
        elif action in {"text", "paste_text"}:
            value = step.get("text")
            maximum = 512 if action == "text" else 10000
            if not isinstance(value, str) or not 0 < len(value) <= maximum:
                raise HTTPException(422, "Workflow text must be a bounded non-empty string")
        elif action in {"key_down", "key_up"} and step.get("key") not in safe_keys:
            raise HTTPException(422, "Printable or unsupported keyboard keys are not permitted in workflows")
        elif action == "mouse_scroll":
            dx, dy = step.get("delta_x", 0), step.get("delta_y", 0)
            if not isinstance(dx, (int, float)) or not isinstance(dy, (int, float)) or not (math.isfinite(dx) and math.isfinite(dy) and abs(dx) <= 2400 and abs(dy) <= 2400):
                raise HTTPException(422, "Workflow scroll values are invalid")
            if ("x" in step) != ("y" in step):
                raise HTTPException(422, "Workflow scroll coordinates must include both axes")
            if "x" in step and (not isinstance(step["x"], (int, float)) or not isinstance(step["y"], (int, float)) or not (0 <= step["x"] <= 1 and 0 <= step["y"] <= 1)):
                raise HTTPException(422, "Workflow scroll coordinates must be normalized")
        elif action == "clear_input":
            if ("x" in step) != ("y" in step):
                raise HTTPException(422, "Workflow input focus coordinates must include both axes")
            if "x" in step and (not isinstance(step["x"], (int, float)) or not isinstance(step["y"], (int, float)) or not (0 <= step["x"] <= 1 and 0 <= step["y"] <= 1)):
                raise HTTPException(422, "Workflow input focus coordinates must be normalized")


def _private_workflow_payload(source: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(source, dict) or type(source.get("schema_version", 1)) is not int or source.get("schema_version", 1) not in (1, 2):
        raise HTTPException(422, "Unsupported workflow schema")
    steps = source.get("steps")
    if not isinstance(steps, list) or not steps or len(steps) > 10000:
        raise HTTPException(422, "Workflow must contain between 1 and 10000 steps")
    if source.get("schema_version", 1) == 2:
        if source.get("coordinate_space", "normalized_0_to_1") != "normalized_0_to_1":
            raise HTTPException(422, "Invalid workflow coordinate space")
        allowed = {"click", "text", "paste", "key", "shortcut", "scroll", "mouse_move", "clear_input", "extract", "wait", "pause_captcha"}
        for step in steps:
            if not isinstance(step, dict) or step.get("action") not in allowed:
                raise HTTPException(422, "Unsupported V2 workflow action")
            opt_in = step.get("text_opt_in", False)
            if type(opt_in) is not bool:
                raise HTTPException(422, "text_opt_in must be boolean")
            value = step.get("value", step.get("text"))
            if step["action"] in {"text", "paste"} and (opt_in is not True or not isinstance(value, str) or not 0 < len(value) <= 10000):
                raise HTTPException(422, "V2 text requires explicit text_opt_in")
            if step["action"] == "extract":
                name = str(step.get("extract_to", ""))
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) or any(word in name.lower() for word in ("password", "secret", "token", "key")):
                    raise HTTPException(422, "Invalid extraction variable")
            target = step.get("target", {})
            if not isinstance(target, dict) or set(target) - {"uia", "ocr", "template", "vision_prompt", "coordinates", "coordinate_mode"}:
                raise HTTPException(422, "Invalid V2 target")
            if target.get("coordinate_mode", "window") not in {"window", "screen"}:
                raise HTTPException(422, "Invalid V2 coordinate mode")
            point = target.get("coordinates")
            if point is not None and (not isinstance(point, dict) or any(type(point.get(k)) not in (int, float) or not math.isfinite(point[k]) or not 0 <= point[k] <= 1 for k in ("x", "y"))):
                raise HTTPException(422, "V2 coordinates must be normalized")
            verify = step.get("verify")
            if verify is not None and (not isinstance(verify, dict) or verify.get("type") not in {"uia", "ocr", "template", "window_title", "url"} or not isinstance(verify.get("expected"), str) or not 0 < len(verify["expected"]) <= 90000):
                raise HTTPException(422, "Invalid V2 verification condition")
            if verify is not None and (type(verify.get("timeout_ms", 5000)) is not int or not 0 <= verify.get("timeout_ms", 5000) <= 120000):
                raise HTTPException(422, "Invalid V2 verification timeout")
    try:
        encoded = json.dumps(source, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        raise HTTPException(422, "Workflow must be valid JSON")
    if len(encoded.encode("utf-8")) > 2_000_000:
        raise HTTPException(413, "Workflow exceeds the 2 MB limit")
    forbidden = {"typed_text", "clipboard", "password", "secret", "input_value"}
    browser_host_workflow = isinstance(source.get("tags"), list) and "browser-host" in source["tags"]
    def inspect(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key).casefold() in forbidden:
                    raise HTTPException(422, "Workflow contains a prohibited sensitive field")
                inspect(item)
        elif isinstance(value, list):
            for item in value: inspect(item)
    inspect(source)
    if source.get("schema_version", 1) == 1:
        _validate_workflow_steps(steps, allow_browser_host_actions=browser_host_workflow, allow_runtime_text=True)
    clean = json.loads(encoded)
    clean["name"] = " ".join(str(clean.get("name") or "Untitled workflow").split())[:120] or "Untitled workflow"
    clean["tags"] = [str(tag).strip()[:32] for tag in clean.get("tags", [])[:12] if str(tag).strip()] if isinstance(clean.get("tags"), list) else []
    clean["notes"] = str(clean.get("notes") or "").strip()[:1000]
    clean["is_public"] = False
    clean["privacy"] = {"typed_text_recorded": (browser_host_workflow and any(step.get("action") == "text" for step in steps)) or any((step.get("action") in {"text", "paste"} and step.get("text_opt_in") is True) for step in steps), "clipboard_recorded": False, "local_only": True}
    return clean


@app.post("/api/workflows")
def save_workflow(data: WorkflowSaveIn, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    workflow = _private_workflow_payload(data.workflow)
    row = SavedWorkflow(owner_id=user.id, name=workflow["name"], description=data.description or workflow["notes"],
                        tags=workflow["tags"], workflow=workflow, source_recording=data.source_recording)
    db.add(row)
    db.commit()
    db.refresh(row)
    audit(db, "workflow.saved", user.id, detail=f"workflow_id={row.id}")
    return {"id": row.id, "name": row.name, "description": row.description, "tags": row.tags,
            "source_recording": row.source_recording, "is_public": False, "created_at": row.created_at.isoformat()}


@app.get("/api/workflows")
def list_saved_workflows(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    rows = db.scalars(select(SavedWorkflow).where(SavedWorkflow.owner_id == user.id)
                      .order_by(SavedWorkflow.updated_at.desc()).limit(100)).all()
    return [{"id": row.id, "name": row.name, "description": row.description, "tags": row.tags,
             "source_recording": row.source_recording, "is_public": row.is_public,
             "created_at": row.created_at.isoformat(), "step_count": len((row.workflow or {}).get("steps", []))}
            for row in rows]


@app.post("/api/workflows/{workflow_id}/run")
async def run_saved_workflow(workflow_id: int, data: WorkflowRunIn,
                             authorization: str | None = Header(default=None),
                             db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    if user.role not in ("admin", "technician"):
        raise HTTPException(403, "Read-only users cannot run host workflows")
    workflow_row = db.scalar(select(SavedWorkflow).where(
        SavedWorkflow.id == workflow_id, SavedWorkflow.owner_id == user.id
    ))
    if workflow_row is None:
        logger.warning("workflow replay denied: workflow not found workflow_id=%s user_id=%s",
                       workflow_id, user.id)
        raise HTTPException(404, "Saved workflow not found")
    # Shared hosts are allowed only through this user's active, host-approved viewer session.
    device = db.scalar(select(Device).where(Device.device_id == data.device_id))
    if device is None:
        logger.warning("workflow replay denied: device not found device_id=%s user_id=%s",
                       data.device_id, user.id)
        raise HTTPException(404, "Host device not found")
    if not hub.is_viewer_approved(device.device_id, user.id):
        logger.warning("workflow replay denied: no active approved viewer session device_id=%s user_id=%s",
                       device.device_id, user.id)
        raise HTTPException(403, "Your active session is not approved for this host")
    if device.device_id not in hub.hosts:
        raise HTTPException(409, "The Windows host is offline")
    host = hub.hosts.get(device.device_id)
    if host is None:
        raise HTTPException(409, "The Windows host is offline")
    workflow = _private_workflow_payload(workflow_row.workflow)
    run_id = data.run_id or secrets.token_urlsafe(18)
    if data.csv_data is not None and data.batch_records:
        raise HTTPException(422, "Supply batch_records or csv_data, not both")
    runtime_payload = {"variables": data.variables, "batch_records": data.batch_records or [],
                       "csv_data": data.csv_data}
    try:
        if len(json.dumps(runtime_payload, ensure_ascii=False).encode("utf-8")) > 2_000_000:
            raise HTTPException(413, "Runtime workflow variables exceed the 2 MB limit")
        if any(not isinstance(value, (str, int, float, bool, type(None))) for value in data.variables.values()):
            raise HTTPException(422, "Runtime variables must be scalar values")
        if any(not isinstance(row, dict) or any(not isinstance(value, (str, int, float, bool, type(None))) for value in row.values())
               for row in (data.batch_records or [])):
            raise HTTPException(422, "Batch rows must contain scalar values")
        await host.send_json({"type": "workflow_run", "workflow_id": workflow_row.id,
                              "workflow": workflow, "variables": data.variables,
                              "batch_records": data.batch_records or [], "csv_data": data.csv_data, "run_id": run_id,
                              "resume": data.resume})
    except (WebSocketDisconnect, OSError, RuntimeError):
        raise HTTPException(503, "Could not deliver workflow to the Windows host")
    audit(db, "workflow.run_requested", user.id, device.device_id,
          detail=f"workflow_id={workflow_row.id}")
    return {"id": workflow_row.id, "run_id": run_id, "detail": "Workflow replay request delivered to the connected host."}


@app.post("/api/workflows/{workflow_id}/resume")
async def resume_saved_workflow(workflow_id: int, data: WorkflowRunIn,
                                authorization: str | None = Header(default=None),
                                db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    if user.role not in ("admin", "technician"):
        raise HTTPException(403, "Read-only users cannot resume host workflows")
    workflow_row = db.scalar(select(SavedWorkflow).where(
        SavedWorkflow.id == workflow_id, SavedWorkflow.owner_id == user.id
    ))
    device = db.scalar(select(Device).where(
        Device.device_id == data.device_id, Device.owner_id == user.id
    ))
    if not workflow_row or not device:
        raise HTTPException(404, "Workflow or owned host device not found")
    if not hub.is_approved(device.device_id):
        raise HTTPException(409, "The host must be online with an approved viewer session")
    host = hub.hosts.get(device.device_id)
    if host is None:
        raise HTTPException(409, "The Windows host is offline")
    if not data.run_id:
        raise HTTPException(422, "The original run_id is required to resume its checkpoint")
    if data.csv_data is not None and data.batch_records:
        raise HTTPException(422, "Supply batch_records or csv_data, not both")
    runtime_payload = {"variables": data.variables, "batch_records": data.batch_records or [],
                       "csv_data": data.csv_data}
    if len(json.dumps(runtime_payload, ensure_ascii=False).encode("utf-8")) > 2_000_000:
        raise HTTPException(413, "Runtime workflow variables exceed the 2 MB limit")
    try:
        await host.send_json({"type": "workflow_resume", "workflow_id": workflow_row.id,
                              "run_id": data.run_id, "variables": data.variables,
                              "batch_records": data.batch_records or [], "csv_data": data.csv_data})
    except (WebSocketDisconnect, OSError, RuntimeError):
        raise HTTPException(503, "Could not deliver workflow resume signal")
    audit(db, "workflow.resume_requested", user.id, device.device_id,
          detail=f"workflow_id={workflow_row.id}")
    return {"id": workflow_row.id, "detail": "Workflow resume signal delivered to the connected host."}


@app.delete("/api/workflows/{workflow_id}")
def delete_saved_workflow(workflow_id: int, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    row = db.scalar(select(SavedWorkflow).where(SavedWorkflow.id == workflow_id, SavedWorkflow.owner_id == user.id))
    if not row:
        raise HTTPException(404, "Workflow not found")
    if row.community_workflow_id:
        community = db.scalar(select(CommunityWorkflow).where(CommunityWorkflow.id == row.community_workflow_id,
                                                               CommunityWorkflow.owner_id == user.id))
        if community:
            db.delete(community)
    db.delete(row)
    db.commit()
    audit(db, "workflow.deleted", user.id, detail=f"workflow_id={workflow_id}")
    return {"deleted": True, "id": workflow_id}


@app.post("/api/workflows/{workflow_id}/publish")
def publish_saved_workflow(workflow_id: int, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    row = db.scalar(select(SavedWorkflow).where(SavedWorkflow.id == workflow_id, SavedWorkflow.owner_id == user.id))
    if not row:
        raise HTTPException(404, "Workflow not found")
    if row.is_public and row.community_workflow_id:
        return {"id": row.id, "is_public": True, "community_id": row.community_workflow_id}
    source = json.loads(json.dumps(row.workflow))
    source["is_public"] = True
    source["privacy"] = {"typed_text_recorded": False, "clipboard_recorded": False, "local_only": False}
    workflow = _public_workflow_payload(source)
    community = CommunityWorkflow(owner_id=user.id, name=workflow["name"], description=row.description,
                                  tags=workflow["tags"], workflow=workflow, is_public=True)
    db.add(community)
    db.flush()
    row.community_workflow_id = community.id
    row.is_public = True
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, "workflow.published", user.id, detail=f"workflow_id={row.id}")
    return {"id": row.id, "is_public": True, "community_id": community.id}


@app.post("/api/workflows/{workflow_id}/unpublish")
def unpublish_saved_workflow(workflow_id: int, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    row = db.scalar(select(SavedWorkflow).where(SavedWorkflow.id == workflow_id, SavedWorkflow.owner_id == user.id))
    if not row:
        raise HTTPException(404, "Workflow not found")
    if row.community_workflow_id:
        community = db.scalar(select(CommunityWorkflow).where(CommunityWorkflow.id == row.community_workflow_id,
                                                               CommunityWorkflow.owner_id == user.id))
        if community:
            db.delete(community)
    row.community_workflow_id = None
    row.is_public = False
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, "workflow.unpublished", user.id, detail=f"workflow_id={row.id}")
    return {"id": row.id, "is_public": False}


def _public_workflow_payload(source: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(source, dict) or source.get("schema_version") != 1:
        raise HTTPException(422, "Unsupported workflow schema")
    if source.get("is_public") is not True:
        raise HTTPException(403, "Workflow must be explicitly marked public before publishing")
    privacy = source.get("privacy") if isinstance(source.get("privacy"), dict) else {}
    if privacy.get("local_only") is True:
        raise HTTPException(403, "Local-only workflows cannot be transmitted; explicitly opt in first")
    if privacy.get("typed_text_recorded") or privacy.get("clipboard_recorded"):
        raise HTTPException(422, "Workflows containing typed text or clipboard data cannot be published")
    steps = source.get("steps")
    if not isinstance(steps, list) or not steps or len(steps) > 10000:
        raise HTTPException(422, "Workflow must contain between 1 and 10000 steps")
    try:
        encoded = json.dumps(source, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        raise HTTPException(422, "Workflow must be valid JSON")
    if len(encoded.encode("utf-8")) > 2_000_000:
        raise HTTPException(413, "Workflow exceeds the 2 MB community limit")
    forbidden = {"typed_text", "clipboard", "password", "secret", "input_value"}
    def inspect(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key).casefold() in forbidden:
                    raise HTTPException(422, "Workflow contains a prohibited sensitive field")
                inspect(item)
        elif isinstance(value, list):
            for item in value: inspect(item)
    inspect(source)
    _validate_workflow_steps(steps)
    clean = json.loads(encoded)
    clean["name"] = " ".join(str(clean.get("name") or "Community workflow").split())[:120]
    tags = clean.get("tags", [])
    clean["tags"] = [str(tag).strip()[:32] for tag in tags[:12] if str(tag).strip()] if isinstance(tags, list) else []
    clean["notes"] = str(clean.get("notes") or "").strip()[:1000]
    clean["is_public"] = True
    clean["privacy"] = {"typed_text_recorded": False, "clipboard_recorded": False, "local_only": False}
    return clean


@app.post("/api/workflows/publish")
def publish_workflow(data: WorkflowPublishIn, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    user = current_user(authorization, db)
    workflow = _public_workflow_payload(data.workflow)
    row = CommunityWorkflow(owner_id=user.id, name=workflow["name"], description=workflow["notes"],
                            tags=workflow["tags"], workflow=workflow, is_public=True)
    db.add(row)
    db.commit()
    db.refresh(row)
    audit(db, "workflow.published", user.id, detail=f"workflow_id={row.id}")
    return {"id": row.id, "name": row.name, "tags": row.tags, "is_public": True, "created_at": row.created_at.isoformat()}


@app.get("/api/workflows/community")
def community_workflows(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    current_user(authorization, db)
    rows = db.scalars(select(CommunityWorkflow).where(CommunityWorkflow.is_public.is_(True))
                      .order_by(CommunityWorkflow.created_at.desc()).limit(100)).all()
    return [{"id": row.id, "name": row.name, "description": row.description, "tags": row.tags,
             "workflow": row.workflow, "created_at": row.created_at.isoformat()} for row in rows]


@app.post("/api/workflows/import/{workflow_id}")
def import_community_workflow(workflow_id: int, authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    current_user(authorization, db)
    row = db.scalar(select(CommunityWorkflow).where(CommunityWorkflow.id == workflow_id,
                                                     CommunityWorkflow.is_public.is_(True)))
    if not row:
        raise HTTPException(404, "Public community workflow not found")
    imported = json.loads(json.dumps(row.workflow))
    imported["is_public"] = False
    imported["privacy"] = {"typed_text_recorded": False, "clipboard_recorded": False, "local_only": True}
    imported["imported_from"] = {"community_workflow_id": row.id, "published_at": row.created_at.isoformat()}
    return {"workflow": imported}


class Hub:
    def __init__(self):
        self.hosts: dict[str, WebSocket] = {}
        self.viewers: dict[str, set[WebSocket]] = {}
        self.viewer_owners: dict[str, dict[WebSocket, int]] = {}
        self.approved: set[str] = set()
        self.transfers: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()

    async def register_host(self, device_id: str, ws: WebSocket):
        async with self.lock:
            previous = self.hosts.get(device_id)
            self.hosts[device_id] = ws
            self.approved.discard(device_id)
            return previous

    async def remove_host(self, device_id: str, ws: WebSocket) -> bool:
        async with self.lock:
            if self.hosts.get(device_id) is not ws:
                return False
            self.hosts.pop(device_id, None)
            self.approved.discard(device_id)
            for transfer_id, transfer in list(self.transfers.items()):
                if transfer.get("device_id") == device_id:
                    self.transfers.pop(transfer_id, None)
            return True

    async def register_viewer(self, device_id: str, ws: WebSocket, max_sessions: int, user_id: int) -> tuple[bool, int, int, WebSocket | None]:
        async with self.lock:
            active = self.viewers.setdefault(device_id, set())
            owners = self.viewer_owners.setdefault(device_id, {})
            previous = next((socket for socket, owner in owners.items() if owner == user_id), None)
            if owners and previous is None:
                return False, len(active), sum(len(group) for group in self.viewer_owners.values()), None
            total = sum(len(group) for group in self.viewer_owners.values())
            if previous is None and total >= max_sessions:
                return False, len(active), total, None
            if previous is not None:
                active.discard(previous)
                owners.pop(previous, None)
            active.add(ws)
            owners[ws] = user_id
            return True, len(active), total if previous is not None else total + 1, previous

    async def remove_viewer(self, device_id: str, ws: WebSocket) -> bool:
        async with self.lock:
            active = self.viewers.get(device_id)
            owners = self.viewer_owners.get(device_id)
            if not active or ws not in active or not owners or ws not in owners:
                return False
            active.discard(ws)
            owners.pop(ws, None)
            if not active:
                self.viewers.pop(device_id, None)
                self.viewer_owners.pop(device_id, None)
            return True

    async def detach_viewer(self, device_id: str, ws: WebSocket) -> bool:
        async with self.lock:
            active = self.viewers.get(device_id)
            if not active or ws not in active:
                return False
            active.discard(ws)
            if not active:
                self.viewers.pop(device_id, None)
            return True

    async def terminate_viewer(self, device_id: str) -> None:
        async with self.lock:
            self.viewers.pop(device_id, None)
            self.viewer_owners.pop(device_id, None)
            self.approved.discard(device_id)

    async def relay(self, device_id: str, sender: WebSocket, message: Any):
        async with self.lock:
            targets = ([self.hosts[device_id]] if device_id in self.hosts and self.hosts[device_id] is not sender else [])
            targets += [v for v in self.viewers.get(device_id,set()) if v is not sender]
        for target in targets:
            try:
                if isinstance(message, bytes):
                    await target.send_bytes(message)
                else:
                    await target.send_text(message)
            except (WebSocketDisconnect, OSError, RuntimeError):
                logger.warning("relay delivery failed device=%s target=%s", device_id, type(target).__name__, exc_info=True)

    def is_approved(self, device_id: str) -> bool:
        return device_id in self.approved

    def is_viewer_approved(self, device_id: str, user_id: int) -> bool:
        """Require this user's live registered viewer socket and host approval."""
        if device_id not in self.approved:
            return False
        active = self.viewers.get(device_id, set())
        owners = self.viewer_owners.get(device_id, {})
        return any(socket in active and owner_id == user_id
                   for socket, owner_id in owners.items())

hub = Hub()
MAX_CLIPBOARD_CHARS = 64 * 1024
MAX_FILE_BYTES = 5368709120
MAX_FILE_CHUNK_BYTES = 1024 * 1024
# JSON/base64 framing expands a 1 MiB file chunk to about 1.4 MiB.
MAX_WS_TEXT_BYTES = 2 * 1024 * 1024
MAX_WS_BINARY_BYTES = 8 * 1024 * 1024
HOST_HEARTBEAT_TIMEOUT_SECONDS = 45

async def acknowledge_host_heartbeat(ws: WebSocket) -> None:
    await ws.send_json({
        "type": "host_heartbeat_ack",
        "at": datetime.now(timezone.utc).isoformat(),
    })


def websocket_payload_within_limit(payload: str | bytes) -> bool:
    if isinstance(payload, bytes):
        return len(payload) <= MAX_WS_BINARY_BYTES
    if isinstance(payload, str):
        return len(payload.encode("utf-8")) <= MAX_WS_TEXT_BYTES
    return False


def websocket_origin_allowed(origin: str | None) -> bool:
    """Validate browser Origin against configured CORS origins; native clients may omit it."""
    if not origin:
        return True
    parsed = urlsplit(origin)
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or parsed.username or parsed.password or parsed.path not in {"", "/"}
            or parsed.query or parsed.fragment):
        return False
    return origin.rstrip("/") in {value.rstrip("/") for value in [settings.public_base_url, *settings.cors_list] if value}

def validate_clipboard(event: dict) -> bool:
    value = event.get("text")
    return isinstance(value, str) and len(value) <= MAX_CLIPBOARD_CHARS


def validate_text_event(event: dict) -> bool:
    value = event.get("text", "")
    key = event.get("key")
    if key is not None:
        return key in {"Enter", "Backspace", "Tab", "Escape"} and value == ""
    return isinstance(value, str) and 0 < len(value) <= 2048 and all(
        ord(char) >= 32 or char in "\n\r\t" for char in value
    )


def validate_control(event: dict) -> bool:
    kind = event.get("event")
    if kind == "screen_quality":
        return set(event) == {"type", "event", "quality"} and event.get("quality") in {"auto", "low_data"}
    if kind == "monitor_list":
        return set(event) == {"type", "event"}
    if kind == "monitor_set":
        return set(event) == {"type", "event", "index"} and type(event.get("index")) is int and 0 <= event["index"] <= 16
    if kind == "input_lock":
        timeout = event.get("timeout_seconds", 90)
        return (set(event).issubset({"type", "event", "enabled", "timeout_seconds"})
                and type(event.get("enabled")) is bool and type(timeout) is int and 15 <= timeout <= 120)
    if kind == "host_action":
        return set(event) == {"type", "event", "action"} and event.get("action") in {"lock", "sleep", "restart"}
    if kind == "shortcut":
        return set(event) == {"type", "event", "name"} and event.get("name") in {"copy", "paste", "alt_tab", "show_desktop", "escape"}

    if kind == "privacy_screen":
        allowed = {"event", "enabled", "mode"}
        return (set(event) in (allowed, allowed | {"type"})
                and type(event.get("enabled")) is bool and event.get("mode") in {"black", "banner"})
    if kind == "mouse_move":
        try:
            x, y = float(event.get("x")), float(event.get("y"))
            return math.isfinite(x) and math.isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1
        except (TypeError, ValueError):
            return False
    if kind in ("mouse_down", "mouse_up"):
        return event.get("button") in (0, 1, 2)
    if kind in ("key_down", "key_up"):
        key = event.get("key")
        return isinstance(key, str) and 0 < len(key) <= 32
    if kind == "text_input":
        value = event.get("text")
        return isinstance(value, str) and 0 < len(value) <= 4096
    if kind == "mouse_scroll":
        try:
            dx, dy = float(event.get("deltaX", 0)), float(event.get("deltaY", 0))
            return math.isfinite(dx) and math.isfinite(dy) and abs(dx) <= 2400 and abs(dy) <= 2400
        except (TypeError, ValueError):
            return False
    if kind in {"workflow_replay", "workflow_resume"}:
        return set(event.keys()).issubset({"type", "event"})
    return False

def validate_recording_library_control(event: dict) -> bool:
    kind = event.get("type")
    if kind == "recording_list":
        return set(event) == {"type"}
    filename = event.get("filename")
    if not isinstance(filename, str) or not __import__("re").fullmatch(r"session_[A-Za-z0-9_.-]+\.mp4", filename):
        return False
    if kind == "recording_delete":
        return set(event) == {"type", "filename"}
    if kind == "recording_download_chunk":
        offset = event.get("offset", 0)
        length = event.get("length", 131072)
        return (type(offset) is int and offset >= 0 and type(length) is int
                and 1 <= length <= 262144
                and set(event).issubset({"type", "filename", "offset", "length"}))
    if kind == "recording_convert_workflow":
        return set(event) == {"type", "filename"}
    return False


def validate_workflow_export(event: dict) -> bool:
    """Bound authenticated host-to-viewer workflow export frames."""
    import re
    kind = event.get("type")
    if kind == "workflow_convert_error":
        detail = event.get("detail")
        return set(event) == {"type", "detail"} and isinstance(detail, str) and len(detail) <= 200
    export_id = event.get("export_id")
    if not isinstance(export_id, str) or not re.fullmatch(r"[0-9a-f]{24}", export_id):
        return False
    if kind == "workflow_export_start":
        filename, total = event.get("filename"), event.get("total_bytes")
        return (set(event) == {"type", "export_id", "filename", "total_bytes"}
                and isinstance(filename, str) and bool(re.fullmatch(r"workflow_[0-9TZ]+\.json", filename))
                and type(total) is int and 1 <= total <= 2_000_000)
    if kind == "workflow_export_chunk":
        data = event.get("data")
        return (set(event) == {"type", "export_id", "data"}
                and isinstance(data, str) and len(data.encode("utf-8")) <= 40_000)
    if kind == "workflow_export_end":
        return set(event) == {"type", "export_id"}
    return False


def validate_recording_control(event: dict) -> bool:
    """Accept only explicit local recording actions with bounded resource settings."""
    action = event.get("action")
    if action == "stop":
        return True
    if action != "start":
        return False
    settings_value = event.get("settings")
    if not isinstance(settings_value, dict) or settings_value.get("save_mode", "local") != "local":
        return False
    duration = settings_value.get("max_duration_seconds", 1800)
    retention = settings_value.get("retention_count", 5)
    storage = settings_value.get("max_storage_mb", 1024)
    return (
        type(duration) is int and 60 <= duration <= 14400
        and type(retention) is int and 1 <= retention <= 100
        and type(storage) is int and 100 <= storage <= 20480
    )


def safe_file_name(value: Any) -> str:
    name = str(value or "").replace("\\x00", "").replace("\\\\", "/").split("/")[-1]
    if not name or name in (".", "..") or len(name) > 180:
        raise ValueError("Invalid file name")
    return name

@app.websocket("/ws/host/{device_id}")
async def host_socket(ws: WebSocket, device_id: str):
    if not websocket_origin_allowed(ws.headers.get("origin")):
        await ws.close(code=4403, reason="WebSocket origin is not allowed")
        return
    await ws.accept()
    db = SessionLocal()
    device = db.scalar(select(Device).where(Device.device_id == device_id))
    explicit_disconnect = False
    try:
        auth = await asyncio.wait_for(ws.receive_json(), timeout=10)
        if (not isinstance(auth, dict) or auth.get("type") != "auth"
                or not isinstance(auth.get("secret"), str) or not device
                or not verify_secret(device.secret_hash, auth["secret"])):
            await ws.close(code=4401)
            return
        previous_host = await hub.register_host(device_id, ws)
        if previous_host is not None and previous_host is not ws:
            try:
                await previous_host.close(code=1012, reason="Host agent reconnected")
            except Exception:
                pass
        device.online = True
        db.commit()
        ice_servers = await asyncio.to_thread(resolve_ice_servers)
        await ws.send_json({"type":"connected","device_id":device_id,"ice_servers":ice_servers})
        await hub.relay(device_id, ws, json.dumps({"type":"host_online"}))
        # A viewer may already be waiting while this host reconnects.
        if hub.viewers.get(device_id):
            owners = hub.viewer_owners.get(device_id, {})
            waiting_viewer_id = next(iter(owners.values()), "unknown")
            await ws.send_json({"type":"viewer_joined", "viewer_id": str(waiting_viewer_id)})
        while True:
            packet = await asyncio.wait_for(
                ws.receive(), timeout=HOST_HEARTBEAT_TIMEOUT_SECONDS
            )
            raw = packet.get("bytes") if packet.get("bytes") is not None else packet.get("text")
            if raw is None or not websocket_payload_within_limit(raw):
                continue
            if isinstance(raw, bytes):
                await hub.relay(device_id, ws, raw)
                continue
            try:
                event = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if not isinstance(kind, str):
                continue
            if kind == "host_heartbeat":
                await acknowledge_host_heartbeat(ws)
                continue
            if kind == "host_disconnected":
                explicit_disconnect = True
                await hub.relay(device_id, ws, json.dumps({"type":"host_disconnected"}))
                await hub.terminate_viewer(device_id)
                break
            elif kind == "host_approved":
                hub.approved.add(device_id)
                audit(db, "session.host_approved", device.owner_id, device_id)
                await hub.relay(device_id, ws, raw)
            elif kind == "host_denied":
                hub.approved.discard(device_id)
                await hub.relay(device_id, ws, raw)
            elif kind in ("clipboard_ack", "privacy_screen_ack", "recording_status", "recording_list_result", "recording_deleted", "recording_chunk_result", "recording_error") and hub.is_approved(device_id):
                await hub.relay(device_id, ws, raw)
            elif kind in ("screen_quality_ack", "monitor_list", "monitor_set_ack", "input_lock_ack", "host_action_ack") and hub.is_approved(device_id):
                await hub.relay(device_id, ws, raw)
            elif kind in ("workflow_export_start", "workflow_export_chunk", "workflow_export_end", "workflow_convert_error") and hub.is_approved(device_id):
                if validate_workflow_export(event):
                    await hub.relay(device_id, ws, raw)
            elif kind == "recording_control" and hub.is_approved(device_id):
                if validate_recording_control(event):
                    audit(db, "recording." + str(event.get("action")) + "_requested", device.owner_id, device_id)
                    await hub.relay(device_id, ws, raw)
            elif kind == "clipboard_paste" and hub.is_approved(device_id):
                if validate_clipboard(event):
                    audit(db, "clipboard.pasted", device.owner_id, device_id, f"characters={len(event['text'])}")
                    await hub.relay(device_id, ws, raw)
            elif kind == "text" and hub.is_approved(device_id):
                if validate_text_event(event):
                    await hub.relay(device_id, ws, raw)
            elif kind == "telemetry" and hub.is_approved(device_id):
                try:
                    fps = float(event.get("fps", 0))
                    ping = event.get("ping_ms")
                    ping_ms = None if ping is None else float(ping)
                    upload = float(event.get("upload_kbps", 0))
                    download = float(event.get("download_kbps", 0))
                    if not (0 <= fps <= 120 and 0 <= upload <= 10000000 and 0 <= download <= 10000000):
                        continue
                    if ping_ms is not None and not (0 <= ping_ms <= 60000):
                        continue
                except (TypeError, ValueError):
                    continue
                payload = {"type":"telemetry","fps":fps,"ping_ms":ping_ms,"upload_kbps":upload,"download_kbps":download}
                await hub.relay(device_id, ws, json.dumps(payload))
            elif kind in ("audio_call_offer", "audio_call_answer", "audio_call_ice", "audio_call_hangup", "audio_call_host_mute", "audio_call_error", "audio_call_rejected", "workflow_replay_status") and hub.is_approved(device_id):
                await hub.relay(device_id, ws, raw)
            elif kind == "clipboard_update" and hub.is_approved(device_id):
                if validate_clipboard(event):
                    audit(db, "clipboard.relayed", device.owner_id, device_id, f"characters={len(event['text'])}")
                    await hub.relay(device_id, ws, raw)
            elif kind and kind.startswith("transfer_") and hub.is_approved(device_id):
                # File bytes are opaque relay payloads: no server-side disk or transfer state.
                transfer_id = str(event.get("transfer_id", ""))
                if not (16 <= len(transfer_id) <= 64) or any(c not in "0123456789abcdefABCDEF-" for c in transfer_id):
                    continue
                if kind == "transfer_chunk":
                    try:
                        import base64
                        chunk = base64.b64decode(event.get("data", ""), validate=True)
                    except Exception:
                        continue
                    if not 1 <= len(chunk) <= 1024 * 1024:
                        continue
                    if not isinstance(event.get("offset"), int) or event["offset"] < 0:
                        continue
                elif kind == "transfer_init":
                    try:
                        size = int(event.get("total_size", 0))
                        chunk_size = int(event.get("chunk_size", 0))
                    except (TypeError, ValueError):
                        continue
                    if not 0 < size <= MAX_FILE_BYTES or not 256 * 1024 <= chunk_size <= 1024 * 1024:
                        continue
                await hub.relay(device_id, ws, raw)
    except (WebSocketDisconnect, asyncio.TimeoutError, OSError):
        # Network resets (including Windows WinError 64 on the client) are normal
        # disconnects; the host agent reconnects with bounded backoff.
        pass
    except (ValueError, TypeError):
        await ws.close(code=4401, reason="Malformed host authentication frame")
    except RuntimeError as exc:
        if "disconnect message has been received" not in str(exc):
            raise
    finally:
        # Removal and identity check are atomic under the Hub lock.
        was_current_host = await hub.remove_host(device_id, ws)
        # A replaced/stale socket must not mark the newer host connection offline.
        if device and was_current_host:
            if not explicit_disconnect:
                await hub.relay(device_id, ws, json.dumps({"type":"host_offline"}))
            device.online = False
            db.commit()
            db.add(AuditEvent(user_id=device.owner_id,device_id=device_id,action="host.disconnected"))
            db.commit()
        db.close()

@app.websocket("/ws/viewer/{device_id}")
async def viewer_socket(ws: WebSocket, device_id: str):
    if not websocket_origin_allowed(ws.headers.get("origin")):
        await ws.close(code=4403, reason="WebSocket origin is not allowed")
        return
    await ws.accept()
    logger.info("viewer websocket opened device=%s", device_id)
    await ws.send_json({"type":"relay_ready"})
    db = SessionLocal()
    registered = False
    user_id = None
    try:
        auth = await asyncio.wait_for(ws.receive_json(), timeout=10)
        if not isinstance(auth, dict) or auth.get("type") != "auth":
            logger.warning("viewer auth rejected device=%s reason=invalid_handshake_frame", device_id)
            await ws.close(code=4401, reason="Invalid viewer authentication frame")
            return
        logger.info("viewer auth frame received device=%s", device_id)
        payload = read_token(auth["session_token"]) if isinstance(auth.get("session_token"), str) else {}
        subject_value = payload.get("sub")
        if not isinstance(subject_value, str):
            await ws.close(code=4401)
            return
        subject = subject_value.split(":")
        if len(subject) != 3 or subject[0] != "viewer" or subject[2] != device_id:
            await ws.close(code=4401)
            return
        try:
            user_id = int(subject[1])
        except (TypeError, ValueError):
            await ws.close(code=4401)
            return
        device = db.scalar(select(Device).where(Device.device_id == device_id))
        user = db.get(User, user_id)
        if not device or not user or not user.active:
            await ws.close(code=4404)
            return
        user_role = payload.get("role")
        if user_role not in {"admin", "technician", "read_only"} or user_role != user.role:
            await ws.close(code=4401, reason="Viewer session role is no longer valid")
            return
        registered, active_count, total_count, previous_viewer = await hub.register_viewer(device_id, ws, settings.max_concurrent_sessions, user_id)
        if not registered:
            logger.warning("viewer rejected device=%s active_count=%s total_count=%s", device_id, active_count, total_count)
            await ws.send_json({"type":"viewer_rejected","code":4429,"detail":"Another authenticated viewer owns this device session"})
            await ws.close(code=4429, reason="Device session belongs to another viewer")
            return
        if previous_viewer is not None:
            try:
                await previous_viewer.close(code=1012, reason="Viewer session resumed on a new connection")
            except (WebSocketDisconnect, OSError, RuntimeError):
                logger.debug("Previous viewer socket already closed device=%s", device_id)
            logger.info("viewer session reclaimed device=%s user_id=%s", device_id, user_id)
        logger.info("viewer registered device=%s active_count=%s total_count=%s", device_id, active_count, total_count)
        await ws.send_json({"type":"viewer_connected","device_online":device_id in hub.hosts})
        host_socket = hub.hosts.get(device_id)
        if host_socket is not None:
            try:
                await host_socket.send_json({"type": "viewer_joined", "viewer_id": str(user_id)})
                logger.info("viewer_joined delivered to host device=%s", device_id)
            except (WebSocketDisconnect, OSError, RuntimeError):
                logger.exception("viewer_joined delivery failed device=%s", device_id)
                await ws.send_json({"type": "host_offline"})
        else:
            logger.warning("viewer registered without a connected host device=%s", device_id)
        while True:
            packet = await ws.receive()
            raw = packet.get("bytes") if packet.get("bytes") is not None else packet.get("text")
            if raw is None or not websocket_payload_within_limit(raw):
                continue
            if isinstance(raw, bytes):
                # Viewer binary uploads are not accepted; screen frames flow host -> viewer.
                continue
            try:
                event = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if not isinstance(kind, str):
                continue
            if kind == "viewer_end":
                hub.approved.discard(device_id)
                active_host = hub.hosts.get(device_id)
                if active_host is not None:
                    try:
                        await active_host.send_json({"type": "viewer_left"})
                    except (WebSocketDisconnect, OSError, RuntimeError):
                        logger.warning("viewer_left delivery failed device=%s", device_id, exc_info=True)
                await hub.remove_viewer(device_id, ws)
                registered = False
                await ws.send_json({"type": "session_ended"})
                break
            elif kind == "heartbeat":
                await ws.send_json({"type":"heartbeat_ack","at":datetime.now(timezone.utc).isoformat(),
                                    "device_online":device_id in hub.hosts})
            elif kind == "control":
                if user_role != "read_only" and hub.is_approved(device_id) and validate_control(event):
                    await hub.relay(device_id, ws, raw)
            elif kind == "recording_control" and user_role != "read_only":
                if not hub.is_approved(device_id):
                    await ws.send_json({"type":"input_pending","operation":"recording","detail":"Waiting for host approval"})
                elif validate_recording_control(event):
                    audit(db, "recording." + str(event.get("action")) + "_requested", user_id, device_id)
                    await hub.relay(device_id, ws, raw)
            elif kind in ("recording_list", "recording_delete", "recording_download_chunk") and user_role != "read_only":
                if not hub.is_approved(device_id):
                    await ws.send_json({"type":"input_pending","operation":"recording","detail":"Waiting for host approval"})
                elif validate_recording_library_control(event):
                    audit(db, "recording." + kind + "_requested", user_id, device_id)
                    await hub.relay(device_id, ws, raw)
            elif kind == "recording_convert_workflow" and user_role != "read_only":
                if not hub.is_approved(device_id):
                    await ws.send_json({"type":"input_pending","operation":"recording","detail":"Waiting for host approval"})
                elif validate_recording_library_control(event):
                    audit(db, "recording.workflow_conversion_requested", user_id, device_id)
                    await hub.relay(device_id, ws, raw)
            elif kind == "clipboard_paste" and user_role != "read_only":
                if not hub.is_approved(device_id):
                    await ws.send_json({"type":"input_pending","operation":"clipboard","detail":"Waiting for host approval"})
                elif validate_clipboard(event):
                    audit(db, "clipboard.pasted", user_id, device_id, f"characters={len(event['text'])}")
                    await hub.relay(device_id, ws, raw)
            elif kind == "text" and user_role != "read_only":
                if not hub.is_approved(device_id):
                    await ws.send_json({"type":"input_pending","operation":"text","detail":"Waiting for host approval"})
                elif validate_text_event(event):
                    await hub.relay(device_id, ws, raw)
            elif kind in ("audio_call_offer", "audio_call_answer", "audio_call_ice", "audio_call_hangup", "audio_call_host_mute", "audio_call_error", "audio_call_rejected", "workflow_replay_status") and hub.is_approved(device_id):
                await hub.relay(device_id, ws, raw)
            elif kind == "clipboard_update" and hub.is_approved(device_id):
                if validate_clipboard(event):
                    audit(db, "clipboard.relayed", user_id, device_id, f"characters={len(event['text'])}")
                    await hub.relay(device_id, ws, raw)
            elif kind and kind.startswith("transfer_") and hub.is_approved(device_id):
                transfer_id = str(event.get("transfer_id", ""))
                if not (16 <= len(transfer_id) <= 64) or any(c not in "0123456789abcdefABCDEF-" for c in transfer_id):
                    continue
                if kind == "transfer_chunk":
                    try:
                        import base64
                        chunk = base64.b64decode(event.get("data", ""), validate=True)
                    except Exception:
                        continue
                    if not 1 <= len(chunk) <= MAX_FILE_CHUNK_BYTES or not isinstance(event.get("offset"), int) or event["offset"] < 0:
                        continue
                elif kind == "transfer_init":
                    try:
                        size = int(event.get("total_size", 0))
                        chunk_size = int(event.get("chunk_size", 0))
                    except (TypeError, ValueError):
                        continue
                    if not 0 < size <= MAX_FILE_BYTES or not 256 * 1024 <= chunk_size <= 1024 * 1024:
                        continue
                    event["name"] = safe_file_name(event.get("name"))
                    raw = json.dumps(event)
                await hub.relay(device_id, ws, raw)
    except (WebSocketDisconnect, OSError):
        pass
    except RuntimeError as exc:
        if "disconnect message has been received" not in str(exc):
            raise
    except asyncio.TimeoutError:
        await ws.close(code=4408)
    except Exception:
        await ws.close(code=4401)
    finally:
        if registered:
            # Keep the owner reservation for same-user reconnect, but terminate the
            # approved control session so host overlays/recorders are always cleaned up.
            detached = await hub.detach_viewer(device_id, ws)
            if detached:
                hub.approved.discard(device_id)
                active_host = hub.hosts.get(device_id)
                if active_host is not None:
                    try:
                        await active_host.send_json({"type": "viewer_left"})
                    except (WebSocketDisconnect, OSError, RuntimeError):
                        logger.warning("viewer disconnect cleanup delivery failed device=%s", device_id, exc_info=True)
                logger.info("viewer disconnected; approved session cleanup sent device=%s user_id=%s", device_id, user_id)
        db.close()

@app.get("/")
def index():
    file = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
    if file.exists():
        return FileResponse(file)
    return {"service":"Remote Desk Pro","docs":"/docs"}

@app.get("/host-simulator", include_in_schema=False)
@app.get("/host-simulator/", include_in_schema=False)
def browser_host_simulator():
    """Serve the SPA entry point for the isolated mobile browser-host route."""
    frontend_index = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
    if not frontend_index.is_file():
        raise HTTPException(503, "Frontend build is not available")
    return FileResponse(frontend_index)

@app.get("/api/download/agent", include_in_schema=False)
@app.get("/download/agent", include_in_schema=False)
def download_agent():
    agent_path = Path(__file__).parent / "downloads" / "RemoteDeskPro-Agent.exe"
    if not agent_path.is_file():
        raise HTTPException(503, "Windows agent download is not available on this deployment")
    return FileResponse(
        agent_path,
        media_type="application/vnd.microsoft.portable-executable",
        filename="RemoteDeskPro-Agent.exe",
        headers={"Cache-Control": "public, max-age=300"},
    )

frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if frontend_dist.is_dir() and (frontend_dist / "index.html").is_file():
    # Register last so API/download routes keep precedence; Vite assets and SPA paths
    # are served from the exact build directory copied into the Render image.
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True, check_dir=True), name="frontend")
