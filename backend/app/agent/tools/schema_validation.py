"""工具参数 JSON Schema 校验与类型强转。

模型经常把数字写成字符串、把单值当作数组、给可选字段塞 ``null``。本模块在工具
执行前做一次宽松校验：先按 Schema 强转，再校验结构与枚举；失败时返回带字段路径
的可读错误，由循环层作为 ``is_error`` 的 tool_result 回传模型自纠。

只覆盖 Coding Agent 工具 Schema 的常用关键字（type / properties / required /
items / enum / const / anyOf / oneOf / allOf / additionalProperties）；未知关键字
一律忽略，避免 MCP 动态 Schema 因不支持某关键字而误拒合法参数。
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

_MISSING = object()
_CACHE_LIMIT = 256
_SCHEMA_CACHE: dict[int, tuple[dict[str, Any], "CompiledSchema"]] = {}


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """单个字段级校验错误。"""

    path: str
    message: str
    expected: str = ""
    received: str = ""

    def to_dict(self) -> dict[str, str]:
        payload = {"path": self.path, "message": self.message}
        if self.expected:
            payload["expected"] = self.expected
        if self.received:
            payload["received"] = self.received
        return payload


@dataclass(slots=True)
class ValidationResult:
    """校验结果：``arguments`` 为强转后的参数副本，``issues`` 为空表示通过。"""

    arguments: dict[str, Any]
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


@dataclass(frozen=True, slots=True)
class CompiledSchema:
    """Schema 的预编译视图（缓存后复用，避免每次调用重复解析）。"""

    types: tuple[str, ...] = ()
    properties: dict[str, "CompiledSchema"] = field(default_factory=dict)
    required: frozenset[str] = frozenset()
    items: "CompiledSchema | None" = None
    tuple_items: tuple["CompiledSchema", ...] = ()
    additional: bool | "CompiledSchema" = True
    enum: tuple[Any, ...] | None = None
    has_const: bool = False
    const: Any = None
    any_of: tuple["CompiledSchema", ...] = ()
    one_of: tuple["CompiledSchema", ...] = ()
    all_of: tuple["CompiledSchema", ...] = ()


def compile_schema(schema: dict[str, Any]) -> CompiledSchema:
    """编译并缓存工具参数 Schema；同一 dict 对象重复调用直接命中缓存。"""
    key = id(schema)
    cached = _SCHEMA_CACHE.get(key)
    if cached is not None and cached[0] is schema:
        return cached[1]
    node = _compile_node(schema)
    if len(_SCHEMA_CACHE) >= _CACHE_LIMIT:
        _SCHEMA_CACHE.clear()
    _SCHEMA_CACHE[key] = (schema, node)
    return node


def _compile_node(schema: Any, depth: int = 0) -> CompiledSchema:
    if depth > 32 or not isinstance(schema, dict):
        return CompiledSchema()
    raw_types = schema.get("type")
    if isinstance(raw_types, str):
        types = (raw_types,)
    elif isinstance(raw_types, list):
        types = tuple(str(item) for item in raw_types if isinstance(item, str))
    else:
        types = ()

    raw_properties = schema.get("properties")
    properties = (
        {str(name): _compile_node(prop, depth + 1) for name, prop in raw_properties.items()}
        if isinstance(raw_properties, dict)
        else {}
    )
    raw_required = schema.get("required")
    required = (
        frozenset(str(item) for item in raw_required)
        if isinstance(raw_required, list)
        else frozenset()
    )

    raw_items = schema.get("items")
    items: CompiledSchema | None = None
    tuple_items: tuple[CompiledSchema, ...] = ()
    if isinstance(raw_items, list):
        tuple_items = tuple(_compile_node(item, depth + 1) for item in raw_items)
    elif isinstance(raw_items, dict):
        items = _compile_node(raw_items, depth + 1)

    raw_additional = schema.get("additionalProperties")
    additional: bool | CompiledSchema = True
    if isinstance(raw_additional, bool):
        additional = raw_additional
    elif isinstance(raw_additional, dict):
        additional = _compile_node(raw_additional, depth + 1)

    raw_enum = schema.get("enum")
    enum = tuple(raw_enum) if isinstance(raw_enum, list) else None

    def _branches(keyword: str) -> tuple[CompiledSchema, ...]:
        value = schema.get(keyword)
        return (
            tuple(_compile_node(item, depth + 1) for item in value)
            if isinstance(value, list)
            else ()
        )

    return CompiledSchema(
        types=types,
        properties=properties,
        required=required,
        items=items,
        tuple_items=tuple_items,
        additional=additional,
        enum=enum,
        has_const="const" in schema,
        const=schema.get("const"),
        any_of=_branches("anyOf"),
        one_of=_branches("oneOf"),
        all_of=_branches("allOf"),
    )


def validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> ValidationResult:
    """校验并强转一次工具调用参数。"""
    if not isinstance(arguments, dict):
        issue = ValidationIssue(
            path="root",
            message=f"工具参数必须是 JSON 对象，实际收到 {_type_name(arguments)}",
            expected="object",
            received=_preview(arguments),
        )
        return ValidationResult({}, [issue])
    issues: list[ValidationIssue] = []
    value = _validate(arguments, compile_schema(schema), "", issues)
    return ValidationResult(value if isinstance(value, dict) else arguments, issues)


def format_validation_errors(
    tool_name: str,
    issues: list[ValidationIssue],
    arguments: dict[str, Any],
) -> str:
    """生成模型可读的校验失败消息（含字段路径与收到的参数）。"""
    lines = [f'Validation failed for tool "{tool_name}":']
    for issue in issues[:20]:
        lines.append(f"  - {issue.path}: {issue.message}")
    if len(issues) > 20:
        lines.append(f"  - ... 另有 {len(issues) - 20} 项错误")
    lines.append("")
    lines.append("Received arguments:")
    try:
        rendered = json.dumps(arguments, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        rendered = repr(arguments)
    lines.append(rendered[:2000])
    return "\n".join(lines)


def _validate(
    value: Any,
    node: CompiledSchema,
    path: str,
    issues: list[ValidationIssue],
    *,
    coerce: bool = True,
) -> Any:
    if node.has_const:
        if not _same(value, node.const):
            issues.append(
                _issue(
                    path,
                    "取值必须等于常量",
                    expected=_preview(node.const),
                    received=_preview(value),
                )
            )
            return value
    if node.enum is not None:
        if coerce:
            coerced = _coerce_enum(value, node.enum)
        else:
            coerced = next((member for member in node.enum if _same(value, member)), _MISSING)
        if coerced is _MISSING:
            issues.append(
                _issue(
                    path,
                    "取值不在允许的枚举范围内",
                    expected=_preview(list(node.enum)),
                    received=_preview(value),
                )
            )
            return value
        value = coerced

    for branch in node.all_of:
        value = _validate(value, branch, path, issues, coerce=coerce)
    if node.any_of:
        matched = _first_matching_branch(value, node.any_of, path, coerce=coerce)
        if matched is _MISSING:
            issues.append(
                _issue(
                    path,
                    "不匹配任何允许的参数结构",
                    expected="anyOf",
                    received=_preview(value),
                )
            )
            return value
        value = matched
    if node.one_of:
        matches = _matching_branches(value, node.one_of, path, coerce=coerce)
        if len(matches) != 1:
            issues.append(
                _issue(
                    path,
                    f"oneOf 必须恰好匹配一个分支，实际匹配 {len(matches)} 个",
                    expected="oneOf",
                    received=_preview(value),
                )
            )
            return value
        value = matches[0]

    if node.types:
        for type_name in node.types:
            if _matches_type(value, type_name):
                return _validate_typed(value, type_name, node, path, issues, coerce=coerce)
        if coerce:
            for type_name in node.types:
                coerced = _coerce_type(value, type_name)
                if coerced is not _MISSING:
                    return _validate_typed(coerced, type_name, node, path, issues, coerce=coerce)
        expected = " | ".join(node.types)
        issues.append(
            _issue(
                path,
                f"期望类型 {expected}，实际收到 {_type_name(value)}",
                expected=expected,
                received=_preview(value),
            )
        )
        return value

    # 允许省略 type 的宽松 Schema（如 run_tests.command）：按声明的结构推断。
    if node.properties or node.required:
        return _validate_object(value, node, path, issues, coerce=coerce)
    if node.items is not None or node.tuple_items:
        return _validate_array(value, node, path, issues, coerce=coerce)
    return value


def _validate_typed(
    value: Any,
    type_name: str,
    node: CompiledSchema,
    path: str,
    issues: list[ValidationIssue],
    *,
    coerce: bool = True,
) -> Any:
    if type_name == "object":
        return _validate_object(value, node, path, issues, coerce=coerce)
    if type_name == "array":
        return _validate_array(value, node, path, issues, coerce=coerce)
    return value


def _validate_object(
    value: Any,
    node: CompiledSchema,
    path: str,
    issues: list[ValidationIssue],
    *,
    coerce: bool = True,
) -> Any:
    if not isinstance(value, dict):
        issues.append(
            _issue(
                path,
                f"期望 object，实际收到 {_type_name(value)}",
                expected="object",
                received=_preview(value),
            )
        )
        return value
    result = dict(value)
    for key in sorted(node.required):
        if key not in result:
            issues.append(_issue(_child(path, key), "缺少必填字段", expected="present"))
    for key, prop in node.properties.items():
        if key not in result:
            continue
        raw = result[key]
        if raw is None and key not in node.required and not _allows_null(prop):
            # 可选字段传 null 等价于未提供。
            result.pop(key, None)
            continue
        result[key] = _validate(raw, prop, _child(path, key), issues, coerce=coerce)
    for key in list(result.keys()):
        if key in node.properties:
            continue
        if node.additional is False:
            issues.append(
                _issue(_child(path, key), "不允许的额外字段", received=_preview(result[key]))
            )
        elif isinstance(node.additional, CompiledSchema):
            result[key] = _validate(
                result[key], node.additional, _child(path, key), issues, coerce=coerce
            )
    return result


def _validate_array(
    value: Any,
    node: CompiledSchema,
    path: str,
    issues: list[ValidationIssue],
    *,
    coerce: bool = True,
) -> Any:
    if not isinstance(value, list):
        if value is None or not coerce:
            # null 不得包装成 [None]；精确匹配阶段同样不做单值包装。
            issues.append(
                _issue(
                    path,
                    f"期望 array，实际收到 {_type_name(value)}",
                    expected="array",
                    received=_preview(value),
                )
            )
            return value
        # 先复用 _coerce_type 的安全解析：JSON 数组串（如 '["a.py", "b.py"]'）
        # 应还原为多元素列表，而不是整体被包成单元素数组（S1-R4）。
        coerced = _coerce_type(value, "array")
        if coerced is not _MISSING:
            value = coerced
        else:
            # 单值自动包装成单元素数组是模型高频错误，兜底强转。
            value = [value]
    result: list[Any] = []
    for index, item in enumerate(value):
        item_node = node.tuple_items[index] if index < len(node.tuple_items) else node.items
        if item_node is None:
            result.append(item)
        else:
            result.append(
                _validate(item, item_node, _child(path, str(index)), issues, coerce=coerce)
            )
    return result


def _matching_branches(
    value: Any,
    branches: tuple[CompiledSchema, ...],
    path: str,
    *,
    coerce: bool = True,
) -> list[Any]:
    """两阶段匹配：先在禁止强转下精确匹配，全部落空才退回强转结果。

    精确阶段可避免 ``oneOf: [string, integer]`` 收到 ``"123"`` 时两个分支同时
    命中而被误拒，也避免 ``anyOf: [array, string]`` 把合法字符串强转成数组。
    """
    exact: list[Any] = []
    for branch in branches:
        scratch: list[ValidationIssue] = []
        candidate = _validate(copy.deepcopy(value), branch, path, scratch, coerce=False)
        if not scratch:
            exact.append(candidate)
    if exact or not coerce:
        return exact
    matches: list[Any] = []
    for branch in branches:
        scratch = []
        candidate = _validate(copy.deepcopy(value), branch, path, scratch)
        if not scratch:
            matches.append(candidate)
    return matches


def _first_matching_branch(
    value: Any,
    branches: tuple[CompiledSchema, ...],
    path: str,
    *,
    coerce: bool = True,
) -> Any:
    matches = _matching_branches(value, branches, path, coerce=coerce)
    return matches[0] if matches else _MISSING


def _allows_null(node: CompiledSchema) -> bool:
    if "null" in node.types:
        return True
    if node.enum is not None and any(item is None for item in node.enum):
        return True
    if node.has_const and node.const is None:
        return True
    return any(_allows_null(branch) for branch in (*node.any_of, *node.one_of))


def _coerce_enum(value: Any, members: tuple[Any, ...]) -> Any:
    for member in members:
        if _same(value, member):
            return member
    for member in members:
        if isinstance(member, bool):
            member_type = "boolean"
        elif isinstance(member, int):
            member_type = "integer"
        elif isinstance(member, float):
            member_type = "number"
        elif isinstance(member, str):
            member_type = "string"
        else:
            continue
        candidate = _coerce_type(value, member_type)
        if candidate is not _MISSING and _same(candidate, member):
            return member
    return _MISSING


def _coerce_type(value: Any, type_name: str) -> Any:
    if type_name == "string":
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        return value if isinstance(value, str) else _MISSING
    if type_name == "integer":
        # bool 是 int 的子类：绝不允许 True/False 静默变成 1/0 绕过数值范围校验。
        if isinstance(value, bool):
            return _MISSING
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value) if value.is_integer() else _MISSING
        if isinstance(value, str):
            text = value.strip()
            if re.fullmatch(r"[+-]?\d+", text):
                return int(text)
            try:
                number = float(text)
            except ValueError:
                return _MISSING
            return int(number) if number.is_integer() else _MISSING
        return _MISSING
    if type_name == "number":
        if isinstance(value, bool):
            return _MISSING
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else _MISSING
        if isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                return _MISSING
            return number if math.isfinite(number) else _MISSING
        return _MISSING
    if type_name == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            if value == 1:
                return True
            if value == 0:
                return False
            return _MISSING
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1"}:
                return True
            if lowered in {"false", "0"}:
                return False
        return _MISSING
    if type_name == "array":
        if value is None:
            # null 不是可包装的“单值”：避免变成 [None] 骗过 array 校验。
            return _MISSING
        if isinstance(value, list):
            return value
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                try:
                    parsed = json.loads(text)
                except (TypeError, ValueError):
                    parsed = _MISSING
                if isinstance(parsed, list):
                    return parsed
        return [value]
    if type_name == "object":
        return value if isinstance(value, dict) else _MISSING
    if type_name == "null":
        return None if value is None else _MISSING
    return value


def _matches_type(value: Any, type_name: str) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and value.is_integer()
        )
    if type_name == "number":
        if isinstance(value, bool):
            return False
        # int 直接接受，绝不调用 float()：超大整数（如 10**400）会在 float()
        # 处抛 OverflowError；只有 float 才需要 isfinite 排除 NaN/Inf（S1-R4）。
        if isinstance(value, int):
            return True
        return isinstance(value, float) and math.isfinite(value)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "null":
        return value is None
    return True


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    return left == right


def _child(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _issue(
    path: str,
    message: str,
    *,
    expected: str = "",
    received: str = "",
) -> ValidationIssue:
    return ValidationIssue(
        path=path or "root",
        message=message,
        expected=expected,
        received=received,
    )


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _preview(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = repr(value)
    return text[:160]
