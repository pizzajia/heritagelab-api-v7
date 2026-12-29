"""数据库初始化：建表 + 建索引。

本文件只做三件事：
1. 定义 9 张业务表的结构；
2. 用 CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT EXISTS 建表和索引；
3. 提供一个可以重复调用的 init_db()。

安全原则（与项目规则一致）：
- 不使用 DROP TABLE，不清空数据，不重建数据库；
- 已存在的表会原样跳过，不会改动已有记录；
- 本文件只负责“表结构”；非遗资料补缺由 seed_heritage.ensure_heritage_ready()
  在网站启动或首次安装时完成（只插入缺失 id，不覆盖已有记录）。

与 database.py 的区别：
- database.py 管“怎么连数据库”（连接、事务、关闭）；
- init_db.py 管“数据库里应该有哪些表”（结构定义 + 建表动作）。
"""
from backend.db import artwork_schema, submission_schema
from backend.db.database import DbPath, transaction

# ---------------------------------------------------------------------------
# 表结构
# 说明：每条 SQL 对应一张表，字段顺序与现有 data/app.db 保持一致。
# ---------------------------------------------------------------------------

# 旧版（v12 及之前）用户表：8 列，不含 role。
# 保留它用于 include_s12=False / include_v13=False 的历史测试夹具与旧库兼容。
USER_TABLE_STATEMENT_V12 = """
    CREATE TABLE IF NOT EXISTS "user" (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        password_salt TEXT NOT NULL,
        hash_iterations INTEGER NOT NULL,
        nickname TEXT,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL
    )
    """

# S12.4 v13 全新安装用户表：9 列，role 追加在 created_at 之后，
# 与 ALTER TABLE 迁移后的列顺序、约束保持一致。
USER_TABLE_STATEMENT_V13 = """
    CREATE TABLE IF NOT EXISTS "user" (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        password_salt TEXT NOT NULL,
        hash_iterations INTEGER NOT NULL,
        nickname TEXT,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin'))
    )
    """

