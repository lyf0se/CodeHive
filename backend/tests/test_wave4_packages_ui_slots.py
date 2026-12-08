"""Wave 4 #25 包管理器（local/git/npm 与安全防护）及声明式 UI 槽位测试。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import app.agent.extensions.packages as pkg_mod
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.loader import load_dynamic_extensions
from app.agent.extensions.packages import (
    detect_source_type,
    install_package,
    list_installed_packages,
    remove_package,
)
from app.core.config import settings
from app.core.errors import AppError
from app.core.security import trust_marker_content
from app.main import app
from app.models.workspace import Workspace
from app.schemas.chat import ChatRequest
from app.services.chat.prepare import _skill_display_path, prepare_chat
from app.skills.registry import RESERVED_BUILTIN_COMMANDS, Skill, discover_skills

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _mark_trusted(root: Path) -> None:
    trust_dir = root / ".codehive"
    trust_dir.mkdir(parents=True, exist_ok=True)
    (trust_dir / "TRUSTED").write_text(trust_marker_content(root), encoding="utf-8")


def _build_tar_gz(entries: dict[str, bytes], *, symlink_name: str | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel_path, content in entries.items():
            info = tarfile.TarInfo(name=rel_path)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))
        if symlink_name:
            sinfo = tarfile.TarInfo(name=symlink_name)
            sinfo.type = tarfile.SYMTYPE
            sinfo.linkname = "/etc/passwd"
            tf.addfile(sinfo)
    return buf.getvalue()


async def test_local_package_install_loads_extensions_and_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")
    monkeypatch.setattr(settings, "dynamic_extensions_enabled", True)
    monkeypatch.setattr(settings, "packages_install_enabled", True)
    monkeypatch.setattr(settings, "packages_local_allow_roots", str(tmp_path))

    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    _mark_trusted(ws_root)

    # 构造一个含 extension 与 skill 的本地包
    pkg_src = tmp_path / "my-pkg"
    (pkg_src / "extensions").mkdir(parents=True)
    (pkg_src / "skills" / "pkg-skill").mkdir(parents=True)
    (pkg_src / "codehive-package.json").write_text(
        json.dumps({"name": "my-pkg", "version": "1.2.3", "description": "演示包"}),
        encoding="utf-8",
    )
    (pkg_src / "extensions" / "hello_pkg_ext.py").write_text(
        (
            "def setup(api):\n"
            "    api.register_command('pkgping', lambda args, ctx: f'pong:{args}', description='ping')\n"
        ),
        encoding="utf-8",
    )
    (pkg_src / "skills" / "pkg-skill" / "SKILL.md").write_text(
        "---\nname: pkg-skill\ndescription: 包内技能\n---\n执行包内技能流程\n",
        encoding="utf-8",
    )

    user_pkg_dir = tmp_path / "user_home" / ".codehive" / "packages"
    user_ext_dir = tmp_path / "user_home" / ".codehive" / "extensions"
    user_ext_dir.mkdir(parents=True)

    # 安装到 project 作用域
    installed = await install_package(
        ws_root, source=str(pkg_src), scope="project", user_dir=user_pkg_dir
    )
    assert installed.name == "my-pkg"
    assert installed.version == "1.2.3"
    assert installed.has_extensions is True
    assert installed.has_skills is True

    # 验证列表可见
    listed = list_installed_packages(ws_root, user_dir=user_pkg_dir)
    assert len(listed) == 1 and listed[0].name == "my-pkg"

    # 验证动态扩展加载器与技能发现均能找到该包提供的内容
    loaded, records = load_dynamic_extensions(ws_root, user_dir=user_ext_dir)
    assert any(r.name == "hello_pkg_ext" and r.status == "loaded" for r in records)
    skills = discover_skills(ws_root)
    assert any(s.name == "pkg-skill" and s.source == "package:project" for s in skills)

    # 卸载后消失
    assert remove_package(ws_root, "my-pkg", scope="project", user_dir=user_pkg_dir) is True
    assert list_installed_packages(ws_root, user_dir=user_pkg_dir) == []


async def test_package_security_guards_block_tarslip_symlinks_injection_and_untrusted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")
    ws_root = tmp_path / "untrusted_ws"
    ws_root.mkdir()
    user_pkg_dir = tmp_path / "user_pkgs"

    # 0. 默认配置下（packages_install_enabled=False）必须拒绝安装
    src_dir = tmp_path / "good-dir"
    src_dir.mkdir()
    with pytest.raises(AppError) as disabled_exc:
        await install_package(ws_root, source=str(src_dir), scope="user", user_dir=user_pkg_dir)
    assert disabled_exc.value.status_code == 403
    assert disabled_exc.value.code == "packages_install_disabled"

    monkeypatch.setattr(settings, "packages_install_enabled", True)
    monkeypatch.setattr(settings, "packages_local_allow_roots", str(tmp_path))

    # 0b. user 作用域与远程来源未显式确认 confirm_trusted=True 时必须拒绝
    with pytest.raises(AppError) as confirm_exc:
        await install_package(ws_root, source=str(src_dir), scope="user", user_dir=user_pkg_dir)
    assert confirm_exc.value.status_code == 403
    assert confirm_exc.value.code == "trust_confirmation_required"

    # 1. 未信任工作区拒绝 project 作用域安装
    with pytest.raises(AppError) as untrusted_exc:
        await install_package(
            ws_root,
            source=str(src_dir),
            scope="project",
            confirm_trusted=True,
            user_dir=user_pkg_dir,
        )
    assert untrusted_exc.value.status_code == 403

    # 2. Tar Slip（../../evil.py）被拒
    evil_tar = tmp_path / "tarslip.tar.gz"
    evil_tar.write_bytes(_build_tar_gz({"../../evil.py": b"print(1)"}))
    with pytest.raises(AppError) as slip_exc:
        await install_package(
            ws_root,
            source=str(evil_tar),
            scope="user",
            confirm_trusted=True,
            user_dir=user_pkg_dir,
        )
    assert slip_exc.value.code == "unsafe_archive_path"

    # 3. Tar 符号链接成员被拒
    sym_tar = tmp_path / "sym.tar.gz"
    sym_tar.write_bytes(_build_tar_gz({"README.md": b"hi"}, symlink_name="leak_link"))
    with pytest.raises(AppError) as sym_exc:
        await install_package(
            ws_root,
            source=str(sym_tar),
            scope="user",
            confirm_trusted=True,
            user_dir=user_pkg_dir,
        )
    assert sym_exc.value.code == "unsafe_archive_entry"

    # 4. Git URL 参数注入与 SSRF（以 - 开头、http://、169.254.169.254）被拒
    for bad_git in (
        "-u/tmp/evil",
        "http://169.254.169.254/repo.git",
        "ssh://git@localhost/evil.git",
    ):
        with pytest.raises(AppError) as git_exc:
            await install_package(
                ws_root,
                source=bad_git,
                source_type="git",
                scope="user",
                confirm_trusted=True,
                name="badgit",
                user_dir=user_pkg_dir,
            )
        assert git_exc.value.code == "invalid_git_url"

    # 5. Zip 炸弹实际流式字节熔断与本地 ~/.codehive 隔离
    fake_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(fake_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.txt", b"A" * 4096)
    monkeypatch.setattr(pkg_mod, "MAX_ARCHIVE_FILE_BYTES", 1024)
    with pytest.raises(AppError) as bomb_exc:
        await install_package(
            ws_root,
            source=str(fake_zip),
            scope="user",
            confirm_trusted=True,
            user_dir=user_pkg_dir,
        )
    assert bomb_exc.value.code == "archive_file_too_large"
    monkeypatch.setattr(pkg_mod, "MAX_ARCHIVE_FILE_BYTES", 10 * 1024 * 1024)

    monkeypatch.setattr(settings, "packages_local_allow_roots", "")
    _mark_trusted(ws_root)
    with pytest.raises(AppError) as scope_esc_exc:
        await install_package(
            ws_root,
            source=str(src_dir),
            scope="project",
            confirm_trusted=True,
            user_dir=user_pkg_dir,
        )
    assert scope_esc_exc.value.code == "unsafe_local_package_source"


async def test_npm_tarball_install_with_mock_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "packages_install_enabled", True)
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    user_pkg_dir = tmp_path / "user_pkgs"

    tb_bytes = _build_tar_gz(
        {
            "package/package.json": json.dumps({"name": "@demo/helper", "version": "0.2.0"}).encode(
                "utf-8"
            ),
            "package/extensions/helper_ext.py": b"def setup(api):\n    pass\n",
        }
    )
    tb_sri = "sha512-" + base64.b64encode(hashlib.sha512(tb_bytes).digest()).decode("ascii")

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".tgz"):
            return httpx.Response(200, content=tb_bytes)
        return httpx.Response(
            200,
            json={
                "name": "@demo/helper",
                "dist-tags": {"latest": "0.2.0"},
                "versions": {
                    "0.2.0": {
                        "name": "@demo/helper",
                        "version": "0.2.0",
                        "description": "npm 扩展包",
                        "dist": {
                            "tarball": "https://registry.npmjs.org/@demo/helper/-/helper-0.2.0.tgz",
                            "integrity": tb_sri,
                        },
                    }
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        pkg = await install_package(
            ws_root,
            source="npm:@demo/helper@0.2.0",
            scope="user",
            confirm_trusted=True,
            user_dir=user_pkg_dir,
            http_client=client,
        )
        assert pkg.name == "@demo/helper"
        assert pkg.dir_name == "demo__helper"
        assert pkg.source_type == "npm"
        assert pkg.has_extensions is True
    finally:
        await client.aclose()

    # SRI 完整性不匹配必须被拦截
    def _bad_sri_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".tgz"):
            return httpx.Response(200, content=tb_bytes)
        return httpx.Response(
            200,
            json={
                "name": "@demo/tampered",
                "versions": {
                    "1.0.0": {
                        "dist": {
                            "tarball": "https://registry.npmjs.org/@demo/tampered/-/t-1.0.0.tgz",
                            "integrity": "sha512-AAAA",
                        }
                    }
                },
            },
        )

    bad_client = httpx.AsyncClient(transport=httpx.MockTransport(_bad_sri_handler))
    try:
        with pytest.raises(AppError) as sri_exc:
            await install_package(
                ws_root,
                source="npm:@demo/tampered@1.0.0",
                scope="user",
                confirm_trusted=True,
                user_dir=user_pkg_dir,
                http_client=bad_client,
            )
        assert sri_exc.value.code == "npm_integrity_mismatch"
    finally:
        await bad_client.aclose()


async def test_extension_context_ui_slots_emit_and_clear(tmp_path: Path) -> None:
    emitted: list[tuple[str, dict]] = []
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        emit_event=lambda name, payload: emitted.append((name, dict(payload))),
    )
    slot = ctx.set_ui_slot(
        "widget",
        "build-progress",
        title="增量索引",
        text="正在处理文件",
        tone="info",
        badge="2/5",
        progress=0.4,
        items=[{"label": "阶段", "value": "parsing"}],
    )
    assert slot["area"] == "widget"
    assert slot["progress"] == 0.4
    assert ctx.get_ui_slots()["widget"]["build-progress"]["title"] == "增量索引"
    assert emitted[-1][0] == "ui_slot"
    assert emitted[-1][1]["action"] == "upsert"

    ctx.clear_ui_slot("widget", "build-progress")
    assert ctx.get_ui_slots()["widget"] == {}
    assert emitted[-1][1] == {"action": "clear", "area": "widget", "slot_id": "build-progress"}


async def test_packages_rest_api_and_slash_pkg_command(
    db_session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws_root = tmp_path / "api_ws"
    ws_root.mkdir()
    _mark_trusted(ws_root)
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")
    monkeypatch.setattr(settings, "packages_install_enabled", True)
    monkeypatch.setattr(settings, "packages_local_allow_roots", str(tmp_path))

    src_pkg = tmp_path / "api-pkg"
    (src_pkg / "extensions").mkdir(parents=True)
    (src_pkg / "extensions" / "api_ext.py").write_text(
        "def setup(api):\n    pass\n", encoding="utf-8"
    )

    ws = Workspace(
        id=uuid.uuid4(),
        name="pkg-api-ws",
        root_path=str(ws_root),
        primary_language="python",
    )
    db_session.add(ws)
    await db_session.commit()

    # 让 REST API 与 /pkg 隔离到临时目录，不污染宿主机真实 ~/.codehive
    fake_home = tmp_path / "fake_home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # scope=user 未显式传 confirm_trusted=True 必须拒绝
        resp_unconfirmed = await client.post(
            f"/api/workspaces/{ws.id}/packages/install",
            json={"source": str(src_pkg), "scope": "user", "source_type": "local"},
        )
        assert resp_unconfirmed.status_code == 403

        resp_install = await client.post(
            f"/api/workspaces/{ws.id}/packages/install",
            json={"source": str(src_pkg), "scope": "project", "source_type": "local"},
        )
        assert resp_install.status_code == 200
        data = resp_install.json()
        assert data["installed"]["name"] == "api-pkg"
        assert any(
            e["name"] == "api_ext" and e["status"] == "loaded" for e in data["loaded_extensions"]
        )

        resp_list = await client.get(f"/api/workspaces/{ws.id}/packages")
        assert resp_list.status_code == 200
        assert any(p["name"] == "api-pkg" for p in resp_list.json()["packages"])

        # /pkg list 与拼写错误的 --scope 校对
        prepared = await prepare_chat(
            db_session,
            ws,
            ChatRequest(message="/pkg list", mode="coding"),
        )
        assert prepared.direct_answer is not None
        assert "api-pkg" in prepared.direct_answer

        bad_scope = await prepare_chat(
            db_session,
            ws,
            ChatRequest(message="/pkg install ./x --scope prject", mode="coding"),
        )
        assert bad_scope.direct_answer is not None
        assert "非法" in bad_scope.direct_answer

        resp_del = await client.delete(f"/api/workspaces/{ws.id}/packages/api-pkg?scope=project")
        assert resp_del.status_code == 200
        assert resp_del.json()["removed"] is True

    # 验证技能显示路径脱敏（package:user -> ~/...）与内置命令保留集合、来源歧义拦截
    assert {"pkg", "reload", "skill"}.issubset(RESERVED_BUILTIN_COMMANDS)
    user_pkg_skill = fake_home / ".codehive" / "packages" / "demo" / "skills" / "s1" / "SKILL.md"
    user_pkg_skill.parent.mkdir(parents=True)
    user_pkg_skill.write_text("# s1", encoding="utf-8")
    display = _skill_display_path(
        Skill(
            name="s1", description="d", body="b", source="package:user", path=str(user_pkg_skill)
        ),
        ws_root,
    )
    assert display.startswith("~/")
    with pytest.raises(AppError) as ambig_exc:
        detect_source_type("plain-typo-without-prefix")
    assert ambig_exc.value.code == "ambiguous_package_source"


async def test_package_hardening_symlinks_tar_npm_git_locks_and_sanitized_to_dict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W34-P0-23 & 包管理安全收口：软链、tar 稀疏炸弹、npm 限额、403/404 顺序、锁统一与 path 脱敏。"""
    import os
    import threading

    ws_root = tmp_path / "pkg_sec_ws"
    ws_root.mkdir()
    _mark_trusted(ws_root)
    monkeypatch.setattr(settings, "packages_install_enabled", True)

    # 1. user_packages_dir / project_packages_dir 不提前 resolve；.codehive 为软链时拒绝
    assert pkg_mod.project_packages_dir(ws_root) == ws_root / ".codehive" / "packages"
    user_pkg_dir = tmp_path / "uhome" / ".codehive" / "packages"
    user_pkg_dir.parent.mkdir(parents=True)
    monkeypatch.setattr(pkg_mod, "_is_link", lambda p: Path(p) == user_pkg_dir.parent)
    with pytest.raises(AppError) as ulink_exc:
        pkg_mod._scope_root(ws_root, "user", user_dir=user_pkg_dir)
    assert ulink_exc.value.code == "unsafe_package_symlink"
    assert pkg_mod.list_installed_packages(ws_root, user_dir=user_pkg_dir) == []
    monkeypatch.undo()

    # 2. InstalledPackage.to_dict() 对外脱敏 path（保留内部真实路径供加载使用）
    monkeypatch.setattr(settings, "packages_install_enabled", True)
    monkeypatch.setattr(settings, "packages_local_allow_roots", str(tmp_path))
    local_pkg = tmp_path / "demo-pkg"
    (local_pkg / "extensions").mkdir(parents=True)
    (local_pkg / "extensions" / "p_ext.py").write_text(
        "def setup(api):\n    pass\n", encoding="utf-8"
    )
    installed = await install_package(
        ws_root, source=str(local_pkg), scope="project", user_dir=user_pkg_dir
    )
    assert str(ws_root) in installed.path
    assert installed.to_dict()["path"] == "project:demo-pkg"
    assert str(ws_root) not in installed.to_dict()["path"]

    # 3. _safe_extract_tar_stream 拒绝负 size 与超大稀疏头/非普通文件成员总体积轰炸
    # 直接构造 fake tar stream：用 tarfile mock member.size < 0 与目录声明超限
    neg_member = tarfile.TarInfo(name="evil.txt")
    neg_member.size = -1
    monkeypatch.setattr(tarfile, "open", lambda *a, **kw: _FakeTar([neg_member]))
    with pytest.raises(AppError) as neg_exc:
        pkg_mod._safe_extract_tar_stream(io.BytesIO(b"x"), tmp_path / "out_neg")
    assert neg_exc.value.code == "invalid_archive"

    huge_dir1 = tarfile.TarInfo(name="d1")
    huge_dir1.type = tarfile.DIRTYPE
    huge_dir1.size = 1024
    huge_dir2 = tarfile.TarInfo(name="d2")
    huge_dir2.type = tarfile.DIRTYPE
    huge_dir2.size = 1024
    monkeypatch.setattr(pkg_mod, "MAX_ARCHIVE_FILE_BYTES", 2048)
    monkeypatch.setattr(pkg_mod, "MAX_ARCHIVE_TOTAL_BYTES", 1500)
    monkeypatch.setattr(tarfile, "open", lambda *a, **kw: _FakeTar([huge_dir1, huge_dir2]))
    with pytest.raises(AppError) as sparse_exc:
        pkg_mod._safe_extract_tar_stream(io.BytesIO(b"x"), tmp_path / "out_sparse")
    assert sparse_exc.value.code == "archive_total_too_large"
    monkeypatch.undo()
    monkeypatch.setattr(settings, "packages_install_enabled", True)

    # 4. _install_from_npm metadata 禁止 3xx 重定向且受 4 MiB 上限约束
    redir_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(302, headers={"location": "https://evil.example/meta"})
        )
    )
    try:
        with pytest.raises(AppError) as redir_exc:
            await install_package(
                ws_root,
                source="npm:@demo/redir@1.0.0",
                scope="user",
                confirm_trusted=True,
                user_dir=user_pkg_dir,
                http_client=redir_client,
            )
        assert redir_exc.value.code == "npm_metadata_failed"
    finally:
        await redir_client.aclose()

    monkeypatch.setattr(pkg_mod, "MAX_NPM_METADATA_BYTES", 64)
    big_meta_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, content=b"{" + b" " * 128 + b"}")
        )
    )
    try:
        with pytest.raises(AppError) as meta_big_exc:
            await install_package(
                ws_root,
                source="npm:@demo/bigmeta@1.0.0",
                scope="user",
                confirm_trusted=True,
                user_dir=user_pkg_dir,
                http_client=big_meta_client,
            )
        assert meta_big_exc.value.code == "npm_metadata_too_large"
    finally:
        await big_meta_client.aclose()
        monkeypatch.setattr(pkg_mod, "MAX_NPM_METADATA_BYTES", 4 * 1024 * 1024)

    # 5. _validate_local_package_source 先 403 再 404，防止探测宿主机路径存在性
    monkeypatch.setattr(settings, "packages_local_allow_roots", "")
    outside_missing = tmp_path / "definitely_missing_outside_dir"
    with pytest.raises(AppError) as esc_403:
        pkg_mod._validate_local_package_source(str(outside_missing), ws_root)
    assert esc_403.value.status_code == 403
    with pytest.raises(AppError) as ws_404:
        pkg_mod._validate_local_package_source(str(ws_root / "missing_inside_ws"), ws_root)
    assert ws_404.value.status_code == 404

    # 6. _copy_local_dir_safe 大小写无关跳过 .GIT / .SSH；_allowed_local_source_roots 支持 ;
    src_case = tmp_path / "case_src"
    (src_case / ".GIT").mkdir(parents=True)
    (src_case / ".GIT" / "config").write_text("secret", encoding="utf-8")
    (src_case / "ok.txt").write_text("hi", encoding="utf-8")
    dest_case = tmp_path / "case_dest"
    pkg_mod._copy_local_dir_safe(src_case, dest_case)
    assert not (dest_case / ".GIT").exists()
    assert (dest_case / "ok.txt").is_file()

    monkeypatch.setattr(
        settings,
        "packages_local_allow_roots",
        f"{tmp_path / 'a'};{tmp_path / 'b'}",
    )
    allowed_roots = pkg_mod._allowed_local_source_roots(ws_root)
    assert (tmp_path / "a").resolve() in allowed_roots
    assert (tmp_path / "b").resolve() in allowed_roots

    # 7. _validate_public_https_url 正确读取 clone_private_allowlist_set
    monkeypatch.setattr(settings, "clone_private_host_allowlist", "internal.git.corp")
    assert (
        pkg_mod._validate_public_https_url(
            "https://internal.git.corp/org/repo.git",
            error_code="invalid_git_url",
            resolve_hosts=True,
        )
        == "https://internal.git.corp/org/repo.git"
    )

    # 8. _run_git_clone_sync 传参含安全禁令且清理只读 .git
    captured_cmds: list[tuple[list[str], dict[str, str]]] = []

    def _fake_git_run(cmd, **kwargs):
        captured_cmds.append((list(cmd), dict(kwargs.get("env") or {})))
        tdir = Path(cmd[-1])
        (tdir / ".git").mkdir(parents=True, exist_ok=True)
        (tdir / ".git" / "packed").write_text("x", encoding="utf-8")
        (tdir / "README.md").write_text("ok", encoding="utf-8")
        return type("Proc", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(pkg_mod.subprocess, "run", _fake_git_run)
    git_dest = tmp_path / "git_clone_out"
    git_dest.mkdir()
    pkg_mod._run_git_clone_sync("https://example.com/a/b.git", git_dest)
    git_cmd, git_env = captured_cmds[0]
    assert "--single-branch" in git_cmd
    assert "http.followRedirects=false" in git_cmd
    assert "protocol.http.allow=never" in git_cmd
    assert "protocol.ssh.allow=never" in git_cmd
    assert "protocol.ext.allow=never" in git_cmd
    assert "core.fsmonitor=false" in git_cmd
    assert f"core.hooksPath={'NUL' if os.name == 'nt' else '/dev/null'}" in git_cmd
    assert git_env.get("GIT_CONFIG_NOSYSTEM") == "1"
    assert not (git_dest / ".git").exists()

    # 9. install_package 与 remove_package 共享同一把按作用域/根目录分片的互斥锁
    root = pkg_mod._scope_root(ws_root, "project", user_dir=user_pkg_dir)
    l1 = pkg_mod._get_package_lock("project", root)
    l2 = pkg_mod._get_package_lock("user", user_pkg_dir)
    assert isinstance(l1, type(threading.Lock()))
    assert l1 is pkg_mod._get_package_lock("project", root)
    assert l1 is not l2

    # 10. _acquire_package_lock_async 在等待期间被取消后绝不泄漏底层 threading.Lock
    import asyncio

    shared_lock = threading.Lock()
    shared_lock.acquire()
    task = asyncio.create_task(pkg_mod._acquire_package_lock_async(shared_lock).__aenter__())
    await asyncio.sleep(0.08)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    shared_lock.release()
    # 立即再次尝试加锁应立即可得，无泄漏锁死
    assert shared_lock.acquire(timeout=0.5) is True
    shared_lock.release()


class _FakeTar:
    def __init__(self, members: list[tarfile.TarInfo]) -> None:
        self._members = members

    def __enter__(self) -> _FakeTar:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def __iter__(self):
        return iter(self._members)

    def extractfile(self, _member: tarfile.TarInfo):
        return None
