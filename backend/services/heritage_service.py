"""非遗资料查询服务（SQLite 数据源，S8.2）。

为什么单独放服务层？
- 接口层（api/heritage.py）只负责参数与响应格式；
- 查询逻辑集中在这里，便于以后被问答检索（计划书 3.3.1 的知识检索）复用。

与原有 JSON 实现保持一致的地方（这是本文件最重要的约束）：
1. 列表字段：id、name、category、level、region、description、image_url；
2. 分类顺序：按“首次出现的 id 顺序”，与 JSON 的 dict.fromkeys 结果一致；
3. 搜索范围：name、region、description 三个字段；
4. 搜索规则：先去掉首尾空格，再做不区分大小写的“包含”匹配；
   百分号 % 和下划线 _ 只当普通字符，不做通配符；
5. 排序：始终按 id 升序（稳定顺序）；
6. 详情字段：无封面时保持原结构，存在公开封面时附加 image_url，
   不返回 cover_file_id、物理路径或 created_at。

安全：
- 所有用户输入都通过问号占位符（参数化）传入，绝不拼接 SQL 字符串；
- 关键词用 instr() 而不是 LIKE，因此 % 和 _ 不会被当成通配符；
- 数据库异常不在这里吞掉，交给 main.py 的全局处理器返回 50001，
  绝不“悄悄改回读 JSON”掩盖问题。
"""
import re
from pathlib import Path
from typing import Optional

from backend import config
from backend.db import database
from backend.db.database import SQLITE_MAX_INTEGER

# 列表接口对外字段（与 JSON 版本完全一致）
LIST_FIELDS = ("id", "name", "category", "level", "region", "description", "image_url")

# 详情接口对外字段（与 JSON 记录的键一致，不含数据库专属字段）
DETAIL_FIELDS = (
    "id", "name", "category", "level", "region", "description",
    "history", "craft_process", "pattern", "color", "source",
)

# 公开封面允许的图片类型（与上传/审核校验保持同一口径）
ALLOWED_COVER_MIMES = ("image/jpeg", "image/png", "image/webp", "image/avif")
ALLOWED_COVER_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".avif")
HERITAGE_IMAGE_DIR_NAME = "heritage"
V14_COVER_TABLES = ("heritage_source_record", "heritage_image_license")

# 只有存在“同一项目 + 同一图片 + authorized + 来源属于同一项目 + 许可名称与证据非空”
# 的授权记录时，查询层才返回 cover_path；撤销授权后立即变为 NULL。
_COVER_COLUMN_AUTHORIZED = """(SELECT f.path FROM file_record f
    WHERE f.id = heritage.cover_file_id
      AND f.mime_type IN ('image/jpeg', 'image/png', 'image/webp', 'image/avif')
      AND EXISTS (
          SELECT 1 FROM heritage_image_license l
          JOIN heritage_source_record s ON s.id = l.source_record_id
          WHERE l.heritage_id = heritage.id
            AND l.file_id = heritage.cover_file_id
            AND l.license_status = 'authorized'
            AND s.heritage_id = heritage.id
            AND TRIM(COALESCE(l.license_name, '')) <> ''
            AND TRIM(COALESCE(l.evidence_note, '')) <> ''
      )) AS cover_path"""


def _has_v14_cover_tables(conn) -> bool:
    """检查当前数据库是否具备 v14 授权相关表（v12/v13 旧库继续兼容）。"""
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
            V14_COVER_TABLES,
        ).fetchall()
    except Exception:
        return False
    return len(rows) == len(V14_COVER_TABLES)


def _cover_column(conn) -> str:
    """按数据库版本选择封面查询列；旧库没有授权表时不返回任何封面。"""
    return _COVER_COLUMN_AUTHORIZED if _has_v14_cover_tables(conn) else "NULL AS cover_path"


def _valid_cover_rel_path(path) -> bool:
    """校验数据库中的相对路径是否形如 heritage/<合法文件名>。"""
    if not isinstance(path, str) or not path.startswith(HERITAGE_IMAGE_DIR_NAME + "/"):
        return False
    if not path.lower().endswith(ALLOWED_COVER_SUFFIXES):
        return False
    if any(c in path for c in ("\\", ":", "\x00", "%")):
        return False
    parts = path.split("/")
    if len(parts) < 2 or parts[0] != HERITAGE_IMAGE_DIR_NAME:
        return False
    return all(
        part and not part.startswith(".") and not part.endswith((" ", "."))
        for part in parts
    )


