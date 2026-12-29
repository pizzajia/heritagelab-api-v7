"""非遗资料 JSON → SQLite 安全导入工具（S8.1）。

本文件只做四件事：
1. 读取 data/heritage_data.json（兼容 UTF-8 与 UTF-8 BOM）；
2. 校验 JSON 结构与每条资料的必填字段、可选字段、来源是否待核实；
3. 与 heritage 表做差异分析（新增 / 无需更新 / 严重冲突 / 内容差异 / 库中独有）；
4. 提供只读预览（dry-run）与“只插入缺失记录”的安全导入函数；
   正式写入前会自动创建独立备份并校验，备份不可用则终止导入。

安全原则（与项目规则、计划书 5.6 一致）：
- 预览默认只读，不建库、不建表、不写任何数据；
- 导入只在单个事务内插入数据库不存在的记录，绝不覆盖已有记录；
- 不使用 INSERT OR REPLACE，不删除整表重建，不动其他业务表；
- 严重错误（结构损坏、id 重复、同名不同 id 等）一律阻止导入；
- 资料不完整、来源待核实只输出警告，不擅自补写文化内容。

命令行用法（在项目根目录）：
    .\\.venv\\Scripts\\python.exe -m backend.db.seed_heritage --dry-run
    .\\.venv\\Scripts\\python.exe -m backend.db.seed_heritage            # 不传参数也是只读预览
    .\\.venv\\Scripts\\python.exe -m backend.db.seed_heritage --apply    # 真正写入（本阶段不对正式库执行）
"""
import argparse
import json
import os
import sqlite3
from pathlib import Path

from backend import config
from backend.db import database
from backend.db.database import SQLITE_MAX_INTEGER
from backend.utils.time_utils import format_datetime, now_cn

# 默认的 JSON 源文件与数据库路径（都来自 config，避免各处硬编码）
DEFAULT_JSON_PATH = config.BASE_DIR / "data" / "heritage_data.json"
DEFAULT_DB_PATH = config.DB_PATH

# 必填字段：缺失或为空都会阻止导入
REQUIRED_FIELDS = ("id", "name", "category", "region", "description", "source")
# 可选字段：允许缺失，缺失时数据库存 NULL（不编造内容）
OPTIONAL_FIELDS = ("level", "history", "craft_process", "pattern", "color")
# 已知字段集合，用于发现未知字段
KNOWN_FIELDS = ("id",) + REQUIRED_FIELDS[1:] + OPTIONAL_FIELDS

# 参与“内容差异”比对的字段（不含 created_at / cover_file_id 这两个数据库专属字段）
COMPARED_FIELDS = (
    "name", "category", "level", "region", "description",
    "history", "craft_process", "pattern", "color", "source",
)

# 计划书 3.2 提到的常见门类。只用于“合理性提示”，不做强制限制。
KNOWN_CATEGORIES = (
    "民间文学", "传统音乐", "传统舞蹈", "传统戏剧", "曲艺",
    "传统体育、游艺与杂技", "传统美术", "传统技艺", "传统医药", "民俗",
)
# 常见非遗级别。只做格式提示，不自动修改级别。
KNOWN_LEVELS = ("国家级", "省级", "市级", "县级")

# SQLITE_MAX_INTEGER（SQLite 可存储的最大正整数）定义在 backend/db/database.py，
# 这里通过上面的 import 直接复用，避免两处数字不一致。


class HeritageSeedError(Exception):
    """数据存在严重错误或冲突，本次导入被拒绝（调用方据此提示用户）。"""


class ValidationResult:
    """JSON 校验结果。

    items    ：通过结构校验、可以参与差异分析的记录；
    errors   ：严重错误（阻止导入）；
    warnings ：资料不完整、来源待核实等提示（不阻止导入）。
    """

    def __init__(self):
        self.items = []
        self.errors = []
        self.warnings = []

    @property
    def ok(self):
        """没有严重错误才算通过校验。"""
        return not self.errors


def _issue(item_id, name, field, message):
    """统一的问题描述结构，方便测试和报告按字段读取。"""
    return {"id": item_id, "name": name or "", "field": field, "message": message}


# ---------------------------------------------------------------------------
# 一、读取与校验 JSON
# ---------------------------------------------------------------------------

