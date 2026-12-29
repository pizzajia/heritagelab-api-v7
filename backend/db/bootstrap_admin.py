"""S12.4 第四阶段：离线首个管理员初始化工具（仅本地 CLI，不挂载为 HTTP 接口）。

用法（项目根目录）：
    .venv\\Scripts\\python.exe -B -m backend.db.bootstrap_admin [--db 路径]

安全约定：
- 不接受命令行明文密码参数，密码只通过 getpass 交互输入（不回显、输入两次确认）；
- 网站启动时不会自动调用本工具，也不会自动创建管理员或默认密码；
- 只在严格就绪的 v13、v14 或 v15 数据库上创建“首个管理员”；不笼统放行未知未来版本；
  已有任何 role='admin' 账号时拒绝；
- 目标用户名已存在（任何角色）时拒绝，不提升普通用户、不改其密码或资料；
- 创建在单个 BEGIN IMMEDIATE 事务中完成，提交前后都做结构与一致性复核；
- 控制台输出、审计文件均不包含明文密码、哈希、盐或迭代次数；
- 成功/失败追加脱敏离线审计文件：数据库同级的 audit/admin_bootstrap.jsonl
  （默认库 data/app.db 对应 data/audit/admin_bootstrap.jsonl，不挂载为静态资源）。
"""
import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from backend import config
from backend.db import (
    admin_schema, artwork_schema, database, heritage_schema, submission_schema,
)
from backend.services import auth_service
from backend.utils import time_utils, validators
from backend.utils.validators import ValidationError as InputValidationError

AUDIT_DIR_NAME = "audit"
AUDIT_FILE_NAME = "admin_bootstrap.jsonl"


