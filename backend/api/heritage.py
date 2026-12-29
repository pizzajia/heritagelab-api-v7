"""公开非遗图录。

数据源（S8.2）由 config.HERITAGE_DATA_SOURCE 控制：
- 默认 json  ：读取 data/heritage_data.json，行为与切换前完全一致；
- 取值 sqlite：改查 SQLite 的 heritage 表（backend/services/heritage_service.py）。
来源由部署配置选择，精选项目顺序与列表分页相互独立。
"""
import json

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse

from backend import config
from backend.db import heritage_schema
from backend.services import heritage_service
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/heritage", tags=["非遗展示"])

# 首页 8 个精选项目：只在这里维护展示顺序与展示简称。
# 顺序与展示名属于"版式配置"，文化数据（名称、地区、简介）仍从数据库/JSON 读取。
# note 为已核实的级别与年份说明，避免前端硬编码年份。
FEATURED_ITEMS = (
    {"id": 4, "display_name": "剪纸", "glyph": "剪", "accent": "#b03a2e", "note": "国家级 2006 / 人类非遗 2009"},
    {"id": 2, "display_name": "苏绣", "glyph": "绣", "accent": "#3c6e8f", "note": "国家级 2006"},
    {"id": 9, "display_name": "青花瓷", "glyph": "瓷", "accent": "#2f5d8a", "note": "省级 2008"},
    {"id": 10, "display_name": "皮影戏", "glyph": "影", "accent": "#8a5a2b", "note": "国家级 2006"},
    # S8.4 修复：榫卯是木结构营造中的连接方法，展签不将实例所在地拼成独立名录信息。
    {"id": 11, "display_name": "榫卯", "glyph": "卯", "accent": "#6b5340",
     "display_region": "传统木作", "note": "木结构营造技艺"},
    {"id": 12, "display_name": "竹编", "glyph": "竹", "accent": "#4f7a4a", "note": "国家级 2008"},
    {"id": 13, "display_name": "木版年画", "glyph": "画", "accent": "#9c4a2f", "note": "国家级 2006"},
    {"id": 3, "display_name": "昆曲", "glyph": "曲", "accent": "#6a5a86", "note": "2001 公布 / 2008 人类非遗"},
)


def read_catalog():
    path = config.BASE_DIR / "data" / "heritage_data.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))["items"]


def use_sqlite():
    """当前是否使用 SQLite 数据源。"""
    return config.HERITAGE_DATA_SOURCE == "sqlite"


def _catalog_items():
    """按当前数据源取回全部项目的列表字段（精选接口一次取完，避免多次请求）。"""
    if use_sqlite():
        return heritage_service.list_heritage(page=1, page_size=100)["items"]
    fields = ("id", "name", "category", "level", "region", "description", "image_url")
    return [{key: row.get(key) for key in fields} for row in read_catalog()]


@router.get("/featured")
def featured_heritage():
    """首页精选项目：固定 8 条、固定顺序，一次性返回。

    与列表接口的区别：不受 page_size 默认 10 条的影响，也不参与分页；
    找不到的项目直接跳过（绝不返回虚构项目）。
    """
    by_id = {item["id"]: item for item in _catalog_items()}
    items = []
    for order, conf in enumerate(FEATURED_ITEMS, start=1):
        row = by_id.get(conf["id"])
        if row is None:
            continue
        items.append({
            "order": order,
            "id": row["id"],
            "display_name": conf["display_name"],
            "display_region": conf.get("display_region"),
            "glyph": conf["glyph"],
            "accent": conf["accent"],
            "note": conf["note"],
            "name": row.get("name"),
            "category": row.get("category"),
            "level": row.get("level"),
            "region": row.get("region"),
            "description": row.get("description"),
            "image_url": row.get("image_url"),
        })
    return ok({"items": items, "total": len(items)})


@router.get("")
def list_heritage(category: str = Query("", max_length=heritage_schema.CATEGORY_MAX_LENGTH),
                  q: str = Query("", max_length=80),
                  page: int = Query(1, ge=1),
                  page_size: int = Query(10, ge=1, le=100)):
    if use_sqlite():
        return ok(heritage_service.list_heritage(
            category=category, q=q, page=page, page_size=page_size))

    items = read_catalog()
    categories = list(dict.fromkeys(row["category"] for row in items))
    keyword = q.strip().casefold()
    matches = [
        row for row in items
        if (not category or row["category"] == category)
        and any(keyword in (row.get(key) or "").casefold()
                for key in ("name", "region", "description"))
    ]
    start = (page - 1) * page_size
    fields = ("id", "name", "category", "level", "region", "description", "image_url")
    return {"code": 0, "message": "success", "data": {
        "items": [{key: row.get(key) for key in fields}
                  for row in matches[start:start + page_size]],
        "total": len(matches), "categories": categories,
        "page": page, "page_size": page_size,
    }}


@router.get("/{id}/image")
def heritage_image(id: int):
    """公开受控读取非遗封面：每次请求重新校验授权；撤销后旧地址立即 404。"""
    info = heritage_service.get_public_cover_image(id)
    if info is None:
        return fail(40401, message="非遗图片不存在")
    headers = {
        "Cache-Control": "no-store, max-age=0",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
    }
    return FileResponse(str(info["path"]), media_type=info["mime_type"], headers=headers)


@router.get("/{id}")
def heritage_detail(id: int):
    if use_sqlite():
        item = heritage_service.get_heritage(id)
        if item is not None:
            return ok(item)
        return JSONResponse(status_code=404, content={
            "code": 404, "message": "未找到该非遗项目", "data": None,
        })

    for item in read_catalog():
        if item["id"] == id:
            return {"code": 0, "message": "success", "data": item}
    return JSONResponse(status_code=404, content={
        "code": 404, "message": "未找到该非遗项目", "data": None,
    })
