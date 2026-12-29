"""S12.5 v14 数据库迁移工具：v13 → v14（非遗资料来源/图片授权/两轮审核表）。

本节点默认只允许在独立临时数据库副本上执行迁移与回滚：
- --status 只读检查（可省略 --db，默认只读 data/app.db）；
- --apply / --rollback 必须显式 --db；目标若是正式数据库 data/app.db
  （含相对路径、大小写、硬链接/符号链接别名），默认拒绝，必须额外提供
  --confirm-formal-db <当前正式库文件 SHA256> 才允许继续（仍需先获得正式执行授权）；
- 迁移前创建并校验专属备份；迁移/回滚在单个 BEGIN IMMEDIATE 事务内完成，
  提交前校验结构、版本、旧业务数据哈希、外键与完整性，失败整体回滚；
- v14 只允许从严格 v13 升级，v12 直接升级会被拒绝；
- 回滚仅在 v14 三张新表全部为空、无依赖对象时允许，有任何来源/授权/审核记录即拒绝。

命令行（项目根目录；临时副本示例，正式执行需先取得授权并核对当前 SHA256）：
    .\\.venv\\Scripts\\python.exe -B -m backend.db.migrate_v14 --db <副本.db> --status
    .\\.venv\\Scripts\\python.exe -B -m backend.db.migrate_v14 --db <副本.db> --apply
    .\\.venv\\Scripts\\python.exe -B -m backend.db.migrate_v14 --db <副本.db> --rollback
    .\\.venv\\Scripts\\python.exe -B -m backend.db.migrate_v14 --db data\\app.db --apply --confirm-formal-db <SHA256>
"""
import argparse
import hashlib
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from backend import config
from backend.db import database, heritage_schema, migrate_v13
from backend.utils import time_utils

VERSION = heritage_schema.V14_VERSION
NAME = heritage_schema.V14_NAME
TABLES = heritage_schema.V14_TABLES
INDEX_NAMES = tuple(heritage_schema.EXPECTED_V14_INDEXES.keys())
CREATE_VERSION_TABLE_SQL = (
    "CREATE TABLE schema_migration ("
    "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
)
INSERT_VERSION_SQL = (
    "INSERT INTO schema_migration (version, name, applied_at) VALUES (?, ?, ?)"
)
BACKUP_PREFIXES = {
    "pre_migration": "app_v14_pre_",
    "pre_rollback": "app_v14_pre_rollback_",
}


class MigrationError(Exception):
    """v14 迁移/回滚无法安全执行（状态不允许、备份失败、校验失败等）。"""


def _resolve(db_path):
    return Path(db_path) if db_path is not None else Path(config.DB_PATH)


def _ensure_file(path):
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise MigrationError("数据库文件不存在：%s" % path)
    if not resolved.is_file():
        raise MigrationError("数据库路径不是有效文件：%s" % path)
    return resolved


def _same_path(first, second):
    try:
        return os.path.normcase(str(Path(first).resolve())) == \
            os.path.normcase(str(Path(second).resolve()))
    except OSError:
        return False


def _require_write_target(db_path, confirm_formal_db=None):
    """写操作必须显式指定数据库路径；正式目标默认拒绝，需当前 SHA256 显式确认。"""
    if db_path is None or not str(db_path).strip():
        raise MigrationError(
            "写操作必须显式指定数据库路径（--db）；未指定时拒绝执行，"
            "不创建备份、不打开写连接、不执行 DDL")
    path = _ensure_file(Path(db_path))
    # 复用 v13 的正式库身份识别（含别名/硬链接/符号链接）与当前 SHA256 确认
    try:
        migrate_v13._check_formal_write_confirmation(path, confirm_formal_db)
    except migrate_v13.MigrationError as exc:
        raise MigrationError(str(exc))
    return path


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cleanup_failed_backup(target):
    if target is None:
        return
    try:
        target.unlink()
    except OSError:
        pass


