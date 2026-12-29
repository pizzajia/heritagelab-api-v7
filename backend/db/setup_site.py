"""首次安装 / 启动时的数据初始化、只读检查与就绪判定（S11.1 / S11.2）。

解决的问题：
- 全新数据库环境下，非遗图录可以读 data/heritage_data.json 显示 13 项，
  但 AI 问答、AI 图片创作读取的是 SQLite 的 heritage 表；
  如果安装时没有把已审核资料导入数据库，AI 功能就会检索不到/提示项目不存在。

本模块做三件事（全部在单个临时/正式数据库上安全执行）：
1. 建表建索引（复用 init_db，CREATE ... IF NOT EXISTS）；
2. 补入缺失的已审核非遗资料（复用 seed_heritage.ensure_heritage_ready：
   只插入缺失 id，不覆盖已有记录、不删除库中独有记录、冲突时明确报错）；
3. 只读检查（--check-only）与 /api/ready 就绪判定。

命令行用法（项目根目录）：
    .\\.venv\\Scripts\\python.exe -m backend.db.setup_site
    .\\.venv\\Scripts\\python.exe -m backend.db.setup_site --db data\\app.db
    .\\.venv\\Scripts\\python.exe -m backend.db.setup_site --check-only

退出码：0 初始化且检查通过；1 失败/未通过（附带明确中文原因）。
"""
import argparse
import sqlite3
from pathlib import Path

from backend import config
from backend.db import database, seed_heritage, upload_schema
from backend.db.init_db import init_db

# 必须存在的表（原有 9 张业务表 + S12.1 新增的 upload_record）
EXPECTED_TABLES = (
    "user", "user_session", "file_record", "heritage", "chat_session",
    "chat_message", "generated_image", "artwork", "ai_usage_log",
    "upload_record",
)
# 基础表（S12 之前就存在的 9 张）
LEGACY_TABLES = EXPECTED_TABLES[:-1]


class SiteDataError(Exception):
    """数据初始化或完整性检查失败（带中文原因）。"""


