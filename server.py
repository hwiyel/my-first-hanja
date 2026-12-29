"""나의 첫 그림 한자 사전 — 가족용 동기화 백엔드 (Flask + SQLite).

kids-study-chart와 같은 방식: 개인 서버(NAS·홈서버·VPS)에 Docker로 띄워
가족 공용 PIN으로 로그인하고, 아이 프로필별로 진도를 SQLite에 저장한다.

- GET  /                              -> index.html
- GET  /api/health                    -> {"ok": true, "app": "my-first-hanja"}
- POST /api/login        {pin}        -> 세션 쿠키 발급 (시도 횟수 제한 있음)
- POST /api/logout                    -> 세션 삭제
- GET  /api/session                   -> {"authenticated": bool, "must_change_pin": bool}
- POST /api/pin/change   {current_pin, new_pin}
- GET  /api/profiles                  -> 프로필 목록 (외운 글자 수 포함)
- POST /api/profiles     {name, emoji, color}
- PATCH /api/profiles/<id> {name, emoji, color}
- DELETE /api/profiles/<id> {pin}     -> PIN 재확인 필요, 진도도 함께 삭제
- GET  /api/profiles/<id>/progress    -> {"state": {...}|null, "version": N, "updated_at": ...}
- PUT  /api/profiles/<id>/progress    {state, base_version}
    base_version이 서버 버전과 다르면 409와 현재 상태를 돌려준다(오래된 저장이
    최신 진도를 덮지 않게). 클라이언트는 병합 후 다시 저장한다.

가족 PIN은 평문으로 저장하지 않는다. PBKDF2-HMAC-SHA256 해시(랜덤 솔트)로
저장하고, 세션 토큰도 해시로만 저장한다. 기본 PIN은 0000이며, 바꾸기 전에는
PIN 변경·로그아웃 외의 API를 사용할 수 없다.
세션 쿠키는 HTTPS 요청(또는 X-Forwarded-Proto: https)에서 Secure로 발급되며,
환경변수 COOKIE_SECURE=1로 강제할 수 있다.

DB 파일 경로는 환경변수 DB_PATH로 바꿀 수 있다. (기본값: /data/hanja_dict.db)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, UnsupportedMediaType
from werkzeug.middleware.proxy_fix import ProxyFix

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB_PATH = "/data/hanja_dict.db"
DEFAULT_PIN = "0000"
SESSION_COOKIE = "hanja_session"
SESSION_DAYS = 30
MAX_STATE_BYTES = 512 * 1024
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_SEC = 300
KST = timezone(timedelta(hours=9))

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024


def _trusted_proxy_hops() -> int:
    try:
        return max(0, int(os.environ.get("TRUSTED_PROXY_HOPS", "0").strip()))
    except ValueError:
        return 0


TRUSTED_PROXY_HOPS = _trusted_proxy_hops()
if TRUSTED_PROXY_HOPS:
    # 명시한 프록시 단계만 신뢰한다. x_host는 신뢰하지 않는다.
    app.wsgi_app = ProxyFix(
        app.wsgi_app, x_for=TRUSTED_PROXY_HOPS, x_proto=TRUSTED_PROXY_HOPS, x_host=0
    )

_DB_INIT_LOCK = threading.RLock()
_DB_READY: set[str] = set()


def db_path() -> str:
    return os.environ.get("DB_PATH", DEFAULT_DB_PATH)


def now_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def init_db() -> None:
    path = db_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                emoji TEXT NOT NULL DEFAULT '🐣',
                color TEXT NOT NULL DEFAULT '#F59E0B',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS progress (
                profile_id INTEGER PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
                state_json TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                expires_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS login_failures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ip TEXT NOT NULL,
                failed_at REAL NOT NULL,
                scope TEXT NOT NULL DEFAULT 'login'
            );
            CREATE INDEX IF NOT EXISTS idx_login_failures_ip_time
                ON login_failures(ip, failed_at);
            """
        )
        cols = {row[1] for row in conn.execute("PRAGMA table_info(login_failures)")}
        if "scope" not in cols:
            conn.execute(
                "ALTER TABLE login_failures ADD COLUMN scope TEXT NOT NULL DEFAULT 'login'"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_login_failures_scope_ip_time "
            "ON login_failures(scope, ip, failed_at)"
        )
        conn.commit()
    finally:
        conn.close()