class BootstrapError(Exception):
    """带固定原因码的初始化失败（原因码可写入离线审计，不含敏感信息）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def audit_file_path(db_path: Path) -> Path:
    """审计文件与数据库同级的 audit 目录，避免测试/副本写到正式目录。"""
    return db_path.resolve().parent / AUDIT_DIR_NAME / AUDIT_FILE_NAME


def _append_audit(db_path: Path, record: dict) -> bool:
    """追加一条脱敏 JSONL 审计；写入失败只打印警告，不抛出原始异常。"""
    path = audit_file_path(db_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError:
        print("[警告] 离线审计文件写入失败，请人工记录本次操作结果。")
        return False


def _audit_failed(db_path: Path, reason_code: str) -> None:
    if not db_path.is_file():
        return
    _append_audit(db_path, {
        "action_type": "admin.bootstrap",
        "result": "failed",
        "reason_code": reason_code,
        "created_at": time_utils.format_datetime(),
        "db_file": db_path.name,
        "note": "offline_cli",
    })


def _audit_success(db_path: Path, admin_user_id: int, username: str) -> bool:
    return _append_audit(db_path, {
        "action_type": "admin.bootstrap",
        "result": "success",
        "admin_user_id": admin_user_id,
        "username": username,
        "created_at": time_utils.format_datetime(),
        "db_file": db_path.name,
        "note": "offline_cli",
    })


def _v13_state_ready(info: dict) -> bool:
    """严格 v13 就绪：仅接受 admin_schema 的 ready_recorded/ready_unrecorded。"""
    return bool(
        info.get("runtime_ready")
        and info.get("base_structure") == "v13"
        and info.get("status") in (
            admin_schema.STATUS_READY_RECORDED,
            admin_schema.STATUS_READY_UNRECORDED,
        )
    )


def _v14_state_ready(info: dict) -> bool:
    """严格 v14 就绪：仅接受 heritage_schema 的 v14_ready_recorded/v14_ready_unrecorded。

    未知更高版本会得到 unsupported_future_version，这里不会被放行。
    """
    return bool(
        info.get("runtime_ready")
        and info.get("v13_runtime_ready")
        and info.get("status") in (
            heritage_schema.STATUS_V14_READY_RECORDED,
            heritage_schema.STATUS_V14_READY_UNRECORDED,
        )
    )


def _v15_state_ready(info: dict) -> bool:
    """严格 v15 就绪：仅接受 artwork_schema 的 v15_ready_recorded/unrecorded。"""
    return bool(
        info.get("runtime_ready")
        and info.get("base_v14_ready")
        and info.get("status") in (
            artwork_schema.STATUS_V15_READY_RECORDED,
            artwork_schema.STATUS_V15_READY_UNRECORDED,
        )
    )


def _v16_state_ready(info: dict) -> bool:
    """严格 v16 就绪：仅接受 submission_schema 的 v16_ready_recorded/unrecorded。"""
    return bool(
        info.get("runtime_ready")
        and info.get("base_v15_ready")
        and info.get("status") in (
            submission_schema.STATUS_V16_READY_RECORDED,
            submission_schema.STATUS_V16_READY_UNRECORDED,
        )
    )


def _inspect_ready(db_path: Path) -> dict:
    """只读检查数据库路径、v13/v14/v15/v16 严格结构、完整性与外键。

    先按 v16 严格判定（包含 v15/v14/v13 完整基础结构），再依次判定 v15、v14、v13。
    所有检查都不修改数据库，也不会把未知未来版本当作可用结构。
    """
    v16_info = submission_schema.inspect_database(db_path)
    if not v16_info.get("db_exists"):
        raise BootstrapError("db_not_found", "数据库文件不存在，拒绝初始化。")
    if _v16_state_ready(v16_info):
        version = 16
        tables = set(v16_info.get("tables") or [])
        if "user" not in tables or "user_session" not in tables:
            raise BootstrapError("structure_not_ready", "数据库缺少必要的用户或会话表。")
        if not v16_info.get("integrity_ok"):
            raise BootstrapError("integrity_failed", "数据库完整性检查未通过，已拒绝初始化。")
        if not v16_info.get("foreign_key_check_ok"):
            raise BootstrapError("foreign_key_failed", "数据库外键检查存在异常，已拒绝初始化。")
        v16_info["bootstrap_schema_version"] = version
        return v16_info

    artwork_info = artwork_schema.inspect_database(db_path)
    if not artwork_info.get("db_exists"):
        raise BootstrapError("db_not_found", "数据库文件不存在，拒绝初始化。")
    if _v15_state_ready(artwork_info):
        version = 15
        tables = set(artwork_info.get("tables") or [])
        if "user" not in tables or "user_session" not in tables:
            raise BootstrapError("structure_not_ready", "数据库缺少必要的用户或会话表。")
        if not artwork_info.get("integrity_ok"):
            raise BootstrapError("integrity_failed", "数据库完整性检查未通过，已拒绝初始化。")
        if not artwork_info.get("foreign_key_check_ok"):
            raise BootstrapError("foreign_key_failed", "数据库外键检查存在异常，已拒绝初始化。")
        artwork_info["bootstrap_schema_version"] = version
        return artwork_info

    admin_info = admin_schema.inspect_database(db_path)
    if not admin_info.get("db_exists"):
        raise BootstrapError("db_not_found", "数据库文件不存在，拒绝初始化。")

    if _v13_state_ready(admin_info):
        version = 13
        tables = set(admin_info.get("tables") or [])
        if "user" not in tables or "user_session" not in tables:
            raise BootstrapError("structure_not_ready", "数据库缺少必要的用户或会话表。")
        if not admin_info.get("integrity_ok"):
            raise BootstrapError("integrity_failed", "数据库完整性检查未通过，已拒绝初始化。")
        if not admin_info.get("foreign_key_check_ok"):
            raise BootstrapError("foreign_key_failed", "数据库外键检查存在异常，已拒绝初始化。")
        admin_info["bootstrap_schema_version"] = version
        return admin_info

    heritage_info = heritage_schema.inspect_database(db_path)
    if not heritage_info.get("db_exists"):
        raise BootstrapError("db_not_found", "数据库文件不存在，拒绝初始化。")
    if _v14_state_ready(heritage_info):
        version = 14
        tables = set(heritage_info.get("tables") or [])
        if "user" not in tables or "user_session" not in tables:
            raise BootstrapError("structure_not_ready", "数据库缺少必要的用户或会话表。")
        if not heritage_info.get("integrity_ok"):
            raise BootstrapError("integrity_failed", "数据库完整性检查未通过，已拒绝初始化。")
        if not heritage_info.get("foreign_key_check_ok"):
            raise BootstrapError("foreign_key_failed", "数据库外键检查存在异常，已拒绝初始化。")
        heritage_info["bootstrap_schema_version"] = version
        return heritage_info

    # 错误提示固定且脱敏，不输出 SQL、异常堆栈、账号数据或服务器路径。
    raise BootstrapError(
        "structure_not_ready",
        "数据库尚未完成 v13、v14、v15 或 v16 迁移、结构不完整或存在未知更高版本；"
        "请先按授权流程完成迁移，本工具不会自动迁移。")


def _inspect_connection_ready(conn) -> dict:
    """事务内严格复核 v13/v14/v15/v16 结构，失败时抛出固定脱敏错误。"""
    v16_state = submission_schema.inspect_connection(conn)
    if _v16_state_ready(v16_state):
        v16_state["bootstrap_schema_version"] = 16
        return v16_state

    artwork_state = artwork_schema.inspect_connection(conn)
    if _v15_state_ready(artwork_state):
        artwork_state["bootstrap_schema_version"] = 15
        return artwork_state

    admin_state = admin_schema.inspect_connection(conn)
    if _v13_state_ready(admin_state):
        admin_state["bootstrap_schema_version"] = 13
        return admin_state

    heritage_state = heritage_schema.inspect_connection(conn)
    if _v14_state_ready(heritage_state):
        heritage_state["bootstrap_schema_version"] = 14
        return heritage_state

    raise BootstrapError(
        "structure_not_ready",
        "事务内复核发现数据库结构未就绪（仅支持严格 v13、v14、v15 或 v16），已回滚。")


def _read_password(getpass_fn, prompt: str) -> str:
    value = getpass_fn(prompt)
    if not isinstance(value, str):
        raise BootstrapError("invalid_input", "密码输入无效。")
    return value


def run_bootstrap(db_path=None, input_fn=None, getpass_fn=None,
                  password_hash_fn=auth_service.hash_password) -> int:
    """交互式初始化首个管理员；返回进程退出码（0 成功，非 0 失败）。"""
    # 在调用时解析，方便测试替换 builtins.input / getpass.getpass
    if input_fn is None:
        input_fn = input
    if getpass_fn is None:
        getpass_fn = getpass.getpass
    path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    if not path.exists() or not path.is_file():
        print("初始化失败：数据库文件不存在或不是普通文件。")
        return 1
    resolved = path.resolve()
    try:
        size = resolved.stat().st_size
        digest = admin_schema.file_sha256(resolved)
    except OSError:
        print("初始化失败：无法读取数据库文件信息。")
        return 1

    # 只输出数据库文件名与校验摘要，不在控制台暴露服务器绝对路径。
    print("数据库文件：%s" % resolved.name)
    print("文件大小：%d 字节" % size)
    print("SHA256：%s" % digest)

    try:
        _inspect_ready(resolved)
    except BootstrapError as exc:
        print("初始化失败：" + exc.message)
        _audit_failed(resolved, exc.code)
        return 1

    try:
        username = input_fn("请输入管理员用户名（3-20位英文字母/数字/下划线）：")
        if not isinstance(username, str):
            raise BootstrapError("invalid_input", "用户名输入无效。")
        validators.validate_username(username)
    except BootstrapError as exc:
        print("初始化失败：" + exc.message)
        _audit_failed(resolved, exc.code)
        return 1
    except InputValidationError as exc:
        print("初始化失败：用户名不合法（%s）" % exc)
        _audit_failed(resolved, "invalid_username")
        return 1
    except (EOFError, KeyboardInterrupt):
        print("已取消初始化。")
        _audit_failed(resolved, "cancelled")
        return 1

    try:
        password = _read_password(getpass_fn, "请输入管理员密码（输入不回显）：")
        confirmation = _read_password(getpass_fn, "请再次输入管理员密码：")
        if password != confirmation:
            raise BootstrapError("password_mismatch", "两次输入的密码不一致，已取消。")
        validators.validate_password(password)
        if password == username:
            raise BootstrapError("weak_password", "密码不能与用户名相同，请重新运行并更换密码。")
    except BootstrapError as exc:
        print("初始化失败：" + exc.message)
        _audit_failed(resolved, exc.code)
        return 1
    except InputValidationError as exc:
        print("初始化失败：密码不合法（%s）" % exc)
        _audit_failed(resolved, "invalid_password")
        return 1
    except (EOFError, KeyboardInterrupt):
        print("已取消初始化。")
        _audit_failed(resolved, "cancelled")
        return 1

    try:
        phrase = input_fn("请再次输入用户名以确认创建管理员：")
        if phrase != username:
            raise BootstrapError("confirmation_mismatch", "确认用户名不一致，已取消初始化。")
    except BootstrapError as exc:
        print("初始化失败：" + exc.message)
        _audit_failed(resolved, exc.code)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("已取消初始化。")
        _audit_failed(resolved, "cancelled")
        return 1

    # PBKDF2 在事务外计算，避免长时间占用写锁
    try:
        record = password_hash_fn(password)
    except Exception:
        print("初始化失败：密码哈希计算失败。")
        _audit_failed(resolved, "hash_failed")
        return 1
    finally:
        password = None
        confirmation = None

    admin_id = None
    try:
        with database.transaction(resolved, immediate=True) as conn:
            # 事务内重新检查结构，防止检查后被替换/降级
            state = _inspect_connection_ready(conn)
            if not state.get("runtime_ready"):
                raise BootstrapError("structure_not_ready", "事务内复核发现数据库结构未就绪，已回滚。")
            admin_count = conn.execute(
                'SELECT COUNT(*) AS c FROM "user" WHERE role = ?', ("admin",)).fetchone()["c"]
            if admin_count >= 1:
                raise BootstrapError(
                    "admin_exists",
                    "已存在管理员账号，本工具只用于初始化首个管理员；如需恢复请使用经授权的离线恢复流程。")
            existing = conn.execute(
                'SELECT id FROM "user" WHERE username = ?', (username,)).fetchone()
            if existing is not None:
                raise BootstrapError(
                    "username_conflict",
                    "该用户名已存在（可能是普通用户）；本工具不会自动提升已有用户，请更换用户名。")

            created_at = time_utils.format_datetime()
            cursor = conn.execute(
                'INSERT INTO "user" (username, password_hash, password_salt, '
                "hash_iterations, nickname, status, created_at, role) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (username, record["password_hash"], record["password_salt"],
                 record["hash_iterations"], username, "active", created_at, "admin"))
            admin_id = cursor.lastrowid

            # 提交前复核：新行正确且当前恰好 1 名管理员、外键无异常
            row = conn.execute(
                'SELECT id, username, role, status FROM "user" WHERE id = ?',
                (admin_id,)).fetchone()
            if (row is None or row["username"] != username
                    or row["role"] != "admin" or row["status"] != "active"):
                raise RuntimeError("insert_verify_failed")
            total_admins = conn.execute(
                'SELECT COUNT(*) AS c FROM "user" WHERE role = ?', ("admin",)).fetchone()["c"]
            if total_admins != 1:
                raise RuntimeError("admin_count_verify_failed")
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("foreign_key_verify_failed")
    except BootstrapError as exc:
        print("初始化失败：" + exc.message)
        _audit_failed(resolved, exc.code)
        return 1
    except Exception:
        print("初始化失败：事务执行异常，已整体回滚，未创建任何账号。")
        _audit_failed(resolved, "transaction_failed")
        return 1

    # 提交后只读复核（失败不自动删用户，保留现场并报错）
    try:
        after = _inspect_ready(resolved)
        if not after.get("runtime_ready") or not after.get("bootstrap_schema_version"):
            raise RuntimeError("post_check_failed")
        with database.get_connection(resolved) as conn:
            row = conn.execute(
                'SELECT id, username, role, status FROM "user" WHERE id = ?',
                (admin_id,)).fetchone()
        if (row is None or row["username"] != username
                or row["role"] != "admin" or row["status"] != "active"):
            raise RuntimeError("post_row_check_failed")
    except Exception:
        print("提交后复核失败：管理员账号可能已创建，请人工检查数据库。")
        _audit_failed(resolved, "post_verify_failed")
        return 2

    if not _audit_success(resolved, admin_id, username):
        print("管理员已创建（ID=%d），但离线审计文件写入失败，请人工补记。" % admin_id)
        return 3
    print("首个管理员初始化成功（用户 ID=%d，用户名=%s）。" % (admin_id, username))
    return 0


class SafeArgumentParser(argparse.ArgumentParser):
    """参数错误只输出固定安全提示，不回显误输入的参数名或参数值（避免泄露密码）。"""

    def error(self, message):
        sys.stderr.write("参数错误：仅支持可选 --db 参数，不接受其他参数或命令行密码。\n")
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = SafeArgumentParser(
        description="离线初始化首个管理员（仅本地交互执行，不接受命令行密码）")
    parser.add_argument("--db", default=None,
                        help="数据库文件路径（默认使用 config.DB_PATH，即 data/app.db）")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return run_bootstrap(args.db)


if __name__ == "__main__":
    sys.exit(main())