TABLE_STATEMENTS = (
    # 用户表：注册用户的账号信息。密码只存“加盐哈希”，绝不存明文。
    USER_TABLE_STATEMENT_V12,
    # 登录会话表：浏览器 Cookie 里的令牌只存哈希，数据库泄露也拿不到可用令牌。
    """
    CREATE TABLE IF NOT EXISTS user_session (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES "user"(id),
        token_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        last_seen_at TEXT
    )
    """,
    # 文件登记表：所有物理文件（上传图、生成图）的唯一元信息。
    """
    CREATE TABLE IF NOT EXISTS file_record (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        filename TEXT NOT NULL,
        stored_name TEXT NOT NULL,
        path TEXT NOT NULL,
        size INTEGER NOT NULL,
        mime_type TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        source TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    # 非遗文化表：项目资料。source 字段记录资料来源，避免编造内容。
    """
    CREATE TABLE IF NOT EXISTS heritage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        category TEXT NOT NULL,
        level TEXT,
        region TEXT,
        description TEXT,
        history TEXT,
        craft_process TEXT,
        pattern TEXT,
        color TEXT,
        cover_file_id INTEGER REFERENCES file_record(id),
        source TEXT,
        created_at TEXT NOT NULL
    )
    """,
    # 问答会话主表：一次对话对应一条记录。
    """
    CREATE TABLE IF NOT EXISTS chat_session (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL UNIQUE,
        user_id INTEGER REFERENCES "user"(id),
        title TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    # 问答消息表：保存每一轮提问与回答，source_flag 标记回答是否有站点资料来源。
    """
    CREATE TABLE IF NOT EXISTS chat_message (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL REFERENCES chat_session(session_id),
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        source_flag TEXT,
        created_at TEXT NOT NULL
    )
    """,
    # 生成图片表：记录提示词与生成参数，便于复现与 10 分钟内结果复用。
    """
    CREATE TABLE IF NOT EXISTS generated_image (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_id INTEGER NOT NULL REFERENCES file_record(id),
        prompt TEXT NOT NULL,
        optimized_prompt TEXT,
        model TEXT,
        size TEXT,
        created_at TEXT NOT NULL
    )
    """,
    # 作品表：owner_user_id 保证“只能管理自己的作品”。
    """
    CREATE TABLE IF NOT EXISTS artwork (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT,
        author TEXT,
        cover_file_id INTEGER REFERENCES file_record(id),
        source TEXT NOT NULL,
        generated_image_id INTEGER REFERENCES generated_image(id),
        owner_user_id INTEGER NOT NULL REFERENCES "user"(id),
        status TEXT NOT NULL DEFAULT 'published',
        created_at TEXT NOT NULL
    )
    """,
    # AI 用量记录表：每日额度的唯一判定依据。
    # status 取值：pending / success / unknown / failed / timeout / rejected。
    """
    CREATE TABLE IF NOT EXISTS ai_usage_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES "user"(id),
        feature_type TEXT NOT NULL,
        quota_date TEXT NOT NULL,
        status TEXT NOT NULL,
        provider TEXT,
        model TEXT,
        request_id TEXT,
        provider_task_id TEXT,
        session_id TEXT,
        generated_image_id INTEGER,
        error_code TEXT,
        tokens_in INTEGER,
        tokens_out INTEGER,
        images INTEGER,
        estimated_cost REAL,
        created_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
)

# ---------------------------------------------------------------------------
# 索引
# 索引的作用：给经常被查询的字段建“目录”，数据量大时不用整表扫描。
# ---------------------------------------------------------------------------
INDEX_STATEMENTS = (
    # 按门类筛选非遗项目时使用。
    "CREATE INDEX IF NOT EXISTS idx_heritage_category ON heritage(category)",
    # 读取某个会话的全部消息时使用。
    "CREATE INDEX IF NOT EXISTS idx_chat_message_session ON chat_message(session_id)",
    # 统计某用户某天某功能的额度时使用。
    "CREATE INDEX IF NOT EXISTS idx_usage_quota "
    "ON ai_usage_log(user_id, feature_type, quota_date, status)",
    # 部分唯一索引：只对“有 request_id”的用量记录去重，用于防止重复提交重复计费。
    #
    # 关于 NULL 的正确理解（S1.1 修正）：
    # SQLite 的 UNIQUE 索引把两个 NULL 视为“互不相等”，
    # 所以即使没有 WHERE 条件，多条 request_id 为 NULL 的记录也能正常写入。
    # 这里保留 WHERE request_id IS NOT NULL 的目的不是“避免 NULL 冲突”，而是：
    #   1. 只把真正的请求 ID 纳入唯一约束，语义清晰；
    #   2. 不把还没拿到 request_id 的记录放进索引，索引更小更快。
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_pending "
    "ON ai_usage_log(request_id) WHERE request_id IS NOT NULL",
)

# ---------------------------------------------------------------------------
# S12.1：用户上传记录表（仅在“全新数据库”或执行迁移脚本时创建）
# 为什么单独放这里？
#   - 正式库是旧库，网站启动时的 init_db() 不能自动改旧库结构（需先备份+副本演练）；
#   - 全新安装的数据库没有任何旧数据，可以直接建齐 10 张表。
# 表只保存“归属与生命周期”，文件元信息仍复用 file_record，不重复保存。
# ---------------------------------------------------------------------------
S12_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS upload_record (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_id INTEGER NOT NULL UNIQUE REFERENCES file_record(id),
        owner_user_id INTEGER NOT NULL REFERENCES "user"(id),
        status TEXT NOT NULL DEFAULT 'temporary',
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
)

S12_INDEX_STATEMENTS = (
    # 按用户 + 状态查询“我的临时图片 / 已发布 / 已删除”
    "CREATE INDEX IF NOT EXISTS idx_upload_record_owner_status "
    "ON upload_record(owner_user_id, status)",
    # 清理工具按状态 + 过期时间扫描
    "CREATE INDEX IF NOT EXISTS idx_upload_record_status_expires "
    "ON upload_record(status, expires_at)",
)

# ---------------------------------------------------------------------------
# S12.4 v13：管理员审计表与 3 个索引（仅全新安装或显式 include_v13=True）
# 已有旧库启动时不会执行这些语句，也不会自动 ALTER user 表。
# ---------------------------------------------------------------------------
V13_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS admin_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        admin_user_id INTEGER NOT NULL REFERENCES "user"(id),
        action_type TEXT NOT NULL,
        target_type TEXT NOT NULL,
        target_id TEXT,
        reason TEXT,
        result TEXT NOT NULL CHECK (result IN ('success', 'failed')),
        request_id TEXT,
        detail_json TEXT,
        created_at TEXT NOT NULL
    )
    """,
)

V13_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_admin_audit_created "
    "ON admin_audit_log(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_admin_audit_admin_created "
    "ON admin_audit_log(admin_user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_admin_audit_target "
    "ON admin_audit_log(target_type, target_id, created_at)",
)