def ensure_db() -> None:
    path = os.path.abspath(db_path())
    if path in _DB_READY:
        return
    with _DB_INIT_LOCK:
        if path not in _DB_READY:
            init_db()
            _DB_READY.add(path)


def connect() -> sqlite3.Connection:
    ensure_db()
    conn = sqlite3.connect(db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# ---------------------------------------------------------------- PIN / 세션

def _hash_pin(pin: str) -> dict:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 200_000)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": 200_000}


def _verify_pin_record(pin: str, record: dict) -> bool:
    try:
        digest = hashlib.pbkdf2_hmac(
            "sha256", pin.encode(), bytes.fromhex(record["salt"]), int(record["iterations"])
        )
    except (KeyError, ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), record.get("hash", ""))


def _pin_record(conn) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key='pin_hash'").fetchone()
    if row:
        return json.loads(row["value"])
    record = _hash_pin(DEFAULT_PIN)
    conn.execute(
        "INSERT INTO settings(key, value) VALUES('pin_hash', ?)", (json.dumps(record),)
    )
    conn.commit()
    return record


def pin_matches(conn, pin) -> bool:
    return isinstance(pin, str) and _verify_pin_record(pin, _pin_record(conn))


def pin_is_default(conn) -> bool:
    return _verify_pin_record(DEFAULT_PIN, _pin_record(conn))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO sessions(token_hash, created_at, expires_at) VALUES(?, ?, ?)",
        (_token_hash(token), now_iso(), time.time() + SESSION_DAYS * 86400),
    )
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
    conn.commit()
    return token


def current_session_hash(conn):
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return None
    row = conn.execute(
        "SELECT token_hash, expires_at FROM sessions WHERE token_hash=?",
        (_token_hash(token),),
    ).fetchone()
    if not row or row["expires_at"] < time.time():
        return None
    return row["token_hash"]


def require_auth(conn):
    """인증됐으면 None, 아니면 401 응답을 돌려준다."""
    if current_session_hash(conn) is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return None


def require_pin_changed(conn):
    """인증 + 기본 PIN 변경 완료를 요구한다. PIN 변경/로그아웃에는 쓰지 않는다."""
    denied = require_auth(conn)
    if denied:
        return denied
    if pin_is_default(conn):
        return jsonify({"ok": False, "error": "must_change_pin", "must_change_pin": True}), 403
    return None


def cookie_secure() -> bool:
    forced = os.environ.get("COOKIE_SECURE", "").strip().lower()
    if forced in ("1", "true", "yes", "on"):
        return True
    # TRUSTED_PROXY_HOPS가 켜진 경우 ProxyFix가 X-Forwarded-Proto를
    # request.is_secure에 반영한다. 꺼진 경우 전달 헤더는 신뢰하지 않는다.
    return bool(request.is_secure)


def client_ip() -> str:
    return request.remote_addr or "unknown"


def _prune_login_failures(conn, ip: str, now: float, scope: str) -> None:
    conn.execute(
        "DELETE FROM login_failures WHERE scope=? AND ip=? AND failed_at <= ?",
        (scope, ip, now - LOGIN_WINDOW_SEC),
    )


def login_rate_limited(conn, ip: str, scope: str = "login") -> bool:
    """실패 기록을 SQLite에 두어 Gunicorn worker끼리 제한을 공유한다.

    scope별로 분리해 로그인 잠금과 PIN 재확인 잠금이 서로를 막지 않는다.
    """
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        _prune_login_failures(conn, ip, now, scope)
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM login_failures WHERE scope=? AND ip=?",
            (scope, ip),
        ).fetchone()
        conn.commit()
        return row["n"] >= LOGIN_MAX_FAILS
    except Exception:
        conn.rollback()
        raise