def load_heritage_json(json_path=None):
    """读取并校验非遗 JSON 源文件，返回 ValidationResult。"""
    path = Path(json_path) if json_path is not None else DEFAULT_JSON_PATH
    result = ValidationResult()

    if not path.exists():
        result.errors.append(_issue(None, "", "", "JSON 文件不存在：%s" % path))
        return result

    try:
        # utf-8-sig 既能读普通 UTF-8，也能自动去掉 UTF-8 BOM
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        # 文件不是 UTF-8（例如被存成 GBK）：给出清晰中文提示，而不是抛堆栈
        result.errors.append(_issue(
            None, "", "",
            "JSON 文件不是有效的 UTF-8 编码，请另存为 UTF-8（可带 BOM）后重试",
        ))
        return result
    except OSError as exc:
        result.errors.append(_issue(None, "", "", "JSON 文件读取失败：%s" % exc))
        return result

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        result.errors.append(_issue(
            None, "", "",
            "JSON 语法错误：第 %d 行第 %d 列，%s" % (exc.lineno, exc.colno, exc.msg),
        ))
        return result

    return validate_payload(payload)


def validate_payload(payload):
    """校验已经解析成 Python 对象的 JSON 内容。"""
    result = ValidationResult()

    if not isinstance(payload, dict):
        result.errors.append(_issue(None, "", "", "根节点必须是 JSON 对象（形如 {...}）"))
        return result

    # version / updated_at 只做结构提示，缺失不影响导入
    for key in ("version", "updated_at"):
        if key not in payload:
            result.warnings.append(_issue(None, "", key, "缺少元信息字段 %s" % key))
        elif not isinstance(payload[key], str):
            result.warnings.append(_issue(None, "", key, "元信息字段 %s 应为字符串" % key))

    if "items" not in payload:
        result.errors.append(_issue(None, "", "items", "缺少 items 字段"))
        return result

    raw_items = payload["items"]
    if not isinstance(raw_items, list):
        result.errors.append(_issue(None, "", "items", "items 必须是列表"))
        return result

    seen_ids = set()
    name_groups = {}

    for position, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            result.errors.append(_issue(
                None, "", "", "items 第 %d 项不是对象" % position,
            ))
            continue

        error_count_before = len(result.errors)
        item = _validate_item(raw, position, result)

        if not result.errors[error_count_before:]:
            # 这一条没有新增严重错误，才参与后续差异分析
            item_id = item["id"]
            if item_id in seen_ids:
                result.errors.append(_issue(
                    item_id, item.get("name"), "id", "id 重复：%s" % item_id,
                ))
            else:
                seen_ids.add(item_id)
                result.items.append(item)
                # 记录名称，用于后面发现“疑似重复项目”
                key = (item.get("name") or "").replace(" ", "").casefold()
                name_groups.setdefault(key, []).append(item_id)

    # 疑似重复项目名称：同一名称对应多个不同 id
    for key, ids in name_groups.items():
        if key and len(ids) > 1:
            result.warnings.append(_issue(
                None, "", "name", "疑似重复项目名称（id：%s）" % "、".join(str(i) for i in ids),
            ))

    return result