def _validate_backup_database(dst, source_state, source_snapshot, kind, heritage_digest):
    """校验备份数据库的完整性、结构、数据哈希与记录数量。"""
    check = dst.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        raise MigrationError("备份校验失败：完整性检查未通过")
    if dst.execute("PRAGMA foreign_key_check").fetchall():
        raise MigrationError("备份校验失败：外键检查未通过")
    backup_state = heritage_schema.inspect_connection(dst)
    if backup_state["status"] != source_state["status"]:
        raise MigrationError("备份校验失败：备份结构状态与源库不一致")
    backup_snapshot = migrate_v13._snapshot_info(dst)
    if backup_snapshot["full_digest"] != source_snapshot["full_digest"]:
        raise MigrationError("备份校验失败：备份与源库结构或数据不一致")
    if backup_snapshot["counts"] != source_snapshot["counts"]:
        raise MigrationError("备份校验失败：备份记录数量与源库不一致")
    if migrate_v13._rows_digest(dst, "heritage") != heritage_digest:
        raise MigrationError("备份校验失败：heritage 数据哈希与源库不一致")
    if kind == "pre_migration":
        if backup_state["status"] != heritage_schema.STATUS_V13_READY:
            raise MigrationError("备份校验失败：v14 迁移备份不是严格 v13 结构")
        if backup_state["v14_tables_present"]:
            raise MigrationError("备份校验失败：v13 迁移备份不应包含 v14 表")
    elif kind == "pre_rollback":
        if backup_state["status"] != heritage_schema.STATUS_V14_READY_RECORDED:
            raise MigrationError("备份校验失败：回滚备份不是合法 ready v14 结构")
        if any(backup_state["v14_row_counts"].get(table, 0) != 0 for table in TABLES):
            raise MigrationError("备份校验失败：回滚前 v14 表应为空")
    return backup_snapshot


def backup_database(db_path=None, backup_dir=None, kind="pre_migration",
                    confirm_formal_db=None):
    """为迁移/回滚创建并校验独立备份；源库只读，绝不覆盖已有文件。"""
    if kind not in BACKUP_PREFIXES:
        raise MigrationError("未知备份类型")
    source_path = _require_write_target(db_path, confirm_formal_db)
    src = migrate_v13._open_readonly(source_path)
    try:
        try:
            src.execute("BEGIN")
        except sqlite3.Error:
            raise MigrationError("无法读取源数据库快照")
        try:
            source_state = heritage_schema.inspect_connection(src)
            if kind == "pre_migration":
                if source_state["status"] != heritage_schema.STATUS_V13_READY:
                    raise MigrationError(
                        "当前状态 %s 不允许创建 v14 迁移备份"
                        % source_state["status"])
            else:
                if source_state["status"] != heritage_schema.STATUS_V14_READY_RECORDED:
                    raise MigrationError(
                        "当前状态 %s 不允许创建 v14 回滚备份"
                        % source_state["status"])
                nonempty = [
                    "%s=%s" % (table, source_state["v14_row_counts"].get(table, 0))
                    for table in TABLES
                    if source_state["v14_row_counts"].get(table, 0) != 0
                ]
                if nonempty:
                    raise MigrationError(
                        "回滚被拒绝：v14 表存在记录（%s）" % "、".join(nonempty))
                dependency_issues = heritage_schema.rollback_dependency_issues(src)
                if dependency_issues:
                    raise MigrationError(
                        "回滚被拒绝：存在依赖或额外对象（%s），未创建备份"
                        % "；".join(dependency_issues[:5]))
            source_snapshot = migrate_v13._snapshot_info(src)
            heritage_digest = migrate_v13._rows_digest(src, "heritage")
        except sqlite3.Error:
            raise MigrationError("无法读取源数据库结构或数据")

        target_dir = (Path(backup_dir) if backup_dir is not None
                      else source_path.parent / "backups")
        try:
            target_dir = target_dir.resolve()
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise MigrationError("无法创建备份目录")
        target = None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for attempt in range(50):
            suffix = "%06d" % (datetime.now().microsecond + attempt)
            candidate = target_dir / (
                "%s%s_%s.db" % (BACKUP_PREFIXES[kind], stamp, suffix))
            if _same_path(candidate, source_path):
                continue
            try:
                with open(candidate, "xb"):
                    pass
                target = candidate
                break
            except FileExistsError:
                continue
            except OSError:
                raise MigrationError("无法创建备份文件（备份目录不可写）")
        if target is None:
            raise MigrationError("无法生成唯一的备份文件名")

        try:
            dst = sqlite3.connect(str(target))
            try:
                migrate_v13._copy_backup(src, dst)
                _validate_backup_database(
                    dst, source_state, source_snapshot, kind, heritage_digest)
            finally:
                dst.close()
        except MigrationError:
            _cleanup_failed_backup(target)
            raise
        except Exception as exc:
            _cleanup_failed_backup(target)
            raise MigrationError("备份失败：%s" % type(exc).__name__)
    finally:
        try:
            src.execute("COMMIT")
        except sqlite3.Error:
            pass
        src.close()
    return {
        "backup_path": str(target),
        "size": target.stat().st_size,
        "sha256": _file_sha256(target),
        "kind": kind,
        "source_status": source_state["status"],
        "snapshot": source_snapshot,
        "heritage_digest": heritage_digest,
    }


