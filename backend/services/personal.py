"""Account secrets. The master key lives outside the database and public web root."""
import os
from pathlib import Path
from cryptography.fernet import Fernet
from backend import config
from backend.db import database

def master():
    value = os.getenv("HL_ACCOUNT_KEY")
    if value:
        return value.encode("ascii")
    path = Path(os.getenv("HL_STATE") or config.BASE_DIR) / ".account.key"
    if not path.exists():
        key = Fernet.generate_key()
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(key)
        except FileExistsError:
            pass
    return path.read_bytes().strip()

def install():
    with database.transaction(immediate=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS account_keys(
            uid INTEGER REFERENCES user(id) ON DELETE CASCADE, provider TEXT,
            secret BLOB NOT NULL, suffix TEXT NOT NULL, enabled INTEGER NOT NULL,
            PRIMARY KEY(uid,provider))""")
        db.execute("""CREATE TABLE IF NOT EXISTS account_phone(
            uid INTEGER PRIMARY KEY REFERENCES user(id) ON DELETE CASCADE,
            phone TEXT UNIQUE NOT NULL, masked TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS account_sms(
            phone TEXT PRIMARY KEY, purpose TEXT, digest TEXT, sent INTEGER, tries INTEGER)""")
        db.execute("CREATE TABLE IF NOT EXISTS account_check(id INTEGER PRIMARY KEY, value BLOB)")
        path = Path(os.getenv("HL_STATE") or config.BASE_DIR) / ".account.key"
        if db.execute("SELECT 1 FROM account_check").fetchone() and not (os.getenv("HL_ACCOUNT_KEY") or path.exists()):
            raise RuntimeError("Restore account encryption key")
        box = Fernet(master())
        db.execute("INSERT OR IGNORE INTO account_check VALUES(1,?)", (box.encrypt(b"account"),))
        box.decrypt(db.execute("SELECT value FROM account_check WHERE id=1").fetchone()[0])

def active(uid, provider, db_path=None):
    with database.get_connection(db_path) as db:
        # Older standalone database utilities may run without application startup.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_keys'").fetchone():
            return False
        return bool(db.execute("SELECT 1 FROM account_keys WHERE uid=? AND provider=? AND enabled=1",
                               (uid, provider)).fetchone())

def encrypt(uid, provider, key):
    return Fernet(master()).encrypt(f"{uid}:{provider}:{key}".encode())

def load(uid, provider, db_path=None):
    with database.get_connection(db_path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_keys'").fetchone():
            return None
        row = db.execute("SELECT secret FROM account_keys WHERE uid=? AND provider=? AND enabled=1",
                         (uid, provider)).fetchone()
    if not row:
        return None
    raw = Fernet(master()).decrypt(row[0]).decode()
    prefix = f"{uid}:{provider}:"
    if not raw.startswith(prefix) or not raw[len(prefix):]:
        raise ValueError("Account key unavailable")
    return raw[len(prefix):]

def send_sms(phone, code):
    from alibabacloud_dysmsapi20170525.client import Client
    from alibabacloud_dysmsapi20170525.models import SendSmsRequest
    from alibabacloud_tea_openapi.models import Config
    import json
    client = Client(Config(access_key_id=os.environ["SMS_ACCESS_KEY_ID"],
                           access_key_secret=os.environ["SMS_ACCESS_KEY_SECRET"],
                           endpoint="dysmsapi.aliyuncs.com", connect_timeout=4000, read_timeout=6000))
    result = client.send_sms(SendSmsRequest(phone_numbers=phone, sign_name=os.environ["SMS_SIGN_NAME"],
        template_code=os.environ["SMS_TEMPLATE_CODE"], template_param=json.dumps({"code": code})))
    if result.body.code != "OK":
        raise RuntimeError("SMS failed")

def secure_open(request, timeout):
    from urllib.request import build_opener, HTTPRedirectHandler
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    return build_opener(NoRedirect).open(request, timeout=timeout)
