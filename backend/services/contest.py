"""Single competition. All reservations share ai_usage_log's immediate transaction."""
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from backend import config
from backend.db import database

LOG = logging.getLogger(__name__)
CN = timezone(timedelta(hours=8))
HARD_END = int(datetime(2027, 1, 1, 22, 0, tzinfo=CN).timestamp())
COST = {"image": 150000, "chat": 20000}
TOTAL = {"image": 20, "chat": 60}
SLOTS = {"image": 1, "chat": 2}
CAP = 4200000
class Denied(Exception):
    pass


def enabled():
    return os.getenv("HL_ENABLE_REAL_AI") == "yes"


def install():
    with database.transaction(immediate=True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS contest_clock(id INTEGER PRIMARY KEY CHECK(id=1),started INTEGER NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS contest_spend(
            rid TEXT PRIMARY KEY,uid INTEGER NOT NULL,kind TEXT NOT NULL,
            cost INTEGER NOT NULL,created INTEGER NOT NULL)""")
        db.execute("CREATE TABLE IF NOT EXISTS contest_stop(kind TEXT PRIMARY KEY)")
        # One-time recovery after the verified URL-mode QA image. Later stops stay intact.
        db.execute("CREATE TABLE IF NOT EXISTS contest_recovery(rid TEXT PRIMARY KEY)")
        rid = "7aa3c5cd-2126-46e9-ba92-0ace7278d17d"
        if db.execute("INSERT OR IGNORE INTO contest_recovery VALUES (?)", (rid,)).rowcount:
            db.execute("""DELETE FROM contest_stop WHERE kind='image' AND EXISTS (
                SELECT 1 FROM contest_spend s JOIN ai_usage_log a
                ON a.request_id=s.rid AND a.user_id=s.uid
                WHERE s.rid=? AND s.kind='image' AND a.status='success'
                  AND a.generated_image_id IS NOT NULL
                  AND s.rowid=(SELECT MAX(rowid) FROM contest_spend WHERE kind='image')
            )""", (rid,))
        if enabled() and config.ARK_API_KEY and config.DEEPSEEK_API_KEY:
            db.execute("INSERT OR IGNORE INTO contest_clock VALUES (1,?)", (int(time.time()),))


def window(db):
    row = db.execute("SELECT started FROM contest_clock WHERE id=1").fetchone()
    start = row[0] if row else 0
    end = min(start + 72 * 3600, HARD_END) if start else HARD_END
    return bool(enabled() and start and start <= time.time() < end), end


def snapshot(db, uid, used=None):
    from backend.services import quota_service as quota
    if used is None:
        today = quota.time_utils.get_quota_date(quota.time_utils.now_cn())
        used = quota._used_map(db, uid, today)
    active, end = window(db)
    info = {"bound": True, "active": active, "service_messages": {},
            "ends_at": datetime.fromtimestamp(end, CN).strftime("%Y-%m-%d %H:%M:%S")}
    spent = db.execute("SELECT COALESCE(SUM(cost),0) FROM contest_spend").fetchone()[0]
    for kind in COST:
        total = db.execute("SELECT COUNT(*) FROM contest_spend WHERE kind=?", (kind,)).fetchone()[0]
        paused = (os.getenv("HL_STOP_" + kind.upper()) == "yes" or
                  db.execute("SELECT 1 FROM contest_stop WHERE kind=?", (kind,)).fetchone())
        key = config.ARK_API_KEY if kind == "image" else config.DEEPSEEK_API_KEY
        label = "生图" if kind == "image" else "问答"
        message = ""
        if not active:
            message = "站方 AI 服务当前不在开放时段。"
        elif paused or not key:
            message = f"全站{label}服务暂时停用，个人额度保留，请等待服务恢复。"
        elif total >= TOTAL[kind] or spent + COST[kind] > CAP:
            message = f"全站{label}可用额度不足，个人额度保留。"
        info["service_messages"][kind] = message
        info[kind] = 0 if message else max(0, min(
            quota._limit_for(kind) - used[kind], TOTAL[kind] - total, (CAP - spent) // COST[kind]))
    return info


def reserve(db, uid, kind, rid, used=None):
    info = snapshot(db, uid, used)
    if info["service_messages"][kind]:
        raise Denied(info["service_messages"][kind])
    if not info[kind]:
        raise Denied("今日个人额度已用完。")
    pending = db.execute("""SELECT COUNT(*) FROM contest_spend s
        LEFT JOIN ai_usage_log a ON a.request_id=s.rid
        WHERE s.kind=? AND (a.status IS NULL OR a.status='pending')""", (kind,)).fetchone()[0]
    if pending >= SLOTS[kind]:
        raise Denied("其他评委正在使用，请稍后再试。")
    db.execute("INSERT INTO contest_spend VALUES (?,?,?,?,?)", (rid, uid, kind, COST[kind], int(time.time())))
    amount = db.execute("SELECT SUM(cost) FROM contest_spend").fetchone()[0]
    for limit in (3000000, 4000000, CAP):
        if amount - COST[kind] < limit <= amount:
            LOG.warning("AI competition reserved %d micro-CNY", amount)


def record(db, kind, rid, status):
    if not db.execute("SELECT 1 FROM contest_spend WHERE rid=?", (rid,)).fetchone():
        return
    recent = db.execute("""SELECT a.status FROM contest_spend s JOIN ai_usage_log a ON s.rid=a.request_id
        WHERE s.kind=? AND a.status!='pending' ORDER BY s.rowid DESC LIMIT 2""", (kind,)).fetchall()
    if status != "success" and len(recent)==2 and all(x[0]!="success" for x in recent):
        db.execute("INSERT OR IGNORE INTO contest_stop VALUES (?)", (kind,))
        LOG.warning("AI competition paused: %s",kind)


def pause(kind):
    with database.transaction(immediate=True) as db:
        db.execute("INSERT OR IGNORE INTO contest_stop VALUES (?)", (kind,))


def compact(messages):
    # Limit UTF-8 bytes conservatively, including message framing.
    def size():
        return sum(64 + len(m["content"].encode()) for m in messages)
    messages = list(messages)
    while size() > 3800 and len(messages) > 3:
        del messages[-3:-1]
    if size() > 3800 and len(messages) == 3 and messages[1]["role"] == "system":
        n = max(0, 3800 - size() + len(messages[1]["content"].encode()))
        messages[1] = dict(messages[1], content=messages[1]["content"].encode()[:n].decode(errors="ignore"))
    if size() > 3800:
        raise Denied("问题过长，请精简后再试。")
    return messages