def record_login_fail(conn, ip: str, scope: str = "login") -> None:
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        _prune_login_failures(conn, ip, now, scope)
        conn.execute(
            "INSERT INTO login_failures(ip, failed_at, scope) VALUES(?, ?, ?)",
            (ip, now, scope),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def clear_login_fails(conn, ip: str, scope: str = "login") -> None:
    conn.execute("DELETE FROM login_failures WHERE scope=? AND ip=?", (scope, ip))
    conn.commit()


# ---------------------------------------------------------------- 공통

@app.after_request
def add_headers(resp):
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    return resp


@app.before_request
def check_origin():
    # 쿠키 인증 + 상태 변경 요청: 다른 출처에서 온 요청은 막는다 (CSRF 방지)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("Origin")
        if origin:
            host = request.headers.get("Host", "")
            origin_host = re.sub(r"^https?://", "", origin).rstrip("/")
            if origin_host != host:
                return jsonify({"ok": False, "error": "bad_origin"}), 403
    return None


@app.errorhandler(BadRequest)
@app.errorhandler(UnsupportedMediaType)
def bad_request(_exc):
    return jsonify({"ok": False, "error": "bad_request"}), 400


@app.errorhandler(RequestEntityTooLarge)
def too_large(_exc):
    return jsonify({"ok": False, "error": "too_large"}), 413


def json_body() -> dict:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _is_int_list(value) -> bool:
    return isinstance(value, list) and all(
        isinstance(v, int) and not isinstance(v, bool) for v in value
    )


def valid_state(state) -> bool:
    """클라이언트 serializeState() 형태를 검증한다. 모르는 키는 허용한다."""
    if not isinstance(state, dict):
        return False
    for key in ("learned", "starred", "wrongIds"):
        if key in state and not _is_int_list(state[key]):
            return False
    if "srs" in state:
        if not isinstance(state["srs"], dict):
            return False
        for entry in state["srs"].values():
            if not isinstance(entry, dict):
                return False
            if "stage" in entry and (
                not isinstance(entry["stage"], int) or isinstance(entry["stage"], bool)
            ):
                return False
            if "due" in entry and not isinstance(entry["due"], str):
                return False
    for key in ("bestScore", "speed"):
        if key in state and (
            not isinstance(state[key], (int, float)) or isinstance(state[key], bool)
        ):
            return False
    if "sfxOn" in state and not isinstance(state["sfxOn"], bool):
        return False
    if "designTheme" in state and not isinstance(state["designTheme"], str):
        return False
    if "streak" in state:
        streak = state["streak"]
        if not isinstance(streak, dict):
            return False
        if "lastDate" in streak and not isinstance(streak["lastDate"], str):
            return False
        if "count" in streak and (
            not isinstance(streak["count"], int) or isinstance(streak["count"], bool)
        ):
            return False
    if "daily" in state:
        daily = state["daily"]
        if not isinstance(daily, dict):
            return False
        if "date" in daily and not isinstance(daily["date"], str):
            return False
        if "ids" in daily and not _is_int_list(daily["ids"]):
            return False
    return True


def parse_state_json(raw):
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def profile_dict(conn, row) -> dict:
    learned = 0
    prog = conn.execute(
        "SELECT state_json, updated_at FROM progress WHERE profile_id=?", (row["id"],)
    ).fetchone()
    updated_at = None
    if prog:
        updated_at = prog["updated_at"]
        parsed = parse_state_json(prog["state_json"])
        if parsed is not None and isinstance(parsed.get("learned"), list):
            learned = len(parsed["learned"])
    return {
        "id": row["id"],
        "name": row["name"],
        "emoji": row["emoji"],
        "color": row["color"],
        "created_at": row["created_at"],
        "learned_count": learned,
        "updated_at": updated_at,
    }


def clean_profile_fields(body: dict, partial: bool = False):
    fields = {}
    if not partial or "name" in body:
        name = str(body.get("name", "")).strip()
        if not name or len(name) > 20:
            return None
        fields["name"] = name
    if "emoji" in body:
        emoji = str(body.get("emoji", "")).strip()
        if not emoji or len(emoji) > 8:
            return None
        fields["emoji"] = emoji
    if "color" in body:
        color = str(body.get("color", "")).strip()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            return None
        fields["color"] = color
    return fields


# ---------------------------------------------------------------- 라우트

@app.get("/")
def index():
    return send_from_directory(BASE_DIR, "index.html")


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "app": "my-first-hanja"})