# ---------------------------------------------------------------------------
# S12.5 v14：非遗资料来源、图片授权与两轮审核表（仅全新安装或显式 include_v14=True）
# 已有旧库启动时不会执行这些语句，也不会自动升级；旧库升级使用 migrate_v14.py。
# ---------------------------------------------------------------------------
V14_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS heritage_source_record (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        heritage_id INTEGER NOT NULL REFERENCES heritage(id),
        title TEXT NOT NULL,
        publisher TEXT NOT NULL,
        url TEXT,
        source_type TEXT NOT NULL CHECK (source_type IN (
            'official_catalog', 'government_document', 'museum',
            'research_institution', 'academic_paper', 'other'
        )),
        accessed_at TEXT NOT NULL,
        notes TEXT,
        created_by INTEGER NOT NULL REFERENCES "user"(id),
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS heritage_image_license (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        heritage_id INTEGER NOT NULL REFERENCES heritage(id),
        file_id INTEGER REFERENCES file_record(id),
        source_record_id INTEGER REFERENCES heritage_source_record(id),
        license_status TEXT NOT NULL DEFAULT 'unverified'
            CHECK (license_status IN ('unverified', 'authorized', 'rejected')),
        license_name TEXT,
        evidence_note TEXT,
        attribution TEXT,
        reviewed_by INTEGER REFERENCES "user"(id),
        reviewed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS heritage_review_record (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        heritage_id INTEGER NOT NULL REFERENCES heritage(id),
        review_round INTEGER NOT NULL CHECK (review_round IN (1, 2)),
        result TEXT NOT NULL CHECK (result IN ('passed', 'changes_required')),
        content_digest TEXT NOT NULL CHECK (
            length(content_digest) = 64
            AND content_digest NOT GLOB '*[^0-9a-f]*'
        ),
        evidence_source_ids TEXT NOT NULL DEFAULT '[]',
        notes TEXT NOT NULL,
        reviewer_admin_id INTEGER NOT NULL REFERENCES "user"(id),
        created_at TEXT NOT NULL
    )
    """,
)

V14_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_heritage_source_project "
    "ON heritage_source_record(heritage_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_heritage_license_project "
    "ON heritage_image_license(heritage_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_heritage_license_file "
    "ON heritage_image_license(file_id)",
    "CREATE INDEX IF NOT EXISTS idx_heritage_license_source "
    "ON heritage_image_license(source_record_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_heritage_license_project_file "
    "ON heritage_image_license(heritage_id, file_id) WHERE file_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_heritage_review_project_round "
    "ON heritage_review_record(heritage_id, review_round, created_at)",
)


# ---------------------------------------------------------------------------
# S12.6 v15：作品审核字段与审核记录表（仅全新安装或显式 include_v15=True）
# 已有旧库启动时不会执行这些语句，也不会自动升级；旧库升级使用 migrate_v15.py。
# ---------------------------------------------------------------------------
V15_TABLE_STATEMENTS = (
    artwork_schema.REVIEW_LOG_TABLE_SQL,
)

V15_INDEX_STATEMENTS = tuple(
    statement.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
    for statement in artwork_schema.INDEX_SQL.values()
)

# S15 v16：用户投稿非遗项目与来源表（仅全新安装或显式 include_v16=True）
V16_TABLE_STATEMENTS = tuple(
    statement.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
    for statement in submission_schema.TABLE_SQL.values()
)
V16_INDEX_STATEMENTS = tuple(
    statement.replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1)
    if statement.startswith("CREATE UNIQUE INDEX ")
    else statement.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
    for statement in submission_schema.INDEX_SQL.values()
)


def init_db(db_path: DbPath = None, include_s12: bool = None,
            include_v13: bool = None, include_v14: bool = None,
            include_v15: bool = None, include_v16: bool = None) -> None:
    """创建缺失的表与索引，可重复执行。

    参数：
        db_path    ：数据库文件路径。默认使用 data/app.db；
                     测试时传临时路径，就只会操作临时数据库。
        include_s12：是否创建 S12 新增的 upload_record 表。
                     None（默认）：全新空库自动创建；已有旧表结构的库不创建，
                     避免网站启动时未经迁移演练就改动正式库结构。
                     True：显式要求创建（迁移脚本/新装流程使用）。
        include_v13：是否创建 S12.4 的 v13 结构（user.role + admin_audit_log + 3 索引）。
                     None（默认）：全新空库（且 include_s12 为真）自动创建；
                     已有数据库不创建，启动时绝不自动 ALTER 旧库。
                     False：保持 v12/旧版结构（历史测试夹具使用）。
                     True：显式创建 v13 结构；若已有旧 user 表缺少 role 会拒绝并回滚，
                     不执行 ALTER。
        include_v14：是否创建 S12.5 的 v14 三张资料表与 6 个索引。
                     None/False（默认）：不创建，保持既有行为，旧库升级使用 migrate_v14.py。
                     True：显式创建；会同时要求 v13 结构就绪（include_v13=False 时拒绝）。
        include_v15：是否创建 S12.6 的 v15 作品审核字段与 artwork_review_log 表。
                     None/False（默认）：不创建，保持既有行为，旧库升级使用 migrate_v15.py。
                     True：显式创建；会同时要求 v14 结构就绪（include_v14=False 时拒绝）。

    为什么可以重复执行？
    因为全部使用 IF NOT EXISTS：表或索引已存在时 SQLite 会直接跳过，
    既不会报错，也不会删除或改动已有数据。

    为什么用 immediate=True（BEGIN IMMEDIATE）？
    建表属于“结构变更”，一开始就申请写锁可以避免两个进程同时初始化时互相干扰；
    同时整个初始化（所有建表 + 所有建索引）处于同一个显式事务中，
    中途任何一条 SQL 失败，本次新建的表和索引会整体回滚，不会留下“半成品”数据库。
    """
    with transaction(db_path, immediate=True) as conn:
        existing = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")}
        fresh = len(existing) == 0
        raw_include_v13, raw_include_v14 = include_v13, include_v14
        if include_s12 is None:
            include_s12 = fresh
        if include_v13 is None:
            include_v13 = bool(fresh and include_s12)
        if include_v16 is None:
            include_v16 = False
        if include_v16 and include_v15 is False:
            raise RuntimeError("include_v16=True 需要同时启用 v15 结构，不能设置 include_v15=False")
        if include_v16:
            # 全新安装 v16 时级联启用旧结构，避免重复初始化既有 v16 库被参数默认值误拦截
            if raw_include_v14 is False:
                raise RuntimeError("include_v16=True 需要同时启用 v14 结构，不能设置 include_v14=False")
            if raw_include_v13 is False:
                raise RuntimeError("include_v16=True 需要同时启用 v13 结构，不能设置 include_v13=False")
            include_v15 = True
            include_v14 = True
            include_v13 = True
            include_s12 = True
        if include_v15 is None:
            include_v15 = False
        if include_v16:
            include_v15 = True
        if include_v15 and include_v14 is False:
            raise RuntimeError("include_v15=True 需要同时启用 v14 结构，不能设置 include_v14=False")
        if include_v14 is None:
            include_v14 = False
        if include_v15:
            include_v14 = True
        if include_v14 and include_v13 is False:
            raise RuntimeError("include_v14=True 需要同时启用 v13 结构，不能设置 include_v13=False")
        if include_v14:
            include_v13 = True
        if include_v13:
            include_s12 = True
            if not fresh and "user" in existing:
                user_cols = [row["name"] for row in conn.execute(
                    'PRAGMA table_info("user")').fetchall()]
                if "role" not in user_cols:
                    raise RuntimeError(
                        "已有旧数据库不支持自动升级到 v13；请先备份并使用 migrate_v13.py")
        if include_v15 and not fresh and "artwork" in existing:
            artwork_cols = [row["name"] for row in conn.execute(
                "PRAGMA table_info(artwork)").fetchall()]
            expected_v15 = [item[0] for item in artwork_schema.EXPECTED_ARTWORK_COLUMNS_V15]
            if artwork_cols != expected_v15:
                raise RuntimeError(
                    "已有数据库不支持自动升级到 v15；请先备份并使用 migrate_v15.py")
        if include_v16 and not fresh:
            # 既有数据库不得通过 init_db 自动升级到 v16；必须走 migrate_v16 的备份/事务路径。
            if not set(submission_schema.V16_TABLES).issubset(existing):
                raise RuntimeError(
                    "已有数据库不支持自动升级到 v16；请先备份并使用 migrate_v16.py")
        statements = list(TABLE_STATEMENTS)
        if include_v13:
            statements[0] = USER_TABLE_STATEMENT_V13
        if include_v15:
            statements = [
                artwork_schema.ARTWORK_TABLE_SQL_V15
                if "CREATE TABLE IF NOT EXISTS artwork" in statement else statement
                for statement in statements
            ]
        for statement in statements:
            conn.execute(statement)
        if include_s12:
            for statement in S12_TABLE_STATEMENTS:
                conn.execute(statement)
            for statement in S12_INDEX_STATEMENTS:
                conn.execute(statement)
        if include_v13:
            for statement in V13_TABLE_STATEMENTS:
                conn.execute(statement)
            for statement in V13_INDEX_STATEMENTS:
                conn.execute(statement)
        if include_v14:
            for statement in V14_TABLE_STATEMENTS:
                conn.execute(statement)
            for statement in V14_INDEX_STATEMENTS:
                conn.execute(statement)
        if include_v15:
            for statement in V15_TABLE_STATEMENTS:
                conn.execute(statement)
            for statement in V15_INDEX_STATEMENTS:
                conn.execute(statement)
        if include_v16:
            for statement in V16_TABLE_STATEMENTS:
                conn.execute(statement)
            for statement in V16_INDEX_STATEMENTS:
                conn.execute(statement)
        for statement in INDEX_STATEMENTS:
            conn.execute(statement)
