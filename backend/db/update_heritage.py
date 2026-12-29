"""非遗资料安全更新工具（S8.5）。

与 seed_heritage.py 的分工（两者互不替代）：
- seed_heritage.py：只“插入”数据库里还不存在的记录，从不修改已有资料；
- 本文件：只“更新”数据库中已存在的记录，按字段白名单逐字段覆盖，
  绝不新增、绝不删除，也绝不动 id / name / created_at / cover_file_id。

两种运行方式：
1. 默认是只读预览：只读数据库、只打印差异，不建备份、不写任何数据；
2. 加 --apply 才真正写入：先自动备份并校验备份，
   再在“单个事务”内重新核对旧值，然后逐字段 UPDATE，任一步失败整体回滚。

安全设计（对应 S8.5 第六节的 20 条要求）：
- 只承认 review.decisions 里标记为 update 的字段，name 永不参与更新；
- 白名单之外、或未通过审核的字段直接拒绝运行；
- 新值为空（None / 空字符串）时拒绝覆盖数据库已有内容，避免误清空；
- 事务内重新读取数据库，发现“预览后原值已变化”就拒绝覆盖；
- 更新语句使用参数化占位符，字段名只取自代码里的固定元组，不拼接用户输入；
- 更新前后都检查记录数，防止意外插入或删除；
- 默认禁止对正式库（data/app.db）执行 --apply，需显式加 --allow-official。

命令行用法（在项目根目录，PowerShell）：
    .\\.venv\\Scripts\\python.exe -m backend.db.update_heritage
    .\\.venv\\Scripts\\python.exe -m backend.db.update_heritage --fields level,region
    .\\.venv\\Scripts\\python.exe -m backend.db.update_heritage --db data/tmp/app_copy.db --apply
    .\\.venv\\Scripts\\python.exe -m backend.db.update_heritage --db 副本.db --apply --sync-json 副本.json
    .\\.venv\\Scripts\\python.exe -m backend.db.update_heritage --db 副本.db --check-consistency 副本.json
    .\\.venv\\Scripts\\python.exe -m backend.db.update_heritage --db 副本.db --sync-only 副本.json
"""
import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

from backend import config
from backend.db import database
from backend.db.seed_heritage import (
    HeritageSeedError,
    create_verified_backup,
    read_db_snapshot,
)
from backend.utils.time_utils import now_cn

# 默认审核文件与数据库路径（都来自 config，避免各处硬编码）
DEFAULT_REVIEW_JSON = config.BASE_DIR / "docs" / "S8.5_heritage_data_reviewed.json"
DEFAULT_DB_PATH = config.DB_PATH

# 允许被更新的业务字段。顺序固定，保证每次预览输出顺序一致。
UPDATABLE_FIELDS = (
    "category", "level", "region", "description",
    "history", "craft_process", "pattern", "color", "source",
)
# 绝对不允许通过本工具修改的字段（只用于拦截与提示，不参与 UPDATE）
PROTECTED_FIELDS = ("id", "name", "created_at", "cover_file_id")
# 候选 JSON 里允许出现的键：主键 + 名称 + 可更新字段
ALLOWED_KEYS = ("id", "name") + UPDATABLE_FIELDS

# 正式数据库（禁止默认写入，需显式 --allow-official）
OFFICIAL_DB_PATH = config.DB_PATH
# 正式 JSON（同样禁止默认写入；且不允许用临时库去覆盖它）
OFFICIAL_JSON_PATH = config.BASE_DIR / "data" / "heritage_data.json"

# 更新计划文件的格式标识：人工审阅后凭它执行，避免把“过期预览”当成批准
PLAN_SCHEMA = "s8.5-update-plan/1"

# 命令行退出码（写进 --help 与报告，便于脚本判断）
EXIT_OK = 0            # 成功 / 一致 / 已是最新
EXIT_INCONSISTENT = 1  # 一致性检查发现差异，或同步/检查执行失败（没有产生写入）
EXIT_BLOCKED = 2       # 写库前阻断：数据校验未通过，或被授权条件拒绝
EXIT_ROLLED_BACK = 3   # 已尝试写入，但备份失败或事务回滚
EXIT_SYNC_FAILED = 4   # 库已提交，但 JSON 同步失败（需要恢复）
EXIT_USAGE = 5         # 参数或使用方式错误


class HeritageUpdateError(Exception):
    """更新条件不满足或执行失败（调用方据此提示用户，且不会留下半成品数据）。"""


# ---------------------------------------------------------------------------
# 一、读取审核文件、整理白名单
# ---------------------------------------------------------------------------

