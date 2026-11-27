"""H2/H4 收口：Alembic 升降级真实库演练（独立临时数据库）。

设计原则
--------
1. **绝不触碰开发库**：本测试只在自建的临时库
   ``codehive_migration_drill_<rand>`` 上跑 ``upgrade`` / ``downgrade``，
   开发库 ``codehive`` 只作为“管理库连接参数来源”，从不连接、更不升级/降级。
2. **允许环境性 skip**：若连不上 Postgres 管理库、或当前角色没有
   ``CREATEDB`` 权限，则 ``pytest.skip("no CREATEDB permission")``。
   这是环境限制（例如 CI 无本地 Postgres），**不是通过**；docs/72 已明确标注。
3. 能创建临时库时，真实执行并断言：
   - ``upgrade head`` 成功，``alembic_version`` == 当前迁移链头（动态解析，
     避免每次新增迁移都要手动改这里）；
   - ``downgrade base`` 成功，版本为空、核心表 ``workspaces`` /
     ``ledger_events`` 不存在；
   - 再次 ``upgrade head`` 成功（可重复升级）；
   - ``alembic check`` 无新升级操作。
4. ``finally`` 中终止连接并 ``DROP DATABASE``，确保不残留临时库。
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import URL, make_url

from app.core.config import settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_ROOT / "alembic.ini"

_DB_NAME_RE = re.compile(r"^codehive_migration_drill_[0-9a-f]+$")
# 核心表：downgrade base 之后必须不存在。
_CORE_TABLES = ("workspaces", "ledger_events")


# --------------------------------------------------------------------------- #
# 连接与建库辅助
# --------------------------------------------------------------------------- #
def _base_url() -> URL:
    """从应用配置取连接参数（只取 host/port/user/password，不连开发库）。"""
    return make_url(settings.database_url)


def _admin_kwargs() -> dict:
    url = _base_url()
    return {
        "host": url.host or "localhost",
        "port": url.port or 5432,
        "user": url.username or "postgres",
        "password": url.password or "",
        "database": "postgres",  # 管理库：连 postgres 而不是 codehive
    }


def _temp_dsn(db_name: str) -> str:
    """asyncpg 用的普通 DSN（去掉 +asyncpg 驱动后缀）。"""
    url = _base_url().set(database=db_name)
    plain = url.set(drivername="postgresql").render_as_string(hide_password=False)
    return plain


def _alembic_config(temp_db_url: str) -> Config:
    """构造只指向临时库的 Alembic Config —— 与生产 ``env.py`` 优先级一致。"""
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    # env.py 的优先级：ALEMBIC_DATABASE_URL > config.attributes['database_url']
    # > settings.database_url。这里两条都显式指向临时库，双保险。
    config.attributes["database_url"] = temp_db_url
    config.attributes["configure_logging"] = False
    return config


def _head_revision(config: Config) -> str:
    """动态解析当前迁移链头。

    新增迁移后 head 自动跟随，不再需要每次手改这里——固定值曾经导致
    CI 在 11-20 新迁移合入后持续失败（head 已推进而测试还停在旧值）。
    """
    script = ScriptDirectory.from_config(config)
    return script.get_current_head()


async def _create_database(db_name: str) -> None:
    conn = await asyncpg.connect(**_admin_kwargs())
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()


async def _drop_database(db_name: str) -> None:
    conn = await asyncpg.connect(**_admin_kwargs())
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            db_name,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
    finally:
        await conn.close()


async def _db_probe(db_name: str) -> dict:
    """读取临时库的 alembic 版本与核心表存在性。"""
    conn = await asyncpg.connect(_temp_dsn(db_name))
    try:
        version = await conn.fetchval("SELECT version_num FROM alembic_version LIMIT 1")
        tables = {}
        for name in _CORE_TABLES:
            reg = await conn.fetchval("SELECT to_regclass($1)", f"public.{name}")
            tables[name] = reg is not None
        return {"version": version, "tables": tables}
    finally:
        await conn.close()


# --------------------------------------------------------------------------- #
# 测试本体（同步用例；Alembic 命令与 asyncpg 查询各自管理事件循环）
# --------------------------------------------------------------------------- #
def test_migration_drill_upgrade_downgrade_upgrade() -> None:
    db_name = f"codehive_migration_drill_{uuid.uuid4().hex[:8]}"
    assert _DB_NAME_RE.match(db_name)

    # 1) 建临时库；无权限/连不上 → 环境性 skip（不是通过）。
    try:
        asyncio.run(_create_database(db_name))
    except Exception as exc:  # pragma: no cover - 依赖运行时环境
        pytest.skip(f"no CREATEDB permission or admin DB unreachable: {type(exc).__name__}: {exc}")

    # 注意：str(URL) 默认把密码渲染为 ***，必须显式 hide_password=False。
    temp_db_url = _base_url().set(database=db_name).render_as_string(hide_password=False)
    config = _alembic_config(temp_db_url)

    # env.py 第一优先级是 ALEMBIC_DATABASE_URL；显式设成临时库并事后还原，避免
    # 误把开发库当地址。
    previous = os.environ.get("ALEMBIC_DATABASE_URL")
    os.environ["ALEMBIC_DATABASE_URL"] = temp_db_url
    try:
        # 第 1 步：upgrade head
        command.upgrade(config, "head")
        head = _head_revision(config)
        after_upgrade = asyncio.run(_db_probe(db_name))
        assert after_upgrade["version"] == head, after_upgrade
        assert all(after_upgrade["tables"].values()), after_upgrade

        # 第 2 步：downgrade base —— 全部表回滚
        command.downgrade(config, "base")
        after_downgrade = asyncio.run(_db_probe(db_name))
        assert after_downgrade["version"] is None, after_downgrade
        for name, exists in after_downgrade["tables"].items():
            assert exists is False, f"downgrade base 后 {name} 仍存在: {after_downgrade}"

        # 第 3 步：再次 upgrade head —— 可重复升级
        command.upgrade(config, "head")
        after_reupgrade = asyncio.run(_db_probe(db_name))
        assert after_reupgrade["version"] == head, after_reupgrade
        assert all(after_reupgrade["tables"].values()), after_reupgrade

        # 第 4 步：alembic check —— 无新升级操作（有 diff 会抛异常）
        command.check(config)
    finally:
        if previous is None:
            os.environ.pop("ALEMBIC_DATABASE_URL", None)
        else:
            os.environ["ALEMBIC_DATABASE_URL"] = previous
        # 兜底清理：无论断言是否失败都删除临时库，绝不残留。
        asyncio.run(_drop_database(db_name))