def _validate_item(raw, position, result):
    """校验单条资料，并把发现的问题写入 result。返回整理后的字典。"""
    raw_id = raw.get("id")
    raw_name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    label = "items 第 %d 项" % position

    # —— id：必须是正整数，且不能用 True / False 冒充 ——
    if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
        result.errors.append(_issue(
            raw_id if not isinstance(raw_id, bool) else None, raw_name, "id",
            "%s 的 id 必须是正整数，当前为 %r" % (label, raw_id),
        ))
    elif raw_id > SQLITE_MAX_INTEGER:
        # 超出 SQLite 64 位有符号整数范围：预览阶段就拒绝，避免写入时失真
        result.errors.append(_issue(
            raw_id, raw_name, "id",
            "%s 的 id 超出 SQLite 可存储范围（最大 %d），当前为 %d"
            % (label, SQLITE_MAX_INTEGER, raw_id),
        ))

    # —— 未知字段：只提示，不阻断 ——
    for key in raw:
        if key not in KNOWN_FIELDS:
            result.warnings.append(_issue(
                raw_id if isinstance(raw_id, int) else None, raw_name, key,
                "%s 含未知字段 %s，导入时会被忽略" % (label, key),
            ))

    # —— 必填文本字段：name / category / source 必须非空 ——
    for field in ("name", "category", "source"):
        value = raw.get(field)
        if not isinstance(value, str):
            result.errors.append(_issue(
                raw_id if isinstance(raw_id, int) else None, raw_name, field,
                "%s 缺少必要的文本字段 %s" % (label, field),
            ))
        elif not value.strip():
            result.errors.append(_issue(
                raw_id, raw_name, field, "%s 的 %s 不能为空" % (label, field),
            ))

    # —— region / description：必须是字符串，空值只提示 ——
    for field in ("region", "description"):
        value = raw.get(field)
        if value is None:
            result.warnings.append(_issue(
                raw_id if isinstance(raw_id, int) else None, raw_name, field,
                "%s 缺少 %s（资料不完整）" % (label, field),
            ))
        elif not isinstance(value, str):
            result.errors.append(_issue(
                raw_id if isinstance(raw_id, int) else None, raw_name, field,
                "%s 的 %s 必须是字符串" % (label, field),
            ))
        elif not value.strip():
            result.warnings.append(_issue(
                raw_id, raw_name, field, "%s 的 %s 为空（资料不完整）" % (label, field),
            ))

    # —— 可选字段：类型必须是字符串或 None ——
    missing_optional = []
    for field in OPTIONAL_FIELDS:
        if field not in raw or raw[field] is None:
            missing_optional.append(field)
            continue
        if not isinstance(raw[field], str):
            result.errors.append(_issue(
                raw_id if isinstance(raw_id, int) else None, raw_name, field,
                "%s 的 %s 必须是字符串或 null" % (label, field),
            ))
        elif field == "level" and raw[field] not in KNOWN_LEVELS:
            result.warnings.append(_issue(
                raw_id, raw_name, "level",
                "%s 的 level 值 %r 不在常见级别范围内，请核实" % (label, raw[field]),
            ))

    if missing_optional:
        result.warnings.append(_issue(
            raw_id if isinstance(raw_id, int) else None, raw_name, "optional",
            "%s 缺少可选字段：%s（数据库将存 NULL，不自动补写）"
            % (label, "、".join(missing_optional)),
        ))

    # —— 分类合理性：不在常见门类里只提示 ——
    category = raw.get("category")
    if isinstance(category, str) and category.strip() and category not in KNOWN_CATEGORIES:
        result.warnings.append(_issue(
            raw_id if isinstance(raw_id, int) else None, raw_name, "category",
            "%s 的 category 值 %r 不在常见门类中，请核实" % (label, category),
        ))

    # —— 来源待核实：如实提示，不认定为已权威核实 ——
    source = raw.get("source")
    if isinstance(source, str) and ("待核实" in source or "待补充" in source):
        result.warnings.append(_issue(
            raw_id if isinstance(raw_id, int) else None, raw_name, "source",
            "%s 的 source 为待核实来源：%s" % (label, source),
        ))

    # 输出整理后的字典：只保留已知字段，缺失的可选字段补 None（写入数据库即 NULL）
    item = {"id": raw.get("id")}
    for field in KNOWN_FIELDS[1:]:
        item[field] = raw.get(field)
    return item


# ---------------------------------------------------------------------------
# 二、只读读取数据库并与 JSON 比对
# ---------------------------------------------------------------------------

def _connect_readonly(path):
    """以只读方式打开数据库（不会创建文件，也不会写入任何内容）。

    用 Path.as_uri() 拼 URI，能正确处理中文、空格、# 等特殊字符；
    再追加 ?mode=ro 保证只读。
    """
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=database.CONNECT_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    return conn


def read_db_snapshot(db_path=None):
    """只读读取 heritage 表全部记录。

    返回 (rows, db_exists, table_exists)：
    - rows：{id: 字段字典}；
    - db_exists：数据库文件是否存在（不存在时不会创建）；
    - table_exists：heritage 表是否存在（不存在时不会建表）。
    """
    path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if not path.exists():
        return {}, False, False

    conn = _connect_readonly(path)
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='heritage'"
        ).fetchone()
        if row is None:
            return {}, True, False
        rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM heritage")}
        return rows, True, True
    finally:
        conn.close()