def load_review_payload(json_path=None):
    """读取审核用的候选 JSON（UTF-8 或 UTF-8 BOM 均可）。"""
    path = Path(json_path) if json_path is not None else DEFAULT_REVIEW_JSON
    if not path.exists():
        raise HeritageUpdateError("审核文件不存在：%s" % path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise HeritageUpdateError("审核文件不是有效的 UTF-8 编码：%s" % path)
    except OSError as exc:
        raise HeritageUpdateError("审核文件读取失败（%s）：%s" % (path, exc))
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HeritageUpdateError(
            "审核文件 JSON 语法错误：第 %d 行第 %d 列，%s"
            % (exc.lineno, exc.colno, exc.msg)
        )
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise HeritageUpdateError("审核文件结构错误：根节点需为对象，且必须包含 items 列表")
    return payload


def _issue(item_id, name, field, message):
    """统一的问题结构，与 seed_heritage 的报告格式保持一致。"""
    return {"id": item_id, "name": name or "", "field": field, "message": message}


def _validate_items(items):
    """校验候选记录本身，返回 (可用记录, 错误列表)。

    这里只做“结构”校验：id 是否合法、是否重复、有没有出现禁止字段。
    名称是否与数据库一致、字段值是否为空，留到与数据库比对时判断。
    """
    clean = []
    errors = []
    seen = set()

    for position, raw in enumerate(items, start=1):
        label = "items 第 %d 项" % position
        if not isinstance(raw, dict):
            errors.append(_issue(None, "", "", "%s 不是 JSON 对象" % label))
            continue

        item_id = raw.get("id")
        # bool 是 int 的子类，必须单独排除，避免 True 被当成 1
        if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
            errors.append(_issue(None, "", "id",
                                 "%s 的 id 必须是正整数，当前为 %r" % (label, item_id)))
            continue
        if item_id in seen:
            errors.append(_issue(item_id, raw.get("name"), "id", "id 重复：%s" % item_id))
            continue
        seen.add(item_id)

        unknown = sorted(set(raw) - set(ALLOWED_KEYS))
        if unknown:
            errors.append(_issue(
                item_id, raw.get("name"), "字段",
                "id=%s 包含不允许的字段：%s（id/name/created_at/cover_file_id 不可修改）"
                % (item_id, "、".join(unknown))))
            continue

        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append(_issue(item_id, "", "name", "id=%s 的 name 必须是非空字符串" % item_id))
            continue

        clean.append(raw)

    return clean, errors


def approved_fields(payload):
    """从 review.decisions 中取出“审核通过、可更新”的字段。

    返回 {id: {字段, ...}}。
    规则：
    - 只有 decision == "update" 的字段才算通过；
    - 只保留可更新字段，name 等受保护字段即使被标 update 也会被丢弃；
    - 文件里没有 review 段时返回空字典（等于什么都不更新）。
    """
    review = payload.get("review") or {}
    decisions = review.get("decisions") or {}
    result = {}
    for key, fields in decisions.items():
        try:
            item_id = int(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(fields, dict):
            continue
        passed = {
            field for field, decision in fields.items()
            if decision == "update" and field in UPDATABLE_FIELDS
        }
        if passed:
            result[item_id] = passed
    return result


def resolve_whitelist(payload, fields_arg=None):
    """得到本次真正允许更新的字段白名单：{id: {字段, ...}}。

    参数 fields_arg：命令行 --fields 传入的逗号分隔字符串，用于“进一步收窄”范围。
    收窄只能变小、不能变大：--fields 里出现未通过审核的字段时直接报错，
    避免有人用命令行绕过审核结论。
    """
    approved = approved_fields(payload)
    all_approved = set()
    for fields in approved.values():
        all_approved |= fields

    # 注意：这里必须区分 None 与空字符串。
    # 传 --fields "" 是“写错参数”，绝不能等同于“不限制字段”而放开全部 92 处。
    if fields_arg is None:
        if not approved:
            raise HeritageUpdateError(
                "审核文件里没有可更新的字段（review.decisions 全部为 keep/pending），"
                "为安全起见本次不执行任何更新")
        return approved

    names = {part.strip() for part in str(fields_arg).split(",") if part.strip()}
    if not names:
        raise HeritageUpdateError(
            "--fields 不能为空；不限制字段时请直接省略该参数，不要传空字符串")

    invalid = sorted(names - set(UPDATABLE_FIELDS))
    if invalid:
        raise HeritageUpdateError(
            "以下字段不允许更新：%s（允许：%s）"
            % ("、".join(invalid), "、".join(UPDATABLE_FIELDS))
        )
    unapproved = sorted(names - all_approved)
    if unapproved:
        raise HeritageUpdateError(
            "以下字段未通过审核，不能更新：%s（请先在审核文件的 review.decisions 中标记为 update）"
            % "、".join(unapproved)
        )

    narrowed = {}
    for item_id, fields in approved.items():
        keep = fields & names
        if keep:
            narrowed[item_id] = keep
    return narrowed


# ---------------------------------------------------------------------------
# 二、只读预览：逐条逐字段差异比对
# ---------------------------------------------------------------------------

def build_plan(items, db_rows, whitelist):
    """把候选记录与数据库记录逐条逐字段比对，生成更新计划。

    返回的 diff 分五类，和 seed_heritage 的分类习惯保持一致：
    - updates   ：可以更新（有字段真的不同）；
    - unchanged ：白名单内字段与数据库一致，无需更新；
    - errors    ：阻断性问题（缺 id、名称不同、空值覆盖等）；
    - db_only   ：数据库有、候选没有（绝不删除，只提示）；
    - skipped   ：白名单把某条记录裁掉后没有可更新字段，仅统计。
    """
    diff = {
        "updates": [],
        "unchanged": [],
        "errors": [],
        "db_only": [],
        "skipped": [],
    }
    seen_ids = set()

    for item in items:
        item_id = item["id"]
        seen_ids.add(item_id)
        name = item["name"].strip()
        row = db_rows.get(item_id)

        if row is None:
            diff["errors"].append({
                "id": item_id, "name": name, "field": "id",
                "message": "数据库中没有该 id，本工具禁止新增记录",
            })
            continue

        db_name = (row.get("name") or "").strip()
        if db_name != name:
            diff["errors"].append({
                "id": item_id, "name": name, "field": "name",
                "message": "同 id 但名称不同（库中为 %r），禁止改名，已跳过" % db_name,
            })
            continue

        fields = whitelist.get(item_id)
        if not fields:
            diff["skipped"].append({"id": item_id, "name": name})
            continue

        changes = []
        for field in UPDATABLE_FIELDS:
            if field not in fields:
                continue
            old_value = row.get(field)
            new_value = item.get(field)
            if new_value == old_value:
                continue

            # 空值保护：不允许用空值覆盖数据库里已有的内容
            new_blank = new_value is None or (isinstance(new_value, str) and not new_value.strip())
            old_filled = old_value is not None and str(old_value).strip() != ""
            if new_blank and old_filled:
                diff["errors"].append({
                    "id": item_id, "name": name, "field": field,
                    "message": "新值为空，拒绝覆盖数据库已有内容",
                })
                continue

            changes.append({"field": field, "old": old_value, "new": new_value})

        if changes:
            diff["updates"].append({"id": item_id, "name": name, "fields": changes})
        else:
            diff["unchanged"].append({"id": item_id, "name": name})

    for db_id, row in db_rows.items():
        if db_id not in seen_ids:
            diff["db_only"].append({"id": db_id, "name": row.get("name")})

    for key in ("updates", "unchanged", "errors", "db_only", "skipped"):
        diff[key].sort(key=lambda entry: entry["id"])
    return diff


def _empty_diff():
    return {"updates": [], "unchanged": [], "errors": [], "db_only": [], "skipped": []}


def _same_path(left, right):
    """判断两个路径是否指向同一个文件（解析相对路径、符号链接与大小写差异）。"""
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return False


def preview_update(db_path=None, json_path=None, fields_arg=None, allow_official=False):
    """只读预览：不建库、不建备份、不写任何数据。

    阻断项必须分成两类，不能混在一起：
    - validation_blockers：数据本身的错误（缺 id、名称不同、空值覆盖、非法字段等）。
      这一类**任何情况下都不能被 --allow-official 解除**，否则等于用“确认”跳过数据检查。
    - authorization_blockers：目标路径是正式库，按规则需要人工显式确认。
      --allow-official 只能解除这一类，解除后仍然要过数据校验。
    """
    payload = load_review_payload(json_path)
    items, item_errors = _validate_items(payload["items"])
    whitelist = resolve_whitelist(payload, fields_arg)

    db_rows, db_exists, table_exists = read_db_snapshot(db_path)
    diff = build_plan(items, db_rows, whitelist) if table_exists else _empty_diff()
    diff["errors"] = item_errors + diff["errors"]
    diff["errors"].sort(key=lambda entry: (entry.get("id") or 0))

    validation = []
    if item_errors:
        validation.append("候选资料存在 %d 项结构错误" % len(item_errors))
    if not db_exists:
        validation.append("数据库文件不存在：%s"
                          % (Path(db_path) if db_path is not None else DEFAULT_DB_PATH))
    elif not table_exists:
        validation.append("数据库缺少 heritage 表，需先初始化")
    if diff["errors"]:
        validation.append("存在 %d 项无法处理的字段或记录问题（缺 id、名称不同、空值覆盖等）"
                          % len(diff["errors"]))

    authorization = []
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if diff["updates"] and _same_path(target_db, OFFICIAL_DB_PATH) and not allow_official:
        authorization.append(
            "目标是正式数据库 data/app.db，默认拒绝写入（人工批准后加 --allow-official 才能解除本项）")

    return {
        "json_path": str(Path(json_path) if json_path is not None else DEFAULT_REVIEW_JSON),
        "db_path": str(Path(db_path) if db_path is not None else DEFAULT_DB_PATH),
        "json_total": len(items),
        "db_total": len(db_rows),
        "db_exists": db_exists,
        "table_exists": table_exists,
        "fields_arg": fields_arg,
        "whitelist": {str(k): sorted(v) for k, v in sorted(whitelist.items())},
        "diff": diff,
        "validation_blockers": validation,
        "authorization_blockers": authorization,
        "blockers": validation + authorization,
        "data_ok": not validation,
        "safe_to_apply": (not validation) and (not authorization),
        "status": "preview",
        "applied": False,
        "backup": None,
    }


# ---------------------------------------------------------------------------
# 三、真正写入：备份 → 单事务 → 事务内复核 → 逐字段 UPDATE
# ---------------------------------------------------------------------------

def create_backup(db_path=None, backups_dir=None):
    """写入前创建并校验备份。

    直接复用 seed_heritage.create_verified_backup：
    独占文件名（绝不覆盖旧备份）+ SQLite backup() 复制 + integrity_check 与条数校验。
    单独包一层是为了让测试可以替换它，模拟“备份失败”。
    """
    return create_verified_backup(db_path=db_path, backups_dir=backups_dir)


def file_sha256(path):
    """计算文件 SHA-256（分块读取，文件较大也不占内存）。"""
    digest = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _plan_digest(document):
    """对计划正文（不含 digest 字段）做规范化摘要。"""
    body = {key: value for key, value in document.items() if key != "digest"}
    text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_plan_document(report):
    """把当前预览结果固化成“可人工审阅、可校验”的更新计划。

    计划里包含：目标数据库、候选文件及其 sha256、字段范围、每条记录每个字段的
    原值与新值、阻断项与摘要。正式写入时凭这份计划执行，避免“过期预览被当成批准”。
    """
    document = {
        "schema": PLAN_SCHEMA,
        "generated_at": now_cn().isoformat(timespec="seconds"),
        # 计划是给“临时副本”还是“正式库”用的，必须写清楚：
        # 临时副本生成的计划不能在正式库上执行（即使路径被改写成一样，也要人工重生）。
        "official": _same_path(report["db_path"], OFFICIAL_DB_PATH),
        "db_path": str(Path(report["db_path"]).resolve()),
        "candidate_path": str(Path(report["json_path"]).resolve()),
        "candidate_sha256": file_sha256(report["json_path"]),
        "fields_arg": report.get("fields_arg"),
        "whitelist": report.get("whitelist", {}),
        "entries": [
            {
                "id": entry["id"],
                "name": entry["name"],
                "fields": [
                    {"field": change["field"], "old": change["old"], "new": change["new"]}
                    for change in entry["fields"]
                ],
            }
            for entry in report["diff"]["updates"]
        ],
        "validation_blockers": report.get("validation_blockers", []),
        "authorization_blockers": report.get("authorization_blockers", []),
        "errors": report["diff"]["errors"],
    }
    document["digest"] = _plan_digest(document)
    return document


def write_plan(report, plan_path):
    """把计划写到一个指定文件（默认写在临时目录，不要写进 data/）。"""
    document = build_plan_document(report)
    _atomic_write_json(plan_path, document)
    return document


def load_plan(plan_path):
    """读取计划文件并校验摘要，返回计划字典。"""
    path = Path(plan_path)
    if not path.exists():
        raise HeritageUpdateError("计划文件不存在：%s" % path)
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HeritageUpdateError("计划文件无法解析（%s）：%s" % (path, exc))
    if not isinstance(document, dict) or document.get("schema") != PLAN_SCHEMA:
        raise HeritageUpdateError("计划文件格式不是 %s：%s" % (PLAN_SCHEMA, path))
    if document.get("digest") != _plan_digest(document):
        raise HeritageUpdateError("计划文件摘要校验失败（文件被改动过）：%s" % path)
    return document


def _compare_entries(planned_entries, current_updates, whitelist):
    """逐条核对“计划里的差异”与“当前算出的差异”是否完全一致。"""
    problems = []
    planned = {}
    for entry in planned_entries or []:
        planned[entry.get("id")] = {c.get("field"): c for c in entry.get("fields") or []}
    current = {entry["id"]: {c["field"]: c for c in entry["fields"]} for entry in current_updates}

    for item_id, fields in planned.items():
        if item_id not in current:
            problems.append("计划中的 id=%s 已不在当前差异中（可能已被更新，或候选已修改）" % item_id)
            continue
        for field, change in fields.items():
            if field not in whitelist.get(item_id, set()):
                problems.append("计划中的 id=%s 字段 %s 不在本次授权范围（白名单/--fields）内" % (item_id, field))
                continue
            now = current[item_id].get(field)
            if now is None:
                problems.append("计划中的 id=%s 字段 %s 当前已无差异" % (item_id, field))
            elif now["old"] != change.get("old"):
                problems.append("id=%s 字段 %s 的原值已改变（计划 %r，当前 %r）"
                                % (item_id, field, change.get("old"), now["old"]))
            elif now["new"] != change.get("new"):
                problems.append("id=%s 字段 %s 的新值已改变（计划 %r，当前 %r）"
                                % (item_id, field, change.get("new"), now["new"]))

    for item_id, fields in current.items():
        for field in fields:
            if field not in planned.get(item_id, {}):
                problems.append("id=%s 字段 %s 不在计划内，本次不会写入（请重新生成计划）" % (item_id, field))
    return problems


def verify_plan(plan, report):
    """核对计划与当前情况：目标、候选摘要、授权范围、逐字段原值/新值。"""
    problems = []
    if not _same_path(plan.get("db_path", ""), report["db_path"]):
        problems.append("计划的目标数据库与本次不一致：%s ≠ %s"
                        % (plan.get("db_path"), report["db_path"]))
    if not _same_path(plan.get("candidate_path", ""), report["json_path"]):
        problems.append("计划的候选文件与本次不一致：%s ≠ %s"
                        % (plan.get("candidate_path"), report["json_path"]))
    else:
        current_sha = file_sha256(report["json_path"])
        if plan.get("candidate_sha256") != current_sha:
            problems.append("候选文件在生成计划后被修改过（sha256 不一致），请重新预览并重新审阅")

    whitelist = {int(key): set(value) for key, value in report["whitelist"].items()}
    problems.extend(_compare_entries(plan.get("entries"), report["diff"]["updates"], whitelist))
    return problems


def _update_statements(entry):
    """为一条记录生成参数化 UPDATE 语句。

    安全性说明：
    - 字段名只来自 UPDATABLE_FIELDS 这个固定元组，且已经过白名单过滤，
      不可能包含用户输入的任意字符串，所以这里拼接字段名是安全的；
    - 字段“值”一律用 ? 占位符，由 sqlite3 负责转义，避免 SQL 注入。
    """
    field_names = [change["field"] for change in entry["fields"]]
    for field in field_names:
        if field not in UPDATABLE_FIELDS:
            raise HeritageUpdateError("内部错误：字段 %s 不在可更新白名单内" % field)
    sql = "UPDATE heritage SET " + ", ".join("%s = ?" % f for f in field_names) + " WHERE id = ?"
    params = [change["new"] for change in entry["fields"]] + [entry["id"]]
    return sql, params


def apply_update(db_path=None, json_path=None, fields_arg=None,
                 backups_dir=None, sync_json_path=None, allow_official=False,
                 expected=None, plan=None, plan_path=None):
    """执行更新：校验 → 授权 → 计划核对 → 备份 → 单事务复核 → UPDATE → 同步 JSON。

    参数说明：
    - plan / plan_path：人工审阅过的计划（推荐流程）。计划里的目标、候选摘要、
      每条字段的原值与新值都会与“当前实际差异”逐项核对，任何不一致都拒绝写入；
    - expected：兼容旧接口，只作为“复核依据”，**不能替换当前计划**；
      它同样要和当前候选、授权范围、--fields 结果逐字段核对。

    状态含义（与退出码对应）：
    - blocked      ：数据校验未通过（--allow-official 也解除不了）
    - refused      ：正式库未获得人工确认
    - plan_mismatch：计划/旧预览与当前数据不一致，未写入
    - no_changes   ：已经没有差异（幂等）
    - backup_failed / rolled_back：写库阶段失败，数据未改
    - applied      ：库已提交且（如需要）JSON 同步成功
    - sync_failed  ：库已提交但 JSON 同步失败，需要按 hint 恢复
    """
    report = preview_update(db_path, json_path, fields_arg, allow_official)
    report["dry_run"] = False

    # 1) 数据校验：任何授权确认都不能跳过
    if not report["data_ok"]:
        report["status"] = "blocked"
        return report

    # 2) 授权条件：默认拒绝正式库，--allow-official 只解除这一项
    if report["authorization_blockers"]:
        report["status"] = "refused"
        return report

    # 3) 已经没有任何差异：直接按“无需更新”返回（幂等，重复执行不会报错也不会再备份）
    updates = report["diff"]["updates"]
    if not updates:
        report["status"] = "no_changes"
        return report

    # 3.5) 正式库的额外硬性条件：缺任何一项都在“备份 + 写入”之前拒绝
    if _same_path(db_path if db_path is not None else DEFAULT_DB_PATH, OFFICIAL_DB_PATH):
        missing = []
        if plan is None and plan_path is None:
            missing.append("正式更新必须提供人工审阅的审核计划（--plan <计划文件>）")
        if not sync_json_path:
            missing.append("正式更新必须同时指定配套的正式 JSON"
                           "（--sync-json data/heritage_data.json）")
        elif not _same_path(sync_json_path, OFFICIAL_JSON_PATH):
            missing.append("正式更新的 --sync-json 必须指向 data/heritage_data.json，"
                           "不能用临时 JSON 代替")
        if missing:
            report["status"] = "refused"
            report["authorization_blockers"] = report["authorization_blockers"] + missing
            return report

    # 4) 计划核对：防止“过期预览被当成批准”
    if plan_path is not None:
        plan = load_plan(plan_path)
    if plan is not None:
        report["plan_digest"] = plan.get("digest")
        problems = verify_plan(plan, report)
        if problems:
            report["status"] = "plan_mismatch"
            report["plan_problems"] = problems
            return report
        if (_same_path(db_path if db_path is not None else DEFAULT_DB_PATH, OFFICIAL_DB_PATH)
                and not plan.get("official")):
            report["status"] = "refused"
            report["authorization_blockers"].append(
                "该计划是在临时数据库上生成的（official=false），不能直接用于正式库；"
                "请在正式库上重新 --write-plan 并人工审阅")
            return report
    elif expected is not None:
        whitelist = {int(key): set(value) for key, value in report["whitelist"].items()}
        problems = _compare_entries(expected, report["diff"]["updates"], whitelist)
        if problems:
            report["status"] = "plan_mismatch"
            report["plan_problems"] = problems
            return report

    updates = report["diff"]["updates"]

    # 4.5) 同步预检：JSON 的问题必须在写数据库之前发现，
    #      否则会出现“库已改、JSON 同步失败”的中间状态。
    sync_scope = None
    if sync_json_path:
        sync_scope = plan.get("entries") if plan is not None else updates
        try:
            _guard_official_json(Path(sync_json_path), db_path, allow_official)
            pre_sync = inspect_sync_target(
                db_path, sync_json_path, scope=sync_scope, preflight=True)
        except HeritageUpdateError as exc:
            report["status"] = "blocked"
            report["sync_precheck"] = {"status": "failed", "problems": [str(exc)]}
            return report
        if pre_sync["problems"]:
            report["status"] = "blocked"
            report["sync_precheck"] = {"status": "failed", "problems": pre_sync["problems"]}
            return report
        report["sync_precheck"] = {
            "status": "ok",
            "pending_fields": sum(len(fields) for fields in pre_sync["writes"].values()),
            "skipped": pre_sync["skipped"],
        }

    # —— 5) 备份（写入前必须完成）——
    try:
        backup_path = create_backup(db_path, backups_dir)
    except HeritageSeedError as exc:
        report["status"] = "backup_failed"
        report["diff"]["errors"].append({
            "id": 0, "name": "", "field": "backup", "message": str(exc),
        })
        return report
    report["backup"] = str(backup_path)

    # —— 5) 单事务写入，事务内重新核对预览时的旧值 ——
    try:
        with database.transaction(db_path, immediate=True) as conn:
            before_count = conn.execute("SELECT COUNT(*) FROM heritage").fetchone()[0]
            current = {
                row["id"]: dict(row)
                for row in conn.execute("SELECT * FROM heritage")
            }

            for entry in updates:
                row = current.get(entry["id"])
                if row is None:
                    raise HeritageUpdateError(
                        "事务内复核失败：id=%s 已不存在（可能被其他进程删除）" % entry["id"])
                if (row.get("name") or "").strip() != entry["name"].strip():
                    raise HeritageUpdateError(
                        "事务内复核失败：id=%s 的名称已变化，拒绝覆盖" % entry["id"])
                for change in entry["fields"]:
                    if row.get(change["field"]) != change["old"]:
                        raise HeritageUpdateError(
                            "事务内复核失败：id=%s 字段 %s 的原值已改变（预览时 %r，当前 %r）"
                            % (entry["id"], change["field"], change["old"],
                               row.get(change["field"])))

            for entry in updates:
                sql, params = _update_statements(entry)
                cursor = conn.execute(sql, params)
                if cursor.rowcount != 1:
                    raise HeritageUpdateError(
                        "id=%s 更新影响行数为 %d，期望 1，已回滚"
                        % (entry["id"], cursor.rowcount))

            after_count = conn.execute("SELECT COUNT(*) FROM heritage").fetchone()[0]
            if after_count != before_count:
                raise HeritageUpdateError(
                    "更新前后记录数不一致（%d → %d），已回滚" % (before_count, after_count))
    except Exception as exc:
        report["status"] = "rolled_back"
        report["diff"]["errors"].append({
            "id": 0, "name": "", "field": "transaction", "message": str(exc),
        })
        return report

    report["status"] = "applied"
    report["applied"] = True
    report["updated_ids"] = [entry["id"] for entry in updates]

    # —— 6) 可选：把更新结果同步到 JSON（严格遵守审核范围）——
    if sync_json_path:
        try:
            sync_result = sync_json_from_db(
                db_path, sync_json_path, allow_official=allow_official,
                backups_dir=backups_dir, scope=sync_scope)
            report["json_sync"] = sync_result
            post = sync_result.get("post_check") or {}
            if not post.get("consistent", True):
                # 剩余差异应当只来自“未获批字段”，如实报告但不擅自覆盖
                report["post_check"] = {
                    "consistent": False,
                    "diff_count": post.get("diff_count"),
                    "diffs": post.get("diffs", [])[:20],
                    "note": "剩余差异来自未通过审核的字段，工具不会覆盖；如需一致请另行审核",
                }
        except (HeritageUpdateError, OSError) as exc:
            # 库已经提交，这里必须明确告知“需要恢复”，不能报成成功
            report["status"] = "sync_failed"
            report["json_sync"] = {
                "status": "failed",
                "message": str(exc),
                "hint": ("数据库已更新、JSON 未更新。请修正上述问题后执行："
                         "--sync-only <JSON 路径>（它会从库重建 JSON 并保留原件备份）"),
            }
    return report


# ---------------------------------------------------------------------------
# 四、JSON 与 SQLite 的同步与一致性检查
# ---------------------------------------------------------------------------

def _read_json_items(json_path):
    path = Path(json_path)
    if not path.exists():
        raise HeritageUpdateError("JSON 文件不存在：%s" % path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise HeritageUpdateError("JSON 文件不是有效的 UTF-8 编码：%s" % path)
    except json.JSONDecodeError as exc:
        raise HeritageUpdateError(
            "JSON 语法错误：第 %d 行第 %d 列，%s" % (exc.lineno, exc.colno, exc.msg))
    except OSError as exc:
        raise HeritageUpdateError("JSON 文件无法读取（%s）：%s" % (path, exc))
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise HeritageUpdateError("JSON 结构错误：根节点需为对象且包含 items 列表")
    return payload


def _atomic_write_json(path, payload):
    """原子写入 JSON：先写同目录临时文件，再整体替换。

    为什么不用直接覆盖？
    直接覆盖时如果进程中途退出，会留下“写了一半”的 JSON，下次读取直接报错。
    临时文件 + os.replace 在同一分区上是原子操作：要么旧文件完好，要么新文件到位。
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    except OSError as exc:
        # 失败时清理临时文件，绝不留下残片（原文件此时仍是旧内容）
        try:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        except OSError:
            pass
        raise HeritageUpdateError(
            "写入 %s 失败（%s）；原文件未被替换，临时文件已清理" % (target, exc)) from exc
    except Exception:
        # 序列化等其它异常：同样清理临时文件，再把异常抛给上层
        try:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        except OSError:
            pass
        raise


def _backup_json_original(json_path, backups_dir=None):
    """把 JSON 原件复制成一份可校验的备份（独占文件名，绝不覆盖旧备份）。

    返回备份路径；调用方可以用 file_sha256 复核它与原件是否一致。
    """
    source = Path(json_path)
    target_dir = Path(backups_dir) if backups_dir is not None else source.parent / "backups"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HeritageUpdateError("无法创建 JSON 备份目录 %s（%s）" % (target_dir, exc))

    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    stamp = now_cn().strftime("%Y%m%d_%H%M%S_%f")
    for index in range(1000):
        name = "%s_%s%s.json" % (source.stem, stamp, "" if index == 0 else "_%d" % index)
        candidate = target_dir / name
        try:
            fd = os.open(str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue
        except OSError as exc:
            raise HeritageUpdateError("无法创建 JSON 备份 %s（%s）" % (candidate, exc))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            try:
                candidate.unlink()
            except OSError:
                pass
            raise HeritageUpdateError("写 JSON 备份失败（%s），已清理" % exc)

        if file_sha256(candidate) != digest:
            try:
                candidate.unlink()
            except OSError:
                pass
            raise HeritageUpdateError("JSON 备份校验失败（内容与原件不一致），已清理")
        return candidate
    raise HeritageUpdateError("JSON 备份重名次数过多，已终止")


def _guard_official_json(target, db_path, allow_official):
    """正式 JSON 保护：默认拒绝，且不允许用临时库覆盖正式 JSON。"""
    if _same_path(target, OFFICIAL_JSON_PATH):
        if not allow_official:
            raise HeritageUpdateError(
                "目标是正式 JSON data/heritage_data.json，默认拒绝写入"
                "（人工批准后加 --allow-official 才能解除本项）")
        if not _same_path(db_path if db_path is not None else DEFAULT_DB_PATH,
                          OFFICIAL_DB_PATH):
            raise HeritageUpdateError(
                "不允许用临时数据库覆盖正式 JSON：请把 --db 指向 data/app.db，"
                "或改用同目录的临时 JSON 副本")


def _collect_ids(items):
    """收集 id：返回 (合法 id 列表, 重复 id, 非法 id)。"""
    ids = []
    illegal = []
    for item in items:
        value = item.get("id")
        if isinstance(value, int) and not isinstance(value, bool):
            ids.append(value)
        else:
            illegal.append(value)
    duplicates = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
    return ids, duplicates, illegal


def inspect_sync_target(db_path=None, json_path=None, scope=None, full_restore=False,
                        fields=None, preflight=False):
    """同步预检（只读）：返回 dict，其中 problems 非空表示必须阻断。

    - 先核对 id 唯一、完整、合法，名称是否一致；
    - 普通同步（scope 非空）只允许写“本次审核通过”的 id+字段，且要核对
      JSON 里的旧值与数据库里的新值，任何一项对不上都阻断；
    - 未获批的差异只登记在 skipped，绝不顺手覆盖；
    - full_restore=True 表示全量恢复，允许写全部业务字段（名称仍受保护）。
    """
    payload = _read_json_items(json_path)
    db_rows, db_exists, table_exists = read_db_snapshot(db_path)
    if not db_exists or not table_exists:
        raise HeritageUpdateError("数据库或 heritage 表不存在，无法同步 JSON")

    ids, duplicates, illegal = _collect_ids(payload["items"])
    problems = []
    if duplicates:
        problems.append("JSON 中 id 重复：%s" % "、".join(str(i) for i in duplicates))
    if illegal:
        problems.append("JSON 中存在非法 id（不是整数）：%r" % (illegal,))

    json_ids = set(ids)
    missing_in_db = sorted(item_id for item_id in json_ids if item_id not in db_rows)
    missing_in_json = sorted(db_id for db_id in db_rows if db_id not in json_ids)
    if missing_in_db:
        problems.append("JSON 中有数据库不存在的 id：%s" % missing_in_db)
    if missing_in_json:
        problems.append("JSON 缺少数据库中的 id：%s（本工具不会自动补记录，也不会删除记录）"
                        % missing_in_json)

    # 字段范围（可再收窄，但不能超出可更新字段）
    field_filter = None
    if fields is not None:
        names = {part.strip() for part in str(fields).split(",") if part.strip()}
        if not names:
            raise HeritageUpdateError("同步字段不能为空；不限制请省略 fields 参数")
        invalid = sorted(names - set(UPDATABLE_FIELDS))
        if invalid:
            raise HeritageUpdateError("同步字段不在可更新范围：%s" % "、".join(invalid))
        field_filter = names

    # 审核范围：{id: {field: {"old":..., "new":...}}}
    allowed = {}
    if scope is not None and not full_restore:
        for entry in scope:
            item_id = entry.get("id")
            allowed[item_id] = {
                change["field"]: change for change in entry.get("fields") or []}

    name_conflicts = []
    writes = {}
    skipped = []
    scope_problems = []

    for item in payload["items"]:
        item_id = item.get("id")
        row = db_rows.get(item_id)
        if row is None:
            continue
        if item.get("name") != row.get("name"):
            name_conflicts.append({
                "id": item_id, "json": item.get("name"), "db": row.get("name")})
        for field in UPDATABLE_FIELDS:
            if item.get(field) == row.get(field):
                continue
            if field_filter is not None and field not in field_filter:
                skipped.append({"id": item_id, "field": field, "reason": "不在本次字段范围"})
                continue
            if scope is not None and not full_restore:
                change = allowed.get(item_id, {}).get(field)
                if change is None:
                    skipped.append({"id": item_id, "field": field, "reason": "未通过审核（仅报告）"})
                    continue
                if not preflight and row.get(field) != change.get("new"):
                    scope_problems.append(
                        "id=%s 字段 %s：数据库当前值不是该计划批准的新值" % (item_id, field))
                    continue
                if item.get(field) != change.get("old"):
                    scope_problems.append(
                        "id=%s 字段 %s：JSON 现值与计划记录的原值不一致（JSON 被改过）"
                        % (item_id, field))
                    continue
            writes.setdefault(item_id, {})[field] = row.get(field)

    if name_conflicts:
        problems.append("同 id 名称不一致（名称受保护，禁止自动覆盖）：%s"
                        % [(c["id"], c["json"], c["db"]) for c in name_conflicts])
    if scope_problems:
        problems.extend(scope_problems)

    return {
        "payload": payload,
        "db_rows": db_rows,
        "writes": writes,
        "problems": problems,
        "missing_in_db": missing_in_db,
        "missing_in_json": missing_in_json,
        "duplicate_ids": duplicates,
        "illegal_ids": illegal,
        "name_conflicts": name_conflicts,
        "skipped": skipped,
        "scoped": scope is not None and not full_restore,
        "full_restore": bool(full_restore),
    }


def _write_json_fields(json_path, payload, writes, backups_dir, allow_official,
                       require_backup=False):
    """把 writes 写进 JSON（原子替换），返回 (备份路径, 写入字段数)。"""
    payload_items = {item.get("id"): item for item in payload["items"]}
    count = 0
    for item_id, fields in writes.items():
        item = payload_items.get(item_id)
        if item is None:
            continue
        for field, value in fields.items():
            item[field] = value
            count += 1
    if not count:
        return None, 0

    backup_path = None
    if require_backup or allow_official or backups_dir is not None:
        backup_path = _backup_json_original(json_path, backups_dir)
    payload["updated_at"] = database_now_date()
    try:
        _atomic_write_json(json_path, payload)
    except HeritageUpdateError as exc:
        raise HeritageUpdateError(
            "JSON 写入失败（原件已保留%s）：%s"
            % ("，备份：" + str(backup_path) if backup_path else "", exc))
    return backup_path, count


def sync_json_from_db(db_path=None, json_path=None, allow_official=False,
                      backups_dir=None, fields=None, scope=None,
                      full_restore=False, confirm_restore=False):
    """把数据库中的业务字段同步到 JSON（不新增、不删除记录）。

    两种模式必须明确区分：
    - 普通同步（scope 给出审核计划条目）：只写审核通过的 id+字段，
      并逐项核对 JSON 旧值与数据库新值；其它差异只报告，绝不覆盖；
    - 全量恢复（full_restore=True）：用数据库覆盖 JSON 全部业务字段，
      必须带 confirm_restore 且强制保留 JSON 原件备份。

    阻断规则（发现问题直接抛 HeritageUpdateError，不写任何文件）：
    - 正式 JSON 未获授权，或试图用临时库覆盖正式 JSON；
    - id 重复、非法、两边不完整，或同 id 名称不一致；
    - 审核范围内字段的旧值/新值对不上（JSON 被改过或库不是预期状态）。
    """
    target = Path(json_path)
    _guard_official_json(target, db_path, allow_official)

    # 必须明确二选一：要么给出审核范围（普通同步），要么显式全量恢复。
    # 不允许“两者都不给”就默默覆盖全部差异。
    if not full_restore and scope is None:
        raise HeritageUpdateError(
            "未提供审核范围（scope）：普通同步必须绑定已审阅的 id+字段；"
            "如需用数据库整体覆盖 JSON，请使用 --sync-only <JSON> --confirm-restore")

    pre = inspect_sync_target(db_path, json_path,
                              scope=None if full_restore else scope,
                              full_restore=full_restore, fields=fields)
    if pre["problems"]:
        raise HeritageUpdateError("同步前检查未通过：" + "；".join(pre["problems"]))
    if full_restore and not confirm_restore:
        raise HeritageUpdateError(
            "全量恢复会用数据库覆盖 JSON 的全部业务字段，必须显式加 --confirm-restore")

    backup_path, count = _write_json_fields(
        json_path, pre["payload"], pre["writes"], backups_dir, allow_official,
        require_backup=full_restore)

    # 同步结束后独立做一次一致性验证（不复用上面的判断结果）
    post = check_consistency(db_path, json_path)
    status = "restored" if (full_restore and count) else (
        "synced" if count else "already_consistent")
    return {
        "status": status,
        "mode": "full_restore" if full_restore else "scoped",
        "json_path": str(target),
        "changed_ids": sorted(pre["writes"].keys()),
        "changed_fields": count,
        "missing_in_db": pre["missing_in_db"],
        "missing_in_json": pre["missing_in_json"],
        "duplicate_ids": pre["duplicate_ids"],
        "name_conflicts": pre["name_conflicts"],
        "skipped_fields": pre["skipped"],
        "backup": str(backup_path) if backup_path else None,
        "post_check": post,
    }


def database_now_date():
    """返回北京时间的日期字符串（与项目其他模块的时区口径一致）。"""
    return now_cn().strftime("%Y-%m-%d")


def check_consistency(db_path=None, json_path=None):
    """一致性检查：逐条逐字段比对数据库与 JSON，返回差异清单。

    只比较两边共有的业务字段，不判断哪边“更对”，也不自动修改任何文件。
    """
    payload = _read_json_items(json_path)
    db_rows, db_exists, table_exists = read_db_snapshot(db_path)
    if not db_exists or not table_exists:
        raise HeritageUpdateError("数据库或 heritage 表不存在，无法做一致性检查")

    diffs = []
    ids = [item.get("id") for item in payload["items"]]
    duplicates = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
    json_ids = set(ids)

    for item in payload["items"]:
        item_id = item.get("id")
        row = db_rows.get(item_id)
        if row is None:
            diffs.append({"id": item_id, "field": "id", "db": None,
                          "json": item.get("name"), "message": "JSON 有、数据库没有"})
            continue
        for field in UPDATABLE_FIELDS + ("name",):
            if item.get(field) != row.get(field):
                diffs.append({"id": item_id, "field": field,
                              "db": row.get(field), "json": item.get(field)})

    for db_id, row in db_rows.items():
        if db_id not in json_ids:
            diffs.append({"id": db_id, "field": "id", "db": row.get("name"),
                          "json": None, "message": "数据库有、JSON 没有"})

    diffs.sort(key=lambda entry: (entry["id"], entry["field"]))
    return {
        "db_path": str(Path(db_path) if db_path is not None else DEFAULT_DB_PATH),
        "json_path": str(Path(json_path)),
        "db_total": len(db_rows),
        "json_total": len(payload["items"]),
        "duplicate_ids": duplicates,
        "consistent": (not diffs) and (not duplicates),
        "diff_count": len(diffs),
        "diffs": diffs,
    }


# ---------------------------------------------------------------------------
# 五、文本报告与命令行
# ---------------------------------------------------------------------------

def _format_value(value):
    """把字段值格式化成完整可读文本。

    这里**不做截断**：人工审阅要看到完整原值与新值，
    截成 48 字会让审阅者无法判断长段历史/来源的真实差异。
    """
    if value is None:
        return "NULL"
    text = str(value)
    return text if text.strip() else "（空字符串）"


STATUS_TEXT = {
    "preview": "只读预览",
    "applied": "已写入并提交",
    "no_changes": "没有差异，未写入",
    "blocked": "数据校验未通过，未写入",
    "refused": "授权条件未满足，未写入",
    "plan_mismatch": "计划与当前数据不一致，未写入",
    "backup_failed": "备份失败，未写入",
    "rolled_back": "写入失败并已完整回滚",
    "sync_failed": "库已提交，但 JSON 同步失败（需要恢复）",
}


def format_report(report, dry_run=True):
    """把报告格式化成适合人工阅读的中文文本（差异值不截断）。"""
    lines = []
    mode = "只读预览（未写入任何数据）" if dry_run else "执行更新"
    status = report.get("status")
    lines.append("=" * 72)
    lines.append("非遗资料安全更新工具 · %s" % mode)
    lines.append("审核文件：%s" % report["json_path"])
    lines.append("数据库　：%s" % report["db_path"])
    lines.append("候选 %d 条 / 数据库 %d 条" % (report["json_total"], report["db_total"]))
    lines.append("状态：%s（%s）" % (status, STATUS_TEXT.get(status, "")))
    if report.get("fields_arg") is not None:
        lines.append("字段范围：--fields %s" % report["fields_arg"])
    if report.get("backup"):
        lines.append("数据库备份：%s" % report["backup"])
    if report.get("plan_digest"):
        lines.append("计划摘要：%s" % report["plan_digest"])

    diff = report["diff"]
    total_fields = sum(len(entry["fields"]) for entry in diff["updates"])
    lines.append("待更新记录 %d 条 / 字段 %d 处；无需更新 %d 条；跳过 %d 条"
                 % (len(diff["updates"]), total_fields,
                    len(diff["unchanged"]), len(diff["skipped"])))

    for entry in diff["updates"]:
        lines.append("-" * 72)
        lines.append("id=%s %s" % (entry["id"], entry["name"]))
        for change in entry["fields"]:
            lines.append("  [%s]" % change["field"])
            lines.append("    原值：%s" % _format_value(change["old"]))
            lines.append("    新值：%s" % _format_value(change["new"]))

    if diff["errors"]:
        lines.append("-" * 72)
        lines.append("问题（%d）：" % len(diff["errors"]))
        for entry in diff["errors"]:
            lines.append("  id=%s %s [%s] %s" % (
                entry.get("id"), entry.get("name", ""), entry.get("field", ""),
                entry.get("message", "")))

    if diff["db_only"]:
        lines.append("-" * 72)
        lines.append("仅数据库存在（不会删除）：%s"
                     % "、".join("%s:%s" % (e["id"], e["name"]) for e in diff["db_only"]))

    if report.get("plan_problems"):
        lines.append("=" * 72)
        lines.append("计划核对未通过（%d 项）：" % len(report["plan_problems"]))
        for problem in report["plan_problems"]:
            lines.append("  - %s" % problem)
        lines.append("处理建议：重新执行预览并用 --write-plan 生成新计划，人工确认后再 --apply --plan。")

    if report.get("validation_blockers"):
        lines.append("=" * 72)
        lines.append("数据校验未通过（--allow-official 不能跳过这几项）：")
        for blocker in report["validation_blockers"]:
            lines.append("  - %s" % blocker)

    if report.get("authorization_blockers"):
        lines.append("=" * 72)
        lines.append("授权限制（需要人工确认后才能解除）：")
        for blocker in report["authorization_blockers"]:
            lines.append("  - %s" % blocker)

    if report.get("sync_precheck"):
        pre = report["sync_precheck"]
        lines.append("=" * 72)
        lines.append("JSON 同步预检（写库前）：%s" % pre.get("status"))
        if pre.get("pending_fields") is not None:
            lines.append("  计划内待同步字段：%s" % pre["pending_fields"])
        for problem in pre.get("problems") or []:
            lines.append("  - %s" % problem)
        for entry in (pre.get("skipped") or [])[:20]:
            lines.append("  仅报告（未获批）：id=%s %s —— %s"
                         % (entry.get("id"), entry.get("field"), entry.get("reason")))

    if report.get("json_sync"):
        sync = report["json_sync"]
        lines.append("=" * 72)
        lines.append("JSON 同步：%s（模式：%s）"
                     % (sync.get("status"), sync.get("mode", "scoped")))
        for key in ("json_path", "backup"):
            if sync.get(key):
                lines.append("  %s：%s" % (key, sync[key]))
        if sync.get("changed_fields") is not None:
            lines.append("  已同步字段数：%s" % sync["changed_fields"])
        for key in ("missing_in_db", "missing_in_json", "duplicate_ids"):
            if sync.get(key):
                lines.append("  %s：%s" % (key, sync[key]))
        if sync.get("name_conflicts"):
            lines.append("  名称不一致（已保护，未覆盖）：%s"
                         % [(c["id"], c["json"], c["db"]) for c in sync["name_conflicts"]])
        if sync.get("skipped_fields"):
            lines.append("  未获批字段（未同步）：%s" % sync["skipped_fields"][:20])
        post = sync.get("post_check") or {}
        if post:
            lines.append("  同步后独立一致性检查：%s（差异 %s 处）"
                         % ("一致" if post.get("consistent") else "存在差异",
                            post.get("diff_count")))
        if sync.get("message"):
            lines.append("  原因：%s" % sync["message"])
        if sync.get("hint"):
            lines.append("  恢复建议：%s" % sync["hint"])

    if report.get("post_check"):
        lines.append("=" * 72)
        lines.append("同步后仍有差异（%s 处，仅报告、不覆盖）：%s"
                     % (report["post_check"].get("diff_count"),
                        report["post_check"].get("note", "")))

    lines.append("=" * 72)
    lines.append("退出码：0 成功/一致；1 不一致或检查失败；2 写库前阻断；"
                 "3 备份失败或已回滚；4 库已提交但 JSON 未同步；5 参数或使用错误")
    return "\n".join(lines)


def _exit_code_for(report):
    """把执行结果映射成明确的退出码，避免“失败也返回 0”。"""
    status = report.get("status")
    if status in ("applied", "no_changes"):
        return EXIT_OK
    if status == "sync_failed":
        return EXIT_SYNC_FAILED
    if status in ("backup_failed", "rolled_back"):
        return EXIT_ROLLED_BACK
    if status in ("blocked", "refused", "plan_mismatch"):
        return EXIT_BLOCKED
    return EXIT_USAGE


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="非遗资料安全更新工具：默认只读预览，加 --apply 才写入；"
                    "退出码 0/1/2/3/4/5 见报告末尾")
    parser.add_argument("--json", dest="json_path", default=None,
                        help="审核用的候选 JSON（默认 docs/S8.5_heritage_data_reviewed.json）")
    parser.add_argument("--db", dest="db_path", default=None,
                        help="数据库路径（默认 data/app.db，建议指向临时副本）")
    parser.add_argument("--fields", dest="fields", default=None,
                        help="进一步收窄可更新字段，逗号分隔，如 level,region（不能传空字符串）")
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只预览）")
    parser.add_argument("--backups-dir", dest="backups_dir", default=None,
                        help="备份目录（默认数据库同级的 backups）")
    parser.add_argument("--write-plan", dest="write_plan", default=None,
                        help="把本次预览固化成计划文件（人工审阅后配合 --plan 执行）")
    parser.add_argument("--plan", dest="plan", default=None,
                        help="执行 --apply 时绑定的已审阅计划文件")
    parser.add_argument("--sync-json", dest="sync_json", default=None,
                        help="写入成功后，把结果同步到指定的 JSON 副本")
    parser.add_argument("--sync-only", dest="sync_only", default=None,
                        help="只从数据库重建指定 JSON（用于同步失败后的恢复）")
    parser.add_argument("--check-consistency", dest="check_json", default=None,
                        help="只做一致性检查，不写任何文件；不一致时退出码为 1")
    parser.add_argument("--allow-official", action="store_true",
                        help="人工批准后解除正式库/正式 JSON 的授权限制（不解除数据校验；"
                             "正式更新还必须有 --plan 与配套正式 JSON）")
    parser.add_argument("--confirm-restore", action="store_true",
                        help="配合 --sync-only 使用：确认执行“全量恢复”（会用数据库覆盖 JSON 全部业务字段）")
    args = parser.parse_args(argv)

    try:
        if args.check_json:
            result = check_consistency(args.db_path, args.check_json)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if not result["consistent"]:
                print("[提示] 两侧存在差异（或 JSON 有重复 id）。可执行 "
                      "--sync-only <JSON> 从库重建（会先备份原件），或核对后重新生成计划。")
                return EXIT_INCONSISTENT
            return EXIT_OK

        if args.sync_only:
            try:
                # --sync-only 属于“全量恢复”：会用数据库覆盖 JSON 的全部业务字段，
                # 所以要求额外的 --confirm-restore，并且必须留 JSON 原件备份。
                result = sync_json_from_db(
                    args.db_path, args.sync_only, allow_official=args.allow_official,
                    backups_dir=args.backups_dir, full_restore=True,
                    confirm_restore=args.confirm_restore)
            except (HeritageUpdateError, OSError) as exc:
                print("[同步失败] %s" % exc)
                print("[恢复建议] 数据库本身未修改；请依次检查：1) JSON 路径是否存在且可写；"
                      "2) 重新执行 --sync-only；3) 用 --check-consistency 复核。")
                return EXIT_INCONSISTENT
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return EXIT_OK

        if args.apply:
            report = apply_update(
                db_path=args.db_path, json_path=args.json_path, fields_arg=args.fields,
                backups_dir=args.backups_dir, sync_json_path=args.sync_json,
                allow_official=args.allow_official, plan_path=args.plan)
            print(format_report(report, dry_run=False))
            return _exit_code_for(report)

        report = preview_update(args.db_path, args.json_path, args.fields,
                                allow_official=args.allow_official)
        if args.write_plan:
            document = write_plan(report, args.write_plan)
            print("[计划] 已写入 %s" % args.write_plan)
            print("[计划] 摘要 %s" % document["digest"])
        print(format_report(report, dry_run=True))
        return EXIT_OK if report["data_ok"] else EXIT_BLOCKED
    except HeritageUpdateError as exc:
        print("[错误] %s" % exc)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