def _cover_url(item_id: int, path: Optional[str]) -> Optional[str]:
    """公开接口只返回受控读取地址；无授权或路径非法时返回 None。"""
    if not _valid_cover_rel_path(path):
        return None
    import os
    origin = os.environ.get("HL_PUBLIC_COVER_ORIGIN", "").rstrip("/")
    return origin + "/api/heritage/%d/image" % int(item_id)


def resolve_heritage_image_path(rel_path):
    """把 heritage/ 下的相对路径解析为真实文件路径，防止目录跳转/符号链接逃逸。

    只接受 heritage/ 目录内已存在的普通文件；任何异常返回 None，不泄露物理路径。
    """
    if not _valid_cover_rel_path(rel_path):
        return None
    try:
        uploads_root = Path(config.UPLOADS_DIR).resolve()
        heritage_dir = (uploads_root / HERITAGE_IMAGE_DIR_NAME).resolve()
        target = (uploads_root / rel_path).resolve()
        if heritage_dir not in target.parents and target.parent != heritage_dir:
            return None
        if not target.is_file():
            return None
        return target
    except (OSError, ValueError):
        return None


def _build_where(category: str, keyword: str):
    """根据分类与关键词拼出 WHERE 子句，并返回配套参数。

    这里拼接的只有固定的 SQL 片段，用户输入一律放进 params，
    由 sqlite3 负责转义，从根本上避免 SQL 注入。
    """
    clauses = []
    params = []

    if category:
        clauses.append("category = ?")
        params.append(category)

    keyword = (keyword or "").strip().lower()
    if keyword:
        # instr(字符串, 关键词) 返回首次出现的位置，找不到返回 0；
        # 它把 % 和 _ 当普通字符，正好符合“搜索字符原样匹配”的要求。
        # lower() 让英文大小写不敏感；中文不受影响。
        clauses.append(
            "(instr(lower(COALESCE(name, '')), ?) > 0"
            " OR instr(lower(COALESCE(region, '')), ?) > 0"
            " OR instr(lower(COALESCE(description, '')), ?) > 0)"
        )
        params.extend([keyword, keyword, keyword])

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


_PENDING = re.compile(
    r"待(?:进一步)?核实|尚未获得官方确认|还未确认|尚无可靠|待验证|未经证实|未得到证实|尚待查证|无法证实|尚未查证|暂未核实|未有定论|未能核实|未核实|尚未(?:获得|得到)?(?:官方)?确认|未经(?:官方)?(?:核实|确认)|"
    r"有待(?:进一步)?考证|待考证|尚无定论|未获官方确认|待确认|待核查|无法核实|未被证实|尚待考证"
)


def public_text(value):
    """Only expose complete statements before an editorial uncertainty note."""
    if not isinstance(value, str):
        return value
    match = _PENDING.search(value)
    if not match:
        return value
    prefix = value[:match.start()]
    end = max(prefix.rfind(mark) for mark in "。！？\n")
    return prefix[:end + 1].strip()


def _list_item(row) -> dict:
    """把查询结果转成列表项：没有封面时 image_url 保持 None（与 JSON 版本一致）。"""
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "level": row["level"],
        "region": row["region"],
        "description": public_text(row["description"]),
        "image_url": _cover_url(row["id"], row["cover_path"]),
    }