def check_heritage_integrity(db_path=None, json_path=None):
    """只读检查：表是否齐全、heritage 是否与 JSON 记录一一对应。

    绝不创建文件、绝不写入数据库；任何一步失败都会记录具体状态，
    未实际完成的检查用 *_checked=False 表示（不会伪装成“正常”）。
    """
    path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    resolved_json = Path(json_path) if json_path is not None else Path(seed_heritage.DEFAULT_JSON_PATH)
    report = {
        "db_path": str(path),
        "json_path": str(resolved_json),
        "ok": False,
        "json_checked": False,
        "json_ok": False,
        "json_error": "",
        "json_total": 0,
        "db_checked": False,
        "db_exists": Path(path).exists(),
        "db_error": "",
        "tables_checked": False,
        "missing_tables": [],
        "upload_schema_checked": False,
        "upload_schema_ready": False,
        "upload_schema_status": "",
        "upload_schema_issues": [],
        "heritage_checked": False,
        "db_total": 0,
        "diff_checked": False,
        "missing_ids": [],
        "extra_ids": [],
        "name_conflicts": [],
        "content_diffs": 0,
        "warnings": [],
    }

    # 1) 资料源 JSON 校验
    try:
        validation = seed_heritage.load_heritage_json(json_path)
        report["json_checked"] = True
        report["json_total"] = len(validation.items)
        report["warnings"] = list(validation.warnings or [])
        if validation.errors:
            first = validation.errors[0].get("message") if validation.errors else ""
            report["json_error"] = "%d 项校验错误（例如：%s）" % (
                len(validation.errors), first or "未知错误")
        else:
            report["json_ok"] = True
    except Exception as exc:
        report["json_checked"] = True
        report["json_ok"] = False
        report["json_error"] = "资料源读取失败（%s）" % type(exc).__name__

    # 2) 数据库与表结构（只读）
    if report["db_exists"]:
        try:
            with database.get_connection(path) as conn:
                rows = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                tables = {row["name"] for row in rows}
                report["missing_tables"] = [
                    name for name in EXPECTED_TABLES if name not in tables]
                report["tables_checked"] = True
                # S12.1.1/S12.1.2：不仅检查表名，还检查字段/主键/唯一/外键/索引是否完整；
                # 即使缺少 upload_record 表，也会检查必要索引名称是否被其它表占用
                schema_info = upload_schema.inspect_connection(conn)
                report["upload_schema_checked"] = True
                report["upload_schema_ready"] = bool(schema_info["ready"])
                report["upload_schema_status"] = schema_info["status"]
                report["upload_schema_issues"] = list(schema_info["issues"])
        except sqlite3.Error as exc:
            report["db_error"] = "数据库读取失败（%s）" % type(exc).__name__
        except Exception as exc:
            report["db_error"] = "数据库读取失败（%s）" % type(exc).__name__
    else:
        report["missing_tables"] = list(EXPECTED_TABLES)

    # 3) 读取 heritage 记录（只要表存在就读，即使 JSON 损坏也便于诊断）
    if report["tables_checked"] and "heritage" in (
            set(EXPECTED_TABLES) - set(report["missing_tables"])):  # heritage 在基础表内
        try:
            db_rows, _db_exists, table_exists = seed_heritage.read_db_snapshot(path)
            if table_exists:
                report["heritage_checked"] = True
                report["db_rows"] = db_rows
                report["db_total"] = len(db_rows)
        except sqlite3.Error as exc:
            report["db_error"] = "数据库读取失败（%s）" % type(exc).__name__
        except Exception as exc:
            report["db_error"] = "数据库读取失败（%s）" % type(exc).__name__

    report["db_checked"] = bool(
        report["tables_checked"] and report["heritage_checked"] and not report["db_error"])

    # 4) 数据库与 JSON 比对（两边都实际读取成功才进行）
    if report["json_ok"] and report["heritage_checked"] and not report["db_error"]:
        db_rows = report.pop("db_rows", None) or {}
        try:
            diff = seed_heritage.analyze_diff(
                seed_heritage.load_heritage_json(json_path).items, db_rows)
            report["missing_ids"] = [row["id"] for row in diff["to_insert"]]
            report["extra_ids"] = [row["id"] for row in diff["db_only"]]
            report["name_conflicts"] = diff["name_conflicts"]
            report["content_diffs"] = len(diff["content_diffs"])
            report["diff_checked"] = True
        except Exception as exc:
            report["db_error"] = "数据比对失败（%s）" % type(exc).__name__
    else:
        report.pop("db_rows", None)

    report.pop("db_rows", None)
    report["ok"] = bool(
        report["json_checked"] and report["json_ok"]
        and report["db_checked"] and report["diff_checked"]
        and not report["missing_tables"]
        and report.get("upload_schema_ready")
        and not report["missing_ids"]
        and not report["name_conflicts"]
    )
    return report


def evaluate_readiness(db_path=None, json_path=None):
    """供 /api/ready 使用的数据就绪判定（只返回安全摘要，不含路径/表名/异常细节）。

    状态：
    - ready       ：数据完整且与资料源一致；
    - degraded    ：已有可用非遗资料，但存在同步差异/JSON 不可用，需要管理员处理；
    - unavailable ：没有可用非遗资料（空库初始化失败、JSON 缺失且空库、数据库读取异常）。
    """
    try:
        report = check_heritage_integrity(db_path, json_path)
    except Exception:
        return {
            "ready": False, "status": "unavailable",
            "heritage_count": 0, "reason": "database_error",
            "message": "非遗资料暂不可用，请稍后重试或联系管理员。",
        }

    count = int(report.get("db_total") or 0)
    if report.get("db_error"):
        return {
            "ready": False, "status": "unavailable", "heritage_count": 0,
            "reason": "database_error",
            "message": "非遗资料暂不可用，请稍后重试或联系管理员。",
        }

    if count == 0:
        if not report.get("json_ok"):
            reason = "json_unavailable"
        else:
            reason = "empty_heritage"
        return {
            "ready": False, "status": "unavailable", "heritage_count": 0,
            "reason": reason,
            "message": "非遗资料尚未就绪，请稍后重试或联系管理员。",
        }

    # 有资料即视为“可用”，但不一致时明确标记 degraded（不是正常）
    if not report.get("ok") or not report.get("json_ok"):
        if report.get("json_ok") and (report.get("missing_tables")
                                      or not report.get("upload_schema_ready")):
            # 非遗资料正常，但缺少 S12.1 新增表或 upload_record 结构不完整：
            # 统一提示需要升级数据库结构；对外只返回安全摘要，不暴露表名/字段/异常。
            return {
                "ready": True, "status": "degraded", "heritage_count": count,
                "reason": "schema_outdated",
                "message": "非遗资料可用，但数据库结构需要升级后才能使用图片上传。",
            }
        reason = "sync_conflict" if report.get("json_ok") else "json_unavailable"
        return {
            "ready": True, "status": "degraded", "heritage_count": count,
            "reason": reason,
            "message": "非遗资料可用，但存在需要管理员处理的同步差异。",
        }
    if report.get("content_diffs") or report.get("extra_ids"):
        return {
            "ready": True, "status": "degraded", "heritage_count": count,
            "reason": "sync_difference",
            "message": "非遗资料可用，但数据库与资料源存在差异，请管理员核对。",
        }
    return {
        "ready": True, "status": "ready", "heritage_count": count,
        "reason": None, "message": "非遗资料已就绪。",
    }