def _after_step(step_name):
    """内部步骤后钩子（默认空操作；测试可注入失败以验证事务回滚）。"""
    return None


def _step_create_table(conn, table):
    conn.execute(heritage_schema.TABLE_SQL[table])
    _after_step("create_table:%s" % table)


def _step_create_index(conn, index_name):
    conn.execute(heritage_schema.INDEX_SQL[index_name])
    _after_step("create_index:%s" % index_name)


def _step_create_version_table(conn):
    conn.execute(CREATE_VERSION_TABLE_SQL)
    _after_step("create_version_table")


def _step_insert_version(conn):
    conn.execute(
        INSERT_VERSION_SQL, (VERSION, NAME, time_utils.format_datetime()))
    _after_step("insert_version")


def _step_drop_table(conn, table):
    conn.execute("DROP TABLE %s" % _quote_ident(table))
    _after_step("drop_table:%s" % table)


def _step_delete_version(conn):
    cursor = conn.execute(
        "DELETE FROM schema_migration WHERE version = ? AND name = ?",
        (VERSION, NAME))
    if cursor.rowcount != 1:
        raise MigrationError("回滚失败：version=14 版本记录不是恰好 1 行")
    _after_step("delete_version")


def _expected_versions_after_apply(before_state):
    versions = [row["version"] for row in before_state["version_rows"]]
    return sorted(versions + [VERSION])


def _validate_after_migration(conn, before_state, backup_snapshot, heritage_digest):
    state = heritage_schema.inspect_connection(conn)
    problems = []
    if state["status"] != heritage_schema.STATUS_V14_READY_RECORDED:
        problems.append(
            "迁移后状态应为 v14_ready_recorded，实际为 %s" % state["status"])
    if not state["runtime_ready"]:
        problems.append("迁移后 v14 运行时未就绪")
    if not state["integrity_ok"] or not state["foreign_key_check_ok"]:
        problems.append("迁移后完整性或外键检查未通过")
    expected_versions = _expected_versions_after_apply(before_state)
    actual_versions = [row["version"] for row in state["version_rows"]]
    if actual_versions != expected_versions:
        problems.append(
            "迁移后版本记录应为 %s，实际为 %s"
            % (expected_versions, actual_versions))
    if list(state["v14_tables_present"]) != list(TABLES):
        problems.append("迁移后 v14 三张表未完整存在")
    for table in TABLES:
        count = state["v14_row_counts"].get(table, 0)
        if count != 0:
            problems.append("迁移不应写入记录：%s 有 %s 行" % (table, count))
    if migrate_v13._old_business_digest(conn) != backup_snapshot["old_business_digest"]:
        problems.append("旧业务表既有字段或行数据发生变化")
    if migrate_v13._rows_digest(conn, "heritage") != heritage_digest:
        problems.append("heritage 资料数据发生变化")
    if problems:
        raise MigrationError(
            "迁移事务内提交前校验失败：%s" % "；".join(problems[:6]))


def _validate_rollback_preconditions(state, conn):
    if state["status"] != heritage_schema.STATUS_V14_READY_RECORDED:
        raise MigrationError(
            "回滚被拒绝：当前状态为 %s，仅严格 v14 且含合法 version=14 记录允许回滚"
            % state["status"])
    if not state["runtime_ready"]:
        raise MigrationError("回滚被拒绝：v14 运行时结构未就绪")
    if list(state["v14_tables_present"]) != list(TABLES) or state["v14_tables_missing"]:
        raise MigrationError("回滚被拒绝：v14 三张表不完整")
    nonempty = [
        "%s=%s" % (table, state["v14_row_counts"].get(table, 0))
        for table in TABLES
        if state["v14_row_counts"].get(table, 0) != 0
    ]
    if nonempty:
        raise MigrationError(
            "回滚被拒绝：v14 表存在记录（%s），禁止破坏性回滚" % "、".join(nonempty))
    versions = [row["version"] for row in state["version_rows"]]
    if versions.count(VERSION) != 1:
        raise MigrationError("回滚被拒绝：version=14 版本记录不是恰好 1 行")
    dependency_issues = heritage_schema.rollback_dependency_issues(conn)
    if dependency_issues:
        raise MigrationError(
            "回滚被拒绝：存在依赖或额外对象（%s）"
            % "；".join(dependency_issues[:5]))


