"""轻量 `.gitignore` 规则解析与匹配器。

为 `list_dir`、`glob`、`grep` 提供与 Git 一致的目录/文件忽略过滤，避免在大型仓库
（例如前端构建产物、缓存、生成代码）中盲目扫盘。安全敏感路径（`.env*`、`.git` 等）
仍由 `app.core.security` 优先强拦截，`.gitignore` 的 `!` 否定规则绝不允许放行敏感文件。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class _IgnoreRule:
    negated: bool
    dir_only: bool
    anchored: bool
    has_slash: bool
    regex: re.Pattern[str]


def _glob_to_regex(pattern: str) -> str:
    """将 gitignore 风格通配符转换为不跨 `/` 误匹配的正则片段。"""
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            if i + 1 < n:
                out.append(re.escape(pattern[i + 1]))
                i += 2
                continue
            out.append(re.escape(ch))
            i += 1
            continue
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # 处理 `**/` 与 `/**` 与独立 `**`
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
            continue
        if ch == "?":
            out.append("[^/]")
            i += 1
            continue
        if ch == "[":
            end = pattern.find("]", i + 1)
            if end != -1:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = end + 1
                continue
        out.append(re.escape(ch))
        i += 1
    return "".join(out)


def _compile_rule(raw_line: str) -> _IgnoreRule | None:
    line = raw_line.rstrip("\r\n")
    if not line or line.lstrip().startswith("#"):
        return None
    # 去掉未转义的尾随空格
    while line.endswith(" ") and not line.endswith("\\ "):
        line = line[:-1]
    if not line:
        return None

    negated = False
    if line.startswith("!"):
        negated = True
        line = line[1:]
    elif line.startswith("\\#") or line.startswith("\\!"):
        line = line[1:]

    if not line:
        return None

    dir_only = line.endswith("/")
    if dir_only:
        line = line.rstrip("/")
    if not line:
        return None

    anchored = line.startswith("/")
    if anchored:
        line = line.lstrip("/")
    if not line:
        return None

    has_slash = "/" in line
    body_re = _glob_to_regex(line)

    if anchored or has_slash:
        # 锚定或带斜杠模式：从工作区根路径起匹配自身或其子路径
        pattern_re = re.compile(f"^{body_re}(?:/.*)?$")
    else:
        # 纯文件/目录名模式：任意层级命中该段或落在该段之下即命中
        pattern_re = re.compile(f"^(?:.+/)?{body_re}(?:/.*)?$")

    return _IgnoreRule(
        negated=negated,
        dir_only=dir_only,
        anchored=anchored,
        has_slash=has_slash,
        regex=pattern_re,
    )


class GitIgnoreMatcher:
    """基于工作区根目录 `.gitignore` 与 `.git/info/exclude` 的只读路径过滤器。"""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._rules: list[_IgnoreRule] = []
        self._load_file(self.root / ".git" / "info" / "exclude")
        self._load_file(self.root / ".gitignore")

    def _load_file(self, path: Path) -> None:
        try:
            if not path.is_file():
                return
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        for line in text.splitlines():
            rule = _compile_rule(line)
            if rule is not None:
                self._rules.append(rule)

    @property
    def has_rules(self) -> bool:
        return bool(self._rules)

    def is_ignored(self, rel_posix: str, *, is_dir: bool = False) -> bool:
        """判断相对工作区根的 POSIX 路径是否应被忽略。"""
        if not self._rules:
            return False
        norm = rel_posix.strip().lstrip("./").rstrip("/")
        if not norm or norm == ".":
            return False

        ignored = False
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                # 仅目录规则：若文件自身名命中但不是目录，只有父目录命中时才算忽略；
                # 向上检查所有祖先目录前缀，支持对目录下文件的自动忽略。
                parts = norm.split("/")
                matched = False
                for idx in range(1, len(parts)):
                    prefix = "/".join(parts[:idx])
                    if rule.regex.match(prefix):
                        matched = True
                        break
                if not matched:
                    continue
            else:
                if not rule.regex.match(norm):
                    continue
            ignored = not rule.negated
        return ignored