def setup_site_data(db_path=None, json_path=None, backups_dir=None):
    """建表 + 补入缺失非遗资料 + 完整性检查；返回 (导入结果, 检查报告)。"""
    path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    init_db(path)
    seeded = seed_heritage.ensure_heritage_ready(path, json_path, backups_dir=backups_dir)
    report = check_heritage_integrity(path, json_path)
    if not report["ok"]:
        reasons = []
        if not report["json_ok"]:
            reasons.append("资料源校验失败：%s" % (report["json_error"] or "未知原因"))
        if report["db_error"]:
            reasons.append(report["db_error"])
        if report["missing_tables"]:
            reasons.append("缺少数据表 %s" % "、".join(report["missing_tables"]))
        if (report.get("upload_schema_checked") and not report.get("upload_schema_ready")
                and not report.get("missing_tables")):
            reasons.append("upload_record 结构未通过：%s" % "；".join(
                report.get("upload_schema_issues") or ["结构不完整"]))
        if report["missing_ids"]:
            reasons.append("缺失非遗 id %s" % report["missing_ids"])
        if report["name_conflicts"]:
            reasons.append("名称冲突 %s" % report["name_conflicts"])
        raise SiteDataError("数据完整性检查未通过：" + "；".join(reasons or ["未知原因"]))
    return seeded, report


def _conflict_lines(report):
    lines = []
    for row in report.get("name_conflicts") or []:
        lines.append("    - id=%s：数据库「%s」 ↔ 资料源「%s」" % (
            row.get("id"), row.get("db_name") or row.get("name") or "",
            row.get("json_name") or row.get("source_name") or ""))
    return lines