def analyze_diff(items, db_rows):
    """比对 JSON 记录与数据库记录，返回差异明细。

    分类规则（计划书本阶段要求）：
    - 新增：JSON 有、数据库没有；
    - 无需更新：id 与全部共有字段都一致；
    - 严重冲突：同 id 但名称不同（必须停止导入）；
    - 内容差异：同 id 同名称但其他字段不同（只报告，本阶段不覆盖）；
    - 仅数据库存在：数据库有、JSON 没有（只报告，绝不删除）。
    """
    diff = {
        "to_insert": [],
        "unchanged": [],
        "name_conflicts": [],
        "content_diffs": [],
        "db_only": [],
    }
    json_ids = set()

    for item in items:
        item_id = item["id"]
        json_ids.add(item_id)
        db_row = db_rows.get(item_id)

        if db_row is None:
            diff["to_insert"].append({"id": item_id, "name": item.get("name")})
            continue

        db_name = (db_row.get("name") or "").strip()
        json_name = (item.get("name") or "").strip()
        if db_name != json_name:
            diff["name_conflicts"].append({
                "id": item_id,
                "json_name": item.get("name"),
                "db_name": db_row.get("name"),
            })
            continue

        fields = []
        for field in COMPARED_FIELDS:
            json_value = item.get(field)
            db_value = db_row.get(field)
            if json_value != db_value:
                # 可选字段在 JSON 里缺失时，不得用它覆盖数据库已有内容
                suggestion = (
                    "保留数据库原值，不覆盖"
                    if json_value is None else "以实际资料为准，待人工确认"
                )
                fields.append({
                    "field": field,
                    "json": json_value,
                    "db": db_value,
                    "suggestion": suggestion,
                })

        if fields:
            diff["content_diffs"].append({
                "id": item_id,
                "name": item.get("name"),
                "fields": fields,
            })
        else:
            diff["unchanged"].append({"id": item_id, "name": item.get("name")})

    for db_id, db_row in db_rows.items():
        if db_id not in json_ids:
            diff["db_only"].append({"id": db_id, "name": db_row.get("name")})

    # 输出顺序保持稳定，方便人工核对与测试
    for key in ("to_insert", "unchanged", "name_conflicts", "content_diffs", "db_only"):
        diff[key].sort(key=lambda row: row["id"])
    return diff


def preview_heritage(db_path=None, json_path=None):
    """只读预览：校验 JSON + 比对数据库，不写任何数据。"""
    validation = load_heritage_json(json_path)
    db_rows, db_exists, table_exists = read_db_snapshot(db_path)
    diff = analyze_diff(validation.items, db_rows)

    blockers = []
    if validation.errors:
        blockers.append("JSON 存在 %d 项严重错误" % len(validation.errors))
    if diff["name_conflicts"]:
        blockers.append("存在 %d 项同 id 不同名称的严重冲突" % len(diff["name_conflicts"]))
    if not db_exists:
        blockers.append("数据库文件不存在：%s" % (Path(db_path) if db_path else DEFAULT_DB_PATH))
    elif not table_exists:
        blockers.append("数据库缺少 heritage 表，需先初始化")

    return {
        "json_path": str(Path(json_path) if json_path is not None else DEFAULT_JSON_PATH),
        "db_path": str(Path(db_path) if db_path is not None else DEFAULT_DB_PATH),
        "json_total": len(validation.items),
        "db_total": len(db_rows),
        "db_exists": db_exists,
        "table_exists": table_exists,
        "errors": validation.errors,
        "warnings": validation.warnings,
        "diff": diff,
        "blockers": blockers,
        "safe_to_import": not blockers,
    }


# ---------------------------------------------------------------------------
# 三、安全导入（本阶段只允许对临时数据库实际执行）
# ---------------------------------------------------------------------------

# 备份默认目录名：与数据库文件同级，正式库即 data/backups
BACKUP_DIR_NAME = "backups"


