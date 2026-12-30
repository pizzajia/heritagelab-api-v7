import hmac
import os
import secrets
import time
from http.client import HTTPException
from backend.services import ai_gateway
from typing import Literal
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, SecretStr
from backend.api.auth import _INSERT_USER
from backend.db import database
from backend.middlewares.auth import get_current_user, get_optional_user, set_session_cookie
from backend.services import personal, session_service
from backend.services.auth_service import hash_password
from backend.utils.response import ok, fail
from backend.utils.time_utils import format_datetime
from backend.utils.rate_limiter import SlidingWindowLimiter

router = APIRouter(prefix="/api/auth")
sends = SlidingWindowLimiter(limit=30, window_seconds=600)
daily = SlidingWindowLimiter(limit=8, window_seconds=86400)
checks = SlidingWindowLimiter(limit=10, window_seconds=60)

def sms_ready():
    return all(os.getenv("SMS_" + k) for k in ("ACCESS_KEY_ID","ACCESS_KEY_SECRET","SIGN_NAME","TEMPLATE_CODE"))

def digest(value):
    return hmac.digest(personal.master(), value.encode(), "sha256").hex()

class Phone(BaseModel):
    phone: str = Field(pattern=r"^1[3-9][0-9]{9}$")
    bind: bool = False

class Verify(Phone):
    code: str = Field(pattern=r"^[0-9]{6}$")

@router.get("/methods")
def methods():
    return ok({"sms": sms_ready(), "personal_keys": True})

@router.post("/sms")
def send(p: Phone, user=Depends(get_optional_user)):
    if p.bind and not user:
        return fail(40102)
    if not sms_ready():
        return fail(40302, message="短信服务尚未开通，请使用账号密码。")
    phone = digest(p.phone)
    purpose = str(user.user_id) if p.bind else "login"
    code = f"{secrets.randbelow(1000000):06d}"
    now = int(time.time())
    with database.transaction(immediate=True) as db:
        db.execute("DELETE FROM account_sms WHERE sent<=?", (now-300,))
        if db.execute("SELECT 1 FROM account_sms WHERE phone=? AND sent>?", (phone,now-60)).fetchone():
            return fail(42901, message="请在 60 秒后再获取验证码。")
        if not daily.allow(phone) or not sends.allow("site"):
            return fail(42901)
        db.execute("INSERT OR REPLACE INTO account_sms VALUES (?,?,?,?,0)",
                   (phone,purpose,digest(phone+purpose+code),now))
    try:
        personal.send_sms(p.phone, code)
    except Exception:
        with database.transaction(immediate=True) as db:
            db.execute("DELETE FROM account_sms WHERE phone=? AND sent=?", (phone,now))
        return fail(50201, message="短信发送失败，请稍后重试。")
    return ok({"expires":300})

@router.post("/phone")
def verify(p: Verify, user=Depends(get_optional_user)):
    if p.bind and not user:
        return fail(40102)
    phone = digest(p.phone)
    purpose = str(user.user_id) if p.bind else "login"
    masked = p.phone[:3]+"****"+p.phone[-4:]
    with database.transaction(immediate=True) as db:
        row = db.execute("SELECT * FROM account_sms WHERE phone=? AND purpose=? AND sent>? AND tries<5",
                         (phone,purpose,int(time.time())-300)).fetchone()
        if not row or not hmac.compare_digest(row["digest"],digest(phone+purpose+p.code)):
            if row:
                db.execute("UPDATE account_sms SET tries=tries+1 WHERE phone=?", (phone,))
            return fail(40001, message="验证码错误或已过期，请重新获取。")
        db.execute("DELETE FROM account_sms WHERE phone=?", (phone,))
        owner = db.execute("SELECT uid FROM account_phone WHERE phone=?", (phone,)).fetchone()
        if p.bind:
            if owner or db.execute("SELECT 1 FROM account_phone WHERE uid=?", (user.user_id,)).fetchone():
                return fail(40901, message="手机号或账号已绑定，不能重复绑定。")
            db.execute("INSERT INTO account_phone VALUES (?,?,?)", (user.user_id,phone,masked))
            return ok({"phone":masked})
        if owner:
            uid = owner[0]
        else:
            record = hash_password(secrets.token_urlsafe(32))
            uid = db.execute(_INSERT_USER, ("m_"+secrets.token_hex(8), record["password_hash"],
                record["password_salt"],record["hash_iterations"],"创作者"+p.phone[-4:],
                "active",format_datetime())).lastrowid
            db.execute("INSERT INTO account_phone VALUES (?,?,?)", (uid,phone,masked))
        account = db.execute("SELECT id AS user_id,username,nickname FROM user WHERE id=? AND status='active'",(uid,)).fetchone()
        if not account:
            return fail(40302, message="此账号暂不可用。")
        session = session_service.create_session(uid, connection=db)
    response = ok(dict(account))
    set_session_cookie(response, session["token"])
    return response

@router.get("/account")
def account(user=Depends(get_current_user)):
    with database.get_connection() as db:
        phone = db.execute("SELECT masked FROM account_phone WHERE uid=?", (user.user_id,)).fetchone()
        keys = {r[0]:{"suffix":r[1],"enabled":bool(r[2])} for r in db.execute(
            "SELECT provider,suffix,enabled FROM account_keys WHERE uid=?", (user.user_id,))}
    response = ok({"phone":phone[0] if phone else None,"models":ai_gateway.models(),"keys":keys,"sms":sms_ready()})
    response.headers["Cache-Control"] = "no-store"
    return response

class KeyAction(BaseModel):
    provider: Literal["deepseek","ark"]
    action: Literal["save","test","disable","enable","delete","check"]
    key: SecretStr = SecretStr("")

@router.post("/key")
def update(p: KeyAction, user=Depends(get_current_user)):
    uid, provider = user.user_id, p.provider
    key = p.key.get_secret_value().strip()
    if p.action in ("save","test"):
        if not (12 <= len(key) <= 512 and key.isascii() and key.isprintable() and " " not in key):
            return fail(40001,message="请填写完整的 API Key。")
    if p.action in ("test", "check"):
        if not checks.allow(str(uid)):
            return fail(42901)
        if p.action == "check":
            key = personal.load(uid, provider)
            if not key:
                return fail(40001, message="请先启用个人密钥。")
        try:
            result = ai_gateway.probe(provider, key)
        except (ValueError, OSError, AttributeError, TypeError, HTTPException):
            return fail(50201, message="无法确认服务状态，请稍后重试。")
        response = ok(dict(result, tested=True))
        response.headers["Cache-Control"] = "private, no-store"
        return response
    with database.transaction(immediate=True) as db:
        if p.action == "save":
            db.execute("INSERT OR REPLACE INTO account_keys VALUES (?,?,?,?,1)",
                       (uid,provider,personal.encrypt(uid,provider,key),key[-4:]))
        elif p.action == "delete":
            db.execute("DELETE FROM account_keys WHERE uid=? AND provider=?", (uid,provider))
        else:
            db.execute("UPDATE account_keys SET enabled=? WHERE uid=? AND provider=?",
                       (p.action=="enable",uid,provider))
    return ok({"updated":True})