def _check_detail_lines(report):
    """只读检查报告的明细（未检查项明确写“未检查”，不显示为正常）。"""
    lines = []
    # 资料源
    if not report.get("json_checked"):
        lines.append("资料源校验：未检查")
    elif report.get("json_ok"):
        lines.append("资料源校验：通过（%d 条）" % report.get("json_total", 0))
    else:
        lines.append("资料源校验：失败 —— %s" % (report.get("json_error") or "未知原因"))

    # 数据库
    if not report.get("db_exists"):
        lines.append("数据库文件：不存在")
    elif report.get("db_error"):
        lines.append("数据库读取：失败 —— %s" % report["db_error"])
    else:
        lines.append("数据库读取：成功")

    if not report.get("tables_checked"):
        lines.append("数据表检查：未检查（%s）" % ("数据库读取失败" if report.get("db_error")
                                              else "数据库文件不存在"))
    elif report.get("missing_tables"):
        lines.append("数据表检查：缺少 %s" % "、".join(report["missing_tables"]))
        if "upload_record" in report["missing_tables"]:
            lines.append("  （缺少 upload_record 表示尚未执行 S12.1 数据库迁移，图片上传暂不可用）")
    elif not report.get("upload_schema_ready"):
        lines.append("数据表检查：%d 张表存在，但 upload_record 结构未通过" % len(EXPECTED_TABLES))
    else:
        lines.append("数据表检查：%d 张齐全" % len(EXPECTED_TABLES))

    if report.get("tables_checked") and "upload_record" not in report.get("missing_tables", []):
        if report.get("upload_schema_ready"):
            lines.append("upload_record 结构检查：通过")
        else:
            status_label = upload_schema.STATUS_LABELS.get(
                report.get("upload_schema_status"), report.get("upload_schema_status") or "未知")
            lines.append("upload_record 结构检查：未通过（%s）" % status_label)
            for issue in (report.get("upload_schema_issues") or [])[:8]:
                lines.append("  - %s" % issue)

    if report.get("heritage_checked"):
        lines.append("非遗记录：数据库 %d 条 / JSON %d 条" % (
            report.get("db_total", 0), report.get("json_total", 0)))
    else:
        reason = ("数据库读取失败" if report.get("db_error")
                  else ("数据库文件不存在" if not report.get("db_exists")
                        else "heritage 表不存在"))
        lines.append("非遗记录：未检查（%s）/ JSON %d 条" % (reason, report.get("json_total", 0)))

    if report.get("diff_checked"):
        lines.append("缺失 id：%s" % (report.get("missing_ids") or "无"))
        lines.append("库中独有（保留）：%s" % (report.get("extra_ids") or "无"))
        conflicts = report.get("name_conflicts") or []
        lines.append("名称冲突：%d 条" % len(conflicts))
        lines.extend(_conflict_lines(report))
        lines.append("内容差异（保留库中原值）：%d 条" % report.get("content_diffs", 0))
    else:
        reason = "资料源校验未通过" if not report.get("json_ok") else "数据库未完成读取"
        lines.append("缺失 id：未检查（%s）" % reason)
        lines.append("库中独有（保留）：未检查（%s）" % reason)
        lines.append("名称冲突：未检查（%s）" % reason)
        lines.append("内容差异（保留库中原值）：未检查（%s）" % reason)

    lines.append("资料提示：%d 条（待核实等内容不会被自动改写）" % len(report.get("warnings") or []))
    return lines


def format_report(seeded, report):
    """初始化/补缺模式的报告文本。"""
    action_text = {
        "unchanged": "无需新增（数据库已有全部已审核非遗资料）",
        "imported": "空库首次导入",
        "appended": "补齐缺失记录",
    }.get(seeded["action"], seeded["action"])
    lines = [
        "=" * 52,
        "AI非遗文化创作工坊 · 数据初始化与完整性检查",
        "=" * 52,
        "数据库：%s" % report["db_path"],
        "资料源：%s" % report["json_path"],
        "初始化结果：%s，本次新增 %d 条" % (action_text, seeded["inserted"]),
        "写入前备份：%s" % (seeded.get("backup_path") or "无（本次未改动数据库）"),
        "完整性检查：%s" % ("通过" if report["ok"] else "未通过"),
    ]
    lines.extend("  " + item for item in _check_detail_lines(report))
    return "\n".join(lines)


def format_check_report(report):
    """--check-only 只读检查的独立报告文本（不显示“初始化结果/无需新增”）。"""
    lines = [
        "=" * 52,
        "AI非遗文化创作工坊 · 数据只读检查（--check-only）",
        "=" * 52,
        "数据库：%s" % report["db_path"],
        "资料源：%s" % report["json_path"],
        "检查模式：只读检查（未建表、未导入、未生成备份、未写入数据库）",
        "检查结果：%s" % ("通过" if report["ok"] else "未通过"),
    ]
    lines.extend("  " + item for item in _check_detail_lines(report))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="首次安装数据初始化与完整性检查（只补缺失，不覆盖已有数据）",
        allow_abbrev=False,
    )
    parser.add_argument("--db", dest="db_path", default=None, help="指定数据库路径")
    parser.add_argument("--json", dest="json_path", default=None, help="指定 JSON 资料源路径")
    parser.add_argument("--check-only", action="store_true", help="只做完整性检查，不写入")
    args = parser.parse_args(argv)

    try:
        if args.check_only:
            report = check_heritage_integrity(args.db_path, args.json_path)
            print(format_check_report(report))
            return 0 if report["ok"] else 1
        seeded, report = setup_site_data(args.db_path, args.json_path)
        print(format_report(seeded, report))
        return 0
    except (seed_heritage.HeritageSeedError, SiteDataError) as exc:
        print("初始化失败：%s" % exc)
        return 1
    except Exception as exc:
        print("初始化执行失败：%s" % exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