def _validate_after_rollback(conn, before_state, backup_snapshot, heritage_digest):
    state = heritage_schema.inspect_connection(conn)
    problems = []
    expected_versions = sorted(
        row["version"] for row in before_state["version_rows"]
        if row["version"] != VERSION)
    actual_versions = [row["version"] for row in state["version_rows"]]
    if actual_versions != expected_versions:
        problems.append(
            "回滚后版本记录应为 %s，实际为 %s"
            % (expected_versions, actual_versions))
    if state["status"] != heritage_schema.STATUS_V13_READY:
        problems.append("回滚后状态应为 v13_ready，实际为 %s" % state["status"])
    if state["v14_tables_present"]:
        problems.append("回滚后不应存在 v14 表")
    if state["index_conflicts"]:
        problems.append("回滚后不应存在 v14 索引名称冲突")
    if not state["integrity_ok"] or not state["foreign_key_check_ok"]:
        problems.append("回滚后完整性或外键检查未通过")
    if migrate_v13._old_business_digest(conn) != backup_snapshot["old_business_digest"]:
        problems.append("回滚后旧业务表数据与回滚前不一致")
    if migrate_v13._rows_digest(conn, "heritage") != heritage_digest:
        problems.append("回滚后 heritage 资料数据与回滚前不一致")
    if problems:
        raise MigrationError(
            "回滚事务内提交前校验失败：%s" % "；".join(problems[:6]))


def status(db_path=None):
    """只读状态检查；不创建/修改数据库。"""
    path = _resolve(db_path)
    info = heritage_schema.inspect_database(path)
    info["db_path"] = str(path)
    return info


def apply(db_path=None, backup_dir=None, confirm_formal_db=None):
    """执行 v13 → v14 迁移；幂等、先备份后单事务、失败整体回滚。"""
    path = _require_write_target(db_path, confirm_formal_db)
    before = heritage_schema.inspect_database(path)
    if before["status"] in heritage_schema.APPLY_NOOP_STATUSES:
        return {
            "already_applied": True,
            "action": "none",
            "status": before["status"],
            "backup_path": None,
            "version_rows_before": before["version_rows"],
            "version_rows_after": before["version_rows"],
            "created_tables": [],
            "created_indexes": [],
        }
    if before["status"] not in heritage_schema.APPLY_V13_READY_STATUSES:
        issues = "；".join((before.get("issues") or [])[:4])
        detail = ("；%s" % issues) if issues else ""
        raise MigrationError(
            "迁移被拒绝：当前状态为 %s（%s）%s；未备份、未修改数据库"
            % (before["status"], before["status_label"], detail))

    backup = backup_database(
        path, backup_dir=backup_dir, kind="pre_migration",
        confirm_formal_db=confirm_formal_db)
    try:
        with database.transaction(path, immediate=True) as conn:
            inside = heritage_schema.inspect_connection(conn)
            if inside["status"] != heritage_schema.STATUS_V13_READY:
                raise MigrationError(
                    "迁移中止：备份后数据库状态发生变化（%s）" % inside["status"])
            current_snapshot = migrate_v13._snapshot_info(conn)
            if current_snapshot["full_digest"] != backup["snapshot"]["full_digest"]:
                raise MigrationError(
                    "迁移中止：备份完成后数据库内容发生变化，备份不能代表当前操作前状态")
            for table in TABLES:
                _step_create_table(conn, table)
            for index_name in INDEX_NAMES:
                _step_create_index(conn, index_name)
            if not inside["version_table"]["exists"]:
                _step_create_version_table(conn)
            _step_insert_version(conn)
            _validate_after_migration(
                conn, inside, backup["snapshot"], backup["heritage_digest"])
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            "迁移失败：事务执行异常（%s），已回滚本次全部改动"
            % type(exc).__name__)

    after = heritage_schema.inspect_database(path)
    if after["status"] != heritage_schema.STATUS_V14_READY_RECORDED:
        raise MigrationError(
            "迁移已提交，但提交后只读复核未通过：期望 v14_ready_recorded，实际 %s"
            % after["status"])
    return {
        "already_applied": False,
        "action": "migrate",
        "status": after["status"],
        "backup_path": backup["backup_path"],
        "backup_sha256": backup["sha256"],
        "version_rows_before": before["version_rows"],
        "version_rows_after": after["version_rows"],
        "created_tables": list(TABLES),
        "created_indexes": list(INDEX_NAMES),
    }