def list_heritage(category: str = "", q: str = "", page: int = 1,
                  page_size: int = 10, db_path=None) -> dict:
    """分页查询非遗列表，返回结构与 JSON 版本完全相同。

    参数：
        category：分类名，空字符串表示不筛选；
        q       ：搜索关键词，覆盖名称 / 地区 / 简介；
        page    ：页码，从 1 开始；
        page_size：每页条数（由接口层限制在 1~100）；
        db_path ：数据库路径，默认 config.DB_PATH；测试时传临时库。
    """
    page = max(1, int(page))
    page_size = max(1, int(page_size))

    where, params = _build_where(category, q)
    offset = (page - 1) * page_size

    with database.get_connection(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM heritage" + where, params
        ).fetchone()[0]

        if offset > SQLITE_MAX_INTEGER:
            # 页码极大时偏移量会超出 SQLite 能接受的 64 位整数范围，
            # 直接绑定会抛 OverflowError。此时的语义与 JSON 版本一致：
            # 超出结果范围 → 返回空列表，但 total 仍是真实总数。
            rows = []
        else:
            list_columns = (
                "id, name, category, level, region, description, " + _cover_column(conn))
            rows = conn.execute(
                "SELECT " + list_columns + " FROM heritage" + where
                + " ORDER BY id ASC LIMIT ? OFFSET ?",
                params + [page_size, offset],
            ).fetchall()

        # 分类顺序 = 每个分类里最小 id 的顺序，等价于 JSON 的“首次出现顺序”
        category_rows = conn.execute(
            "SELECT category FROM heritage GROUP BY category ORDER BY MIN(id) ASC"
        ).fetchall()

    return {
        "items": [_list_item(row) for row in rows],
        "total": total,
        "categories": [row["category"] for row in category_rows],
        "page": page,
        "page_size": page_size,
    }


def get_heritage(item_id: int, db_path=None) -> Optional[dict]:
    """按 id 查询详情；不存在时返回 None（由接口层转成 404）。

    超出 SQLite 可绑定整数范围的 id 一定不存在：
    直接返回 None，避免把 OverflowError 变成 500，
    与 JSON 版本“找不到就是 404”的行为保持一致。
    """
    item_id = int(item_id)
    if item_id < 0 or item_id > SQLITE_MAX_INTEGER:
        return None

    with database.get_connection(db_path) as conn:
        detail_columns = ", ".join(DETAIL_FIELDS) + ", " + _cover_column(conn)
        row = conn.execute(
            "SELECT " + detail_columns + " FROM heritage WHERE id = ?",
            (int(item_id),),
        ).fetchone()

    if row is None:
        return None

    # 说明：id 9~13 在 JSON 里没有 history/craft_process/pattern/color 这几个键，
    # 而数据库里是 NULL。这里统一返回为 None，保证字段集合稳定，
    # 前端用 if (item[key]) 判断即可，不会显示“null”。绝不编造内容。
    detail = {key: public_text(row[key]) for key in DETAIL_FIELDS}
    image_url = _cover_url(row["id"], row["cover_path"])
    if image_url:
        detail["image_url"] = image_url
    return detail


def get_public_cover_image(item_id: int, db_path=None) -> Optional[dict]:
    """公开受控图片读取：每次请求都重新校验授权、文件记录与真实路径。

    任何条件不满足（项目不存在、未设置封面、授权撤销、来源不属于本项目、
    路径非法、文件不存在）都返回 None，由接口统一转成 404，不泄露原因。
    """
    item_id = int(item_id)
    if item_id <= 0 or item_id > SQLITE_MAX_INTEGER:
        return None
    with database.get_connection(db_path) as conn:
        if not _has_v14_cover_tables(conn):
            return None
        row = conn.execute(
            "SELECT f.path AS path, f.mime_type AS mime_type "
            "FROM heritage h "
            "JOIN file_record f ON f.id = h.cover_file_id "
            "JOIN heritage_image_license l ON l.heritage_id = h.id AND l.file_id = f.id "
            "JOIN heritage_source_record s ON s.id = l.source_record_id "
            "WHERE h.id = ? "
            "  AND l.license_status = 'authorized' "
            "  AND s.heritage_id = h.id "
            "  AND TRIM(COALESCE(l.license_name, '')) <> '' "
            "  AND TRIM(COALESCE(l.evidence_note, '')) <> '' "
            "  AND f.mime_type IN (?, ?, ?, ?)",
            (item_id,) + ALLOWED_COVER_MIMES,
        ).fetchone()
    if row is None:
        return None
    target = resolve_heritage_image_path(row["path"])
    if target is None:
        return None
    return {"path": target, "mime_type": row["mime_type"]}
