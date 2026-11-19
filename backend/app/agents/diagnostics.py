"""毫秒级代码静态诊断（Linter / AST in the loop）。

在模型编辑文件后立即自动执行，检测新增代码的语法错误、缩进错误与未闭合结构，
直接将错误反馈回流至工具输出，引导模型在同一轮次自动修复，无需等待耗时的完整测试。
"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def check_file_diagnostics(path: Path | str, content: str) -> list[dict[str, Any]]:
    """对给定文件内容执行快速静态语法诊断。
    
    返回诊断项列表，每一项包含 line, col, severity, message, source。
    执行过程绝不外抛异常。
    """
    path_obj = Path(path)
    suffix = path_obj.suffix.lower()
    diagnostics: list[dict[str, Any]] = []

    if suffix == ".py":
        try:
            ast.parse(content, filename=path_obj.as_posix())
        except SyntaxError as exc:
            diagnostics.append(
                {
                    "line": exc.lineno or 1,
                    "col": exc.offset or 1,
                    "severity": "error",
                    "message": f"SyntaxError: {exc.msg}",
                    "source": "ast",
                    "text": (exc.text or "").strip(),
                }
            )
        except Exception as exc:  # noqa: BLE001
            diagnostics.append(
                {
                    "line": 1,
                    "col": 1,
                    "severity": "error",
                    "message": f"ParseError: {type(exc).__name__}: {exc}",
                    "source": "ast",
                }
            )

    elif suffix == ".json":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            diagnostics.append(
                {
                    "line": exc.lineno,
                    "col": exc.colno,
                    "severity": "error",
                    "message": f"JSONDecodeError: {exc.msg}",
                    "source": "json",
                }
            )

    return diagnostics