def rollback(db_path=None, backup_dir=None, confirm_formal_db=None):
    """在全部前提满足时回滚 v14 → v13；任何失败整体回滚。"""
    path = _require_write_target(db_path, confirm_formal_db)
    before = heritage_schema.inspect_database(path)
    with database.get_connection(path) as conn:
        _validate_rollback_preconditions(before, conn)
    backup = backup_database(
        path, backup_dir=backup_dir, kind="pre_rollback",
        confirm_formal_db=confirm_formal_db)
    try:
        with database.transaction(path, immediate=True) as conn:
            inside = heritage_schema.inspect_connection(conn)
            _validate_rollback_preconditions(inside, conn)
            current_snapshot = migrate_v13._snapshot_info(conn)
            if current_snapshot["full_digest"] != backup["snapshot"]["full_digest"]:
                raise MigrationError(
                    "回滚中止：备份完成后数据库内容发生变化，备份不能代表当前操作前状态")
            # 先删除引用其他 v14 表的子表，再删除被引用的表，避免外键顺序问题。
            for table in (heritage_schema.LICENSE_TABLE,
                          heritage_schema.REVIEW_TABLE,
                          heritage_schema.SOURCE_TABLE):
                _step_drop_table(conn, table)
            _step_delete_version(conn)
            _validate_after_rollback(
                conn, inside, backup["snapshot"], backup["heritage_digest"])
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            "回滚失败：事务执行异常（%s），已回滚本次全部改动"
            % type(exc).__name__)

    after = heritage_schema.inspect_database(path)
    if after["status"] != heritage_schema.STATUS_V13_READY:
        raise MigrationError(
            "回滚已提交，但提交后只读复核未通过：期望 v13_ready，实际 %s"
            % after["status"])
    return {
        "dropped_tables": list(TABLES),
        "status": after["status"],
        "backup_path": backup["backup_path"],
        "backup_sha256": backup["sha256"],
        "version_rows_before": before["version_rows"],
        "version_rows_after": after["version_rows"],
    }


def format_status(info):
    return heritage_schema.format_status(info)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="S12.5-01 v14 数据库迁移（默认只读；正式库写入默认拒绝，需 SHA256 显式确认）")
    parser.add_argument(
        "--db", default=None,
        help="数据库路径；--status 可省略（只读默认 data/app.db），--apply/--rollback 必须显式指定")
    parser.add_argument("--backup-dir", default=None, help="备份目录，默认数据库同目录下 backups")
    parser.add_argument(
        "--confirm-formal-db", default=None,
        help="正式数据库写入的额外显式确认：当前正式库文件 SHA256")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="查看状态（只读，默认行为）")
    group.add_argument("--apply", action="store_true", help="备份后从 v13 升级到 v14（幂等）")
    group.add_argument("--rollback", action="store_true", help="在全部前提满足时回滚 v14 到 v13")
    args = parser.parse_args(argv)
    try:
        if args.apply:
            result = apply(
                args.db, backup_dir=args.backup_dir,
                confirm_formal_db=args.confirm_formal_db)
            if result["already_applied"]:
                print("已就绪（%s），本次未做任何修改" % result["status"])
            else:
                print("迁移完成：已创建三张 v14 表、%d 个索引与 version=14 版本记录"
                      % len(result["created_indexes"]))
                print("操作前备份：%s" % result["backup_path"])
            return 0
        if args.rollback:
            result = rollback(
                args.db, backup_dir=args.backup_dir,
                confirm_formal_db=args.confirm_formal_db)
            print("回滚完成：已移除三张 v14 表与 version=14 记录，版本记录 %s"
                  % ("、".join(str(r["version"]) for r in result["version_rows_after"])
                     or "空"))
            print("回滚前备份：%s" % result["backup_path"])
            return 0
        print(format_status(status(args.db)))
        return 0
    except MigrationError as exc:
        print(("回滚失败：" if args.rollback else "迁移失败：") + str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