@app.post("/api/login")
def login():
    ip = client_ip()
    conn = connect()
    try:
        if login_rate_limited(conn, ip):
            return jsonify({"ok": False, "error": "too_many_attempts"}), 429
        if not pin_matches(conn, json_body().get("pin")):
            record_login_fail(conn, ip)
            return jsonify({"ok": False, "error": "wrong_pin"}), 401
        clear_login_fails(conn, ip)
        token = create_session(conn)
        must_change = pin_is_default(conn)
        resp = jsonify({
            "ok": True,
            "pin_is_default": must_change,
            "must_change_pin": must_change,
        })
        resp.set_cookie(
            SESSION_COOKIE, token,
            max_age=SESSION_DAYS * 86400,
            httponly=True, samesite="Lax", path="/", secure=cookie_secure(),
        )
        return resp
    finally:
        conn.close()


@app.post("/api/logout")
def logout():
    conn = connect()
    try:
        token_hash = current_session_hash(conn)
        if token_hash:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
            conn.commit()
        resp = jsonify({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/", secure=cookie_secure(), httponly=True, samesite="Lax")
        return resp
    finally:
        conn.close()


@app.get("/api/session")
def session():
    conn = connect()
    try:
        authed = current_session_hash(conn) is not None
        must_change = pin_is_default(conn) if authed else None
        return jsonify({
            "ok": True,
            "authenticated": authed,
            "pin_is_default": must_change,
            "must_change_pin": must_change,
        })
    finally:
        conn.close()


@app.post("/api/pin/change")
def change_pin():
    conn = connect()
    try:
        denied = require_auth(conn)
        if denied:
            return denied
        ip = client_ip()
        if login_rate_limited(conn, ip, scope="change_pin"):
            return jsonify({"ok": False, "error": "too_many_attempts"}), 429
        body = json_body()
        if not pin_matches(conn, body.get("current_pin")):
            record_login_fail(conn, ip, scope="change_pin")
            return jsonify({"ok": False, "error": "wrong_pin"}), 401
        clear_login_fails(conn, ip, scope="change_pin")
        new_pin = body.get("new_pin")
        if not isinstance(new_pin, str) or not re.fullmatch(r"\d{4,8}", new_pin):
            return jsonify({"ok": False, "error": "pin_must_be_4_to_8_digits"}), 400
        if new_pin == DEFAULT_PIN:
            return jsonify({"ok": False, "error": "pin_must_not_be_default"}), 400
        conn.execute(
            "INSERT INTO settings(key, value) VALUES('pin_hash', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(_hash_pin(new_pin)),),
        )
        # 다른 기기의 세션은 끊고 현재 세션만 유지한다
        keep = current_session_hash(conn)
        conn.execute("DELETE FROM sessions WHERE token_hash != ?", (keep,))
        conn.commit()
        return jsonify({"ok": True, "pin_is_default": False, "must_change_pin": False})
    finally:
        conn.close()


@app.get("/api/profiles")
def list_profiles():
    conn = connect()
    try:
        denied = require_pin_changed(conn)
        if denied:
            return denied
        rows = conn.execute("SELECT * FROM profiles ORDER BY id").fetchall()
        return jsonify({"ok": True, "profiles": [profile_dict(conn, r) for r in rows]})
    finally:
        conn.close()


@app.post("/api/profiles")
def create_profile():
    conn = connect()
    try:
        denied = require_pin_changed(conn)
        if denied:
            return denied
        fields = clean_profile_fields(json_body())
        if fields is None:
            return jsonify({"ok": False, "error": "invalid_profile"}), 400
        cur = conn.execute(
            "INSERT INTO profiles(name, emoji, color, created_at) VALUES(?, ?, ?, ?)",
            (fields["name"], fields.get("emoji", "🐣"), fields.get("color", "#F59E0B"), now_iso()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM profiles WHERE id=?", (cur.lastrowid,)).fetchone()
        return jsonify({"ok": True, "profile": profile_dict(conn, row)}), 201
    finally:
        conn.close()


@app.patch("/api/profiles/<int:profile_id>")
def update_profile(profile_id: int):
    conn = connect()
    try:
        denied = require_pin_changed(conn)
        if denied:
            return denied
        fields = clean_profile_fields(json_body(), partial=True)
        if not fields:
            return jsonify({"ok": False, "error": "invalid_profile"}), 400
        assignments = ", ".join(f"{k}=?" for k in fields)
        cur = conn.execute(
            f"UPDATE profiles SET {assignments} WHERE id=?",
            (*fields.values(), profile_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"ok": False, "error": "not_found"}), 404
        row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        return jsonify({"ok": True, "profile": profile_dict(conn, row)})
    finally:
        conn.close()


@app.delete("/api/profiles/<int:profile_id>")
def delete_profile(profile_id: int):
    conn = connect()
    try:
        denied = require_pin_changed(conn)
        if denied:
            return denied
        ip = client_ip()
        if login_rate_limited(conn, ip, scope="delete_profile"):
            return jsonify({"ok": False, "error": "too_many_attempts"}), 429
        if not pin_matches(conn, json_body().get("pin")):
            record_login_fail(conn, ip, scope="delete_profile")
            return jsonify({"ok": False, "error": "wrong_pin"}), 401
        clear_login_fails(conn, ip, scope="delete_profile")
        cur = conn.execute("DELETE FROM profiles WHERE id=?", (profile_id,))
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"ok": False, "error": "not_found"}), 404
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.get("/api/profiles/<int:profile_id>/progress")
def get_progress(profile_id: int):
    conn = connect()
    try:
        denied = require_pin_changed(conn)
        if denied:
            return denied
        if not conn.execute("SELECT 1 FROM profiles WHERE id=?", (profile_id,)).fetchone():
            return jsonify({"ok": False, "error": "not_found"}), 404
        row = conn.execute(
            "SELECT state_json, version, updated_at FROM progress WHERE profile_id=?",
            (profile_id,),
        ).fetchone()
        if not row:
            return jsonify({"ok": True, "state": None, "version": 0, "updated_at": None})
        return jsonify({
            "ok": True,
            # 손상된 행이어도 500 대신 state=None으로 돌려 다시 저장할 수 있게 한다.
            "state": parse_state_json(row["state_json"]),
            "version": row["version"],
            "updated_at": row["updated_at"],
        })
    finally:
        conn.close()


@app.put("/api/profiles/<int:profile_id>/progress")
def put_progress(profile_id: int):
    conn = connect()
    try:
        denied = require_pin_changed(conn)
        if denied:
            return denied
        body = json_body()
        state = body.get("state")
        if not valid_state(state):
            return jsonify({"ok": False, "error": "invalid_state"}), 400
        base_version = body.get("base_version")
        # bool은 int의 하위 타입이므로 명시적으로 제외한다.
        if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 0:
            return jsonify({"ok": False, "error": "invalid_base_version"}), 400
        state_json = json.dumps(state, ensure_ascii=False)
        if len(state_json.encode()) > MAX_STATE_BYTES:
            return jsonify({"ok": False, "error": "state_too_large"}), 413

        # 버전 조회와 저장을 한 쓰기 트랜잭션으로 묶어, 동시에 들어온 저장이
        # 같은 base_version으로 둘 다 성공하며 서로를 덮지 않게 한다.
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not conn.execute("SELECT 1 FROM profiles WHERE id=?", (profile_id,)).fetchone():
                conn.rollback()
                return jsonify({"ok": False, "error": "not_found"}), 404
            row = conn.execute(
                "SELECT state_json, version, updated_at FROM progress WHERE profile_id=?",
                (profile_id,),
            ).fetchone()
            current_version = row["version"] if row else 0
            if base_version != current_version:
                conn.rollback()
                return jsonify({
                    "ok": False,
                    "error": "version_conflict",
                    "state": parse_state_json(row["state_json"]) if row else None,
                    "version": current_version,
                    "updated_at": row["updated_at"] if row else None,
                }), 409
            new_version = current_version + 1
            ts = now_iso()
            conn.execute(
                "INSERT INTO progress(profile_id, state_json, version, updated_at) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(profile_id) DO UPDATE SET state_json=excluded.state_json, "
                "version=excluded.version, updated_at=excluded.updated_at",
                (profile_id, state_json, new_version, ts),
            )
            conn.commit()
            return jsonify({"ok": True, "version": new_version, "updated_at": ts})
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


if __name__ == "__main__":
    ensure_db()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8090")))