def _reserve_backup_path(target_dir, stem):
    """以“独占创建”方式占住一个备份文件名，保证绝不覆盖已有备份。

    文件名沿用现有习惯：数据库名_北京时间时间戳.db。
    之前直接用 sqlite3.connect(路径) 会“打开已存在的文件”，
    如果两次备份拿到同一个时间戳，第二次就会把第一次的备份冲掉。

    现在改为：
    1. 用 os.open(..., O_CREAT | O_EXCL) 创建文件：文件已存在时系统直接报错，
       不可能覆盖；
    2. 一旦重名，就在后面追加 _1、_2…… 继续尝试，直到独占创建成功；
    3. 返回的文件由我们创建，后续才可以安全地写入或清理。
    """
    stamp = now_cn().strftime("%Y%m%d_%H%M%S_%f")
    base = "%s_%s" % (stem, stamp)

    for index in range(1000):
        name = base + (".db" if index == 0 else "_%d.db" % index)
        candidate = target_dir / name
        try:
            fd = os.open(str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue          # 名字已被占用：换下一个后缀，绝不覆盖
        except OSError as exc:
            raise HeritageSeedError(
                "无法创建备份文件 %s（%s），已终止导入" % (candidate, exc))
        os.close(fd)          # 只占住文件名，实际内容交给 SQLite 写入
        return candidate

    raise HeritageSeedError("备份文件重名次数过多（超过 1000 次），已终止导入")


def _copy_database(source_path, target_path):
    """用 SQLite backup() 把源库复制到备份文件。

    连接管理要点（Windows 修复）：
    源连接、目标连接都必须在函数返回或抛错前关闭。
    如果连接没关就去删除备份文件，Windows 会报
    PermissionError: [WinError 32]，并留下 0 字节残文件。
    这里用两层 try/finally 保证“先关连接，再回到上层处理异常”。
    """
    src = _connect_readonly(source_path)
    try:
        dst = sqlite3.connect(str(target_path))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()


def create_verified_backup(db_path=None, backups_dir=None):
    """正式写入前创建独立备份，并校验备份可用。

    为什么必须先备份？
    data/app.db 以后会同时保存用户账号、聊天记录、生成图片记录与作品，
    一旦导入过程出现意外，损失的不只是非遗资料。

    流程：
    1. 用独占方式占住一个全新的备份文件名（绝不覆盖旧备份）；
    2. 用 SQLite 官方 backup() 复制（不直接复制文件，避免复制到“写了一半”的状态）；
    3. 关好连接后，以只读方式校验 integrity_check 与 heritage 记录数；
    4. 任一步失败：只删除本次创建的那个不完整文件，抛出 HeritageSeedError 终止导入。

    返回：备份文件路径（Path）。
    """
    source = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    target_dir = (
        Path(backups_dir) if backups_dir is not None
        else source.parent / BACKUP_DIR_NAME
    )

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HeritageSeedError("无法创建备份目录 %s（%s），已终止导入" % (target_dir, exc))

    source_rows, _exists, _table = read_db_snapshot(source)
    expected_count = len(source_rows)

    backup_path = _reserve_backup_path(target_dir, source.stem)

    try:
        _copy_database(source, backup_path)
        _verify_backup(backup_path, expected_count)
    except Exception as exc:
        # 此时 _copy_database / _verify_backup 内部连接都已关闭，删除才安全。
        # 只清理“本次独占创建”的文件；已有备份永远不会被删除。
        try:
            if backup_path.exists():
                backup_path.unlink()
        except OSError as cleanup_exc:
            # 清理失败不掩盖原始原因，只额外提示一行
            print("[备份] 清理不完整备份失败：%s" % cleanup_exc)

        if isinstance(exc, HeritageSeedError):
            raise
        # raise ... from exc 保留原始异常原因，便于排查
        raise HeritageSeedError("备份创建失败（%s），已终止导入" % exc) from exc

    return backup_path


def _verify_backup(backup_path, expected_count):
    """校验备份是否真的可用：文件非空、完整性正常、heritage 记录数正确。"""
    backup_path = Path(backup_path)
    if not backup_path.exists() or backup_path.stat().st_size == 0:
        raise HeritageSeedError("备份校验失败：备份文件不存在或为空，已终止导入")

    try:
        conn = _connect_readonly(backup_path)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise HeritageSeedError("备份校验失败：integrity_check = %s" % integrity)
            backup_count = conn.execute("SELECT COUNT(*) FROM heritage").fetchone()[0]
        finally:
            conn.close()
    except HeritageSeedError:
        raise
    except Exception as exc:
        raise HeritageSeedError("备份校验失败（%s），已终止导入" % exc)

    if backup_count != expected_count:
        raise HeritageSeedError(
            "备份校验失败：备份 heritage 记录数 %d 与源库 %d 不一致，已终止导入"
            % (backup_count, expected_count)
        )


INSERT_SQL = (
    "INSERT INTO heritage "
    "(id, name, category, level, region, description, history, craft_process, "
    " pattern, color, cover_file_id, source, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)"
)


def _insert_item(conn, item, created_at):
    """插入一条缺失记录：保留 JSON 原始 id，cover_file_id 为 NULL。

    单独抽成函数，便于测试模拟“插入中途失败”验证整体回滚。
    """
    conn.execute(INSERT_SQL, (
        item["id"],
        item["name"],
        item["category"],
        item.get("level"),
        item.get("region"),
        item.get("description"),
        item.get("history"),
        item.get("craft_process"),
        item.get("pattern"),
        item.get("color"),
        item.get("source"),
        created_at,
    ))


def import_heritage(db_path=None, json_path=None, backups_dir=None):
    """把 JSON 中数据库尚不存在的非遗记录安全导入。

    要点：
    1. 正式写入前先自动创建独立备份并校验，备份不可用就终止导入；
    2. 事务内重新读取数据库并重新核对冲突（防止预览后数据库发生变化）；
    3. 只 INSERT 缺失 id，绝不更新已有记录；
    4. 任一记录失败，整个事务回滚；
    5. 返回导入前后统计（含备份路径），便于核对。

    参数 backups_dir：备份文件存放目录。默认放在数据库文件同级的 backups 目录：
    正式库是 data/backups，测试用的临时库就是临时目录下的 backups，
    因此测试不会污染项目里的正式备份目录。
    """
    path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    validation = load_heritage_json(json_path)
    if not validation.ok:
        raise HeritageSeedError("JSON 校验未通过，共 %d 项严重错误" % len(validation.errors))

    if not path.exists():
        raise HeritageSeedError("数据库文件不存在：%s（请先运行数据库初始化）" % path)

    # 先只读检查一次：既确认表存在，也判断是否真的有数据要写
    db_rows, _db_exists, table_exists = read_db_snapshot(path)
    if not table_exists:
        raise HeritageSeedError("数据库缺少 heritage 表，已终止导入")

    pre_diff = analyze_diff(validation.items, db_rows)
    if pre_diff["name_conflicts"]:
        raise HeritageSeedError(
            "存在同 id 不同名称的严重冲突，已终止导入：%s"
            % "、".join(str(row["id"]) for row in pre_diff["name_conflicts"])
        )

    stats = {
        "db_total_before": len(db_rows),
        "inserted": 0,
        "skipped": 0,
        "conflicts": 0,
        "db_total_after": len(db_rows),
        "committed": False,
        "diff": pre_diff,
        "warnings": validation.warnings,
        "backup_path": None,
    }

    # 只有确实要写入新记录时才备份：没有新增时不会改动数据库，也就不必生成备份
    if pre_diff["to_insert"]:
        stats["backup_path"] = str(create_verified_backup(path, backups_dir))

    with database.transaction(path, immediate=True) as conn:
        # 事务内重新读取，保证“预览后数据库变化”也能被拦住
        db_rows_now = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM heritage")}
        stats["db_total_before"] = len(db_rows_now)
        stats["diff"] = analyze_diff(validation.items, db_rows_now)
        diff = stats["diff"]

        # 关键一致性检查（S8.2 收尾）：
        # 备份是在上面的“预检查”状态上做的。如果预检查和真正写入之间
        # 数据库被别的连接改动过（增删改任意记录），备份就和实际写入前的状态不一致，
        # 继续写就会出现“没有对应当前状态的备份”。这里直接终止并提示重新预览。
        if db_rows_now != db_rows:
            raise HeritageSeedError(
                "预检查后数据库发生变化（记录数或内容已被修改），"
                "为避免无对应备份的写入，本次导入已终止，请重新运行预览后再导入"
            )

        if diff["name_conflicts"]:
            stats["conflicts"] = len(diff["name_conflicts"])
            raise HeritageSeedError(
                "存在同 id 不同名称的严重冲突，已终止导入：%s"
                % "、".join(str(row["id"]) for row in diff["name_conflicts"])
            )

        # 已存在的记录（内容一致或有差异）一律跳过：本阶段只做“补缺”
        stats["skipped"] = len(diff["unchanged"]) + len(diff["content_diffs"]) \
            + len(diff["db_only"])

        created_at = format_datetime()  # 统一使用北京时间
        insert_ids = {row["id"] for row in diff["to_insert"]}

        # 双保险：凡是要真正写入新记录，必须已经有本轮创建并校验通过的备份
        if insert_ids and not stats["backup_path"]:
            raise HeritageSeedError("未取得本次导入的有效备份，已终止写入")

        for item in validation.items:
            if item["id"] in insert_ids:
                _insert_item(conn, item, created_at)

        stats["inserted"] = len(diff["to_insert"])
        stats["db_total_after"] = conn.execute(
            "SELECT COUNT(*) FROM heritage"
        ).fetchone()[0]

    stats["committed"] = True
    return stats


# ---------------------------------------------------------------------------
# 三之一、首次安装 / 启动时的自动初始化（S11.1）
# ---------------------------------------------------------------------------

def ensure_heritage_ready(db_path=None, json_path=None, backups_dir=None):
    """保证已审核的非遗资料已经进入数据库，只补缺失、绝不覆盖已有数据。

    与 import_heritage 的区别：
    - import_heritage 是“执行导入”，空库和部分缺失都直接写；
    - 本函数先做只读差异检查，用于网站启动和首次安装：
      1. JSON 校验失败、缺表 → 抛 HeritageSeedError（明确原因）；
      2. 同 id 不同名称的冲突 → 抛 HeritageSeedError（不覆盖数据库原值）；
      3. 已有记录内容不同 → 跳过并保留数据库原值（只补缺失 id）；
      4. 没有缺失记录 → 不打开写事务、不生成备份、不改数据库。

    返回字典：
        action       ：unchanged / imported（空库首次导入）/ appended（补齐缺失）
        inserted     ：本次新增条数
        db_total     ：完成后数据库 heritage 总数
        json_total   ：JSON 中的记录总数
        missing_ids  ：仍缺失的 id（正常应为空）
        content_diffs：数据库与 JSON 内容不同的记录数（保留原值，仅提示）
        db_only      ：仅数据库存在的记录数（不删除）
        backup_path  ：本次写入前的备份文件路径（无写入时为 None）
        warnings     ：JSON 校验提示
        diff         ：完整差异明细
    """
    # 注意：默认路径每次动态读取 config.DB_PATH，方便测试替换临时数据库
    path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    validation = load_heritage_json(json_path)
    if not validation.ok:
        first = validation.errors[0]["message"] if validation.errors else "未知错误"
        raise HeritageSeedError(
            "非遗资料 JSON 校验未通过（共 %d 项严重错误，例如：%s），已停止自动初始化"
            % (len(validation.errors), first))

    if not path.exists():
        raise HeritageSeedError("数据库文件不存在：%s（请先运行数据库初始化）" % path)

    db_rows, _db_exists, table_exists = read_db_snapshot(path)
    if not table_exists:
        raise HeritageSeedError("数据库缺少 heritage 表，已停止自动初始化")

    diff = analyze_diff(validation.items, db_rows)
    if diff["name_conflicts"]:
        ids = "、".join(str(row["id"]) for row in diff["name_conflicts"])
        raise HeritageSeedError(
            "检测到同 id 不同名称的非遗资料冲突（id：%s），已保留数据库原值，未做任何覆盖"
            % ids)

    if not diff["to_insert"]:
        # 没有任何缺失记录：只读检查，不写库、不生成备份
        return {
            "action": "unchanged",
            "inserted": 0,
            "db_total": len(db_rows),
            "json_total": len(validation.items),
            "missing_ids": [],
            "content_diffs": len(diff["content_diffs"]),
            "db_only": len(diff["db_only"]),
            "backup_path": None,
            "warnings": validation.warnings,
            "diff": diff,
        }

    # 有缺失记录：复用带“备份 + 事务 + 冲突复核”的安全导入
    stats = import_heritage(path, json_path, backups_dir=backups_dir)
    after_rows, _e, _t = read_db_snapshot(path)
    json_ids = {item["id"] for item in validation.items}
    return {
        "action": "imported" if len(db_rows) == 0 else "appended",
        "inserted": stats["inserted"],
        "db_total": len(after_rows),
        "json_total": len(validation.items),
        "missing_ids": sorted(json_ids - set(after_rows.keys())),
        "content_diffs": len(stats["diff"]["content_diffs"]),
        "db_only": len(stats["diff"]["db_only"]),
        "backup_path": stats["backup_path"],
        "warnings": validation.warnings,
        "diff": stats["diff"],
    }


# ---------------------------------------------------------------------------
# 四、命令行入口
# ---------------------------------------------------------------------------

def format_report(report, dry_run):
    """把预览报告格式化成便于阅读的中文文本。"""
    diff = report["diff"]
    lines = []
    lines.append("=" * 52)
    lines.append("AI非遗文化创作工坊 · 非遗资料导入工具")
    lines.append("=" * 52)
    lines.append("模式：%s" % ("只读预览（dry-run，不会写入任何数据）" if dry_run else "正式导入"))
    lines.append("JSON 源文件：%s" % report["json_path"])
    lines.append("数据库：%s" % report["db_path"])
    if not dry_run:
        lines.append("写入前备份：自动创建独立备份并校验，备份失败则终止导入")
    lines.append("")

    lines.append("[一、数据完整性检查]")
    if report["errors"]:
        lines.append("  严重错误 %d 项：" % len(report["errors"]))
        for issue in report["errors"]:
            lines.append("    - id=%s %s：%s" % (issue["id"], issue["field"], issue["message"]))
    else:
        lines.append("  JSON 结构与必填字段检查：通过")
    if report["warnings"]:
        lines.append("  资料提示 %d 项：" % len(report["warnings"]))
        for issue in report["warnings"]:
            lines.append("    - id=%s %s：%s" % (issue["id"], issue["field"], issue["message"]))
    else:
        lines.append("  资料完整性提示：无")
    lines.append("")

    lines.append("[二、数据库差异]")
    lines.append("  JSON 记录 %d 条 / 数据库记录 %d 条" % (report["json_total"], report["db_total"]))
    lines.append("  无需更新：%d 条" % len(diff["unchanged"]))
    lines.append("  拟新增：%d 条" % len(diff["to_insert"]))
    lines.append("  名称严重冲突：%d 条" % len(diff["name_conflicts"]))
    lines.append("  内容差异（不自动覆盖）：%d 条" % len(diff["content_diffs"]))
    lines.append("  仅数据库存在（不删除）：%d 条" % len(diff["db_only"]))
    lines.append("")

    lines.append("[三、拟新增清单]")
    if diff["to_insert"]:
        for row in diff["to_insert"]:
            lines.append("  id=%s  %s" % (row["id"], row["name"]))
    else:
        lines.append("  无")
    lines.append("")

    lines.append("[四、冲突清单]")
    if diff["name_conflicts"]:
        for row in diff["name_conflicts"]:
            lines.append("  id=%s  JSON名称=%s  数据库名称=%s（严重冲突，停止导入）"
                         % (row["id"], row["json_name"], row["db_name"]))
    else:
        lines.append("  无")
    if diff["content_diffs"]:
        lines.append("  内容差异明细：")
        for row in diff["content_diffs"]:
            for field in row["fields"]:
                lines.append("    id=%s %s 字段 %s：JSON=%r / 数据库=%r（%s）"
                             % (row["id"], row["name"], field["field"],
                                field["json"], field["db"], field["suggestion"]))
    if diff["db_only"]:
        lines.append("  仅数据库存在的记录（保留，不删除）：")
        for row in diff["db_only"]:
            lines.append("    id=%s  %s" % (row["id"], row["name"]))
    lines.append("")

    lines.append("[五、结论]")
    if report["safe_to_import"]:
        lines.append("  具备安全导入条件：只新增缺失记录，不修改已有数据。")
    else:
        lines.append("  不具备安全导入条件：")
        for reason in report["blockers"]:
            lines.append("    - %s" % reason)
    return "\n".join(lines)


def main(argv=None):
    """命令行入口：默认只读预览；必须完整输入 --apply 才真正写入。

    安全说明：
    - allow_abbrev=False：关闭 argparse 的“前缀缩写”，
      因此 --a、--appl 之类不会被当成 --apply，避免误写入正式库；
    - 任何未预期异常都在这里转成一行中文提示，不向命令行抛堆栈。
    """
    parser = argparse.ArgumentParser(
        description="非遗资料 JSON → SQLite 安全导入工具",
        allow_abbrev=False,   # 必须写完整参数名，--apply 不接受任何缩写
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="只读预览（默认行为，不写任何数据）")
    parser.add_argument("--apply", action="store_true",
                        help="真正执行导入（只插入数据库不存在的记录）")
    parser.add_argument("--json", dest="json_path", default=None, help="指定 JSON 源文件路径")
    parser.add_argument("--db", dest="db_path", default=None, help="指定数据库路径")
    args = parser.parse_args(argv)

    if args.apply and args.dry_run:
        print("参数冲突：--apply 与 --dry-run 不能同时使用。")
        return 2

    try:
        return _run(args)
    except HeritageSeedError as exc:
        print("导入失败：%s" % exc)
        return 1
    except Exception as exc:   # 命令行边界的兜底：只输出中文提示，不打印堆栈
        print("工具执行失败：%s" % exc)
        return 1


def _run(args):
    """执行预览或导入，返回退出码。"""
    report = preview_heritage(args.db_path, args.json_path)

    if not args.apply:
        print(format_report(report, dry_run=True))
        return 0 if report["safe_to_import"] else 1

    print(format_report(report, dry_run=False))
    if not report["safe_to_import"]:
        print("已取消导入：预览未通过安全检查。")
        return 1

    stats = import_heritage(args.db_path, args.json_path)

    print("")
    print("[导入结果]")
    print("  导入前总数：%d" % stats["db_total_before"])
    print("  新增数量：%d" % stats["inserted"])
    print("  跳过数量：%d" % stats["skipped"])
    print("  冲突数量：%d" % stats["conflicts"])
    print("  导入后总数：%d" % stats["db_total_after"])
    print("  事务结果：%s" % ("已提交" if stats["committed"] else "未提交"))
    print("  写入前备份：%s" % (stats["backup_path"] or "无（本次无需新增记录）"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
