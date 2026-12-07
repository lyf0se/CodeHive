"""约束采样与结构化输出协议适配（#24）：Strict JSON Schema / JSON Object / Grammar。

职责：
1. 递归规范化 Strict JSON Schema（补全 ``additionalProperties: false``、``required`` 与可选字段 ``null`` 联合类型）；
2. 按目标 wire 协议（``openai`` / ``responses`` / ``anthropic``）翻译约束载荷与系统提示兜底约束；
3. 对非流式网关返回的文本执行 JSON / Schema / 正则 Grammar 运行时校验，失败时给出明确字段诊断。
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

ConstraintMode = Literal["json_object", "json_schema", "grammar"]
GrammarSyntax = Literal["lark", "regex"]

_SCHEMA_NAME_RE = re.compile(r"[^A-Za-z0-9_-]")
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class OutputConstraint:
    """统一的结构化输出 / 约束采样声明。"""

    mode: ConstraintMode
    schema: dict[str, Any] | None = None
    name: str = "response"
    strict: bool = True
    description: str = ""
    grammar: str = ""
    grammar_syntax: GrammarSyntax = "lark"


def _allows_null_schema(prop: dict[str, Any]) -> bool:
    raw_type = prop.get("type")
    if raw_type == "null":
        return True
    if isinstance(raw_type, list) and "null" in raw_type:
        return True
    for key in ("anyOf", "oneOf"):
        branches = prop.get(key)
        if isinstance(branches, list) and any(
            isinstance(item, dict) and item.get("type") == "null" for item in branches
        ):
            return True
    return False


def _make_nullable(prop: dict[str, Any]) -> dict[str, Any]:
    if _allows_null_schema(prop):
        return prop
    updated = dict(prop)
    raw_type = updated.get("type")
    if isinstance(raw_type, str) and raw_type:
        updated["type"] = [raw_type, "null"]
    elif isinstance(raw_type, list):
        if "null" not in raw_type:
            updated["type"] = [*raw_type, "null"]
    elif isinstance(updated.get("anyOf"), list):
        updated["anyOf"] = [*updated["anyOf"], {"type": "null"}]
    elif isinstance(updated.get("oneOf"), list):
        updated["oneOf"] = [*updated["oneOf"], {"type": "null"}]
    else:
        updated = {"anyOf": [updated, {"type": "null"}]}
    return updated


def _normalize_schema_node(node: Any, *, depth: int = 0) -> Any:
    if depth > 32 or not isinstance(node, dict):
        return copy.deepcopy(node)
    out = copy.deepcopy(node)

    for def_key in ("$defs", "definitions"):
        defs = out.get(def_key)
        if isinstance(defs, dict):
            out[def_key] = {
                k: _normalize_schema_node(v, depth=depth + 1) for k, v in defs.items()
            }

    for branch_key in ("anyOf", "oneOf", "allOf"):
        branches = out.get(branch_key)
        if isinstance(branches, list):
            out[branch_key] = [_normalize_schema_node(b, depth=depth + 1) for b in branches]

    items = out.get("items")
    if isinstance(items, dict):
        out["items"] = _normalize_schema_node(items, depth=depth + 1)
    elif isinstance(items, list):
        out["items"] = [_normalize_schema_node(b, depth=depth + 1) for b in items]

    prefix_items = out.get("prefixItems")
    if isinstance(prefix_items, list):
        out["prefixItems"] = [_normalize_schema_node(b, depth=depth + 1) for b in prefix_items]

    raw_type = out.get("type")
    is_object = (
        raw_type == "object"
        or (isinstance(raw_type, list) and "object" in raw_type)
        or isinstance(out.get("properties"), dict)
    )
    if is_object:
        out["additionalProperties"] = False
        props = out.get("properties")
        if isinstance(props, dict):
            orig_required = set(out.get("required") or [])
            normalized_props: dict[str, Any] = {}
            for key, sub in props.items():
                norm_sub = _normalize_schema_node(sub, depth=depth + 1)
                if isinstance(norm_sub, dict) and key not in orig_required:
                    norm_sub = _make_nullable(norm_sub)
                normalized_props[key] = norm_sub
            out["properties"] = normalized_props
            out["required"] = list(normalized_props.keys())

    additional = out.get("additionalProperties")
    if isinstance(additional, dict):
        out["additionalProperties"] = _normalize_schema_node(additional, depth=depth + 1)
    return out


def normalize_strict_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """把任意 JSON Schema 规范化为 OpenAI / Anthropic Strict Mode 兼容格式。

    - 所有 object 节点强制补充 ``additionalProperties: false``；
    - 所有 ``properties`` 字段加入 ``required``，原非必填字段升级为允许 ``null``；
    - 递归处理嵌套对象、数组 ``items``、联合分支与 ``$defs``/``definitions``。
    """
    return _normalize_schema_node(schema, depth=0)


def _safe_schema_name(raw_name: str) -> str:
    cleaned = _SCHEMA_NAME_RE.sub("_", str(raw_name or "").strip())[:64].strip("_")
    return cleaned or "response"


def build_constraint_payload(
    protocol: str,
    constraint: OutputConstraint,
) -> tuple[dict[str, Any], str]:
    """将 ``OutputConstraint`` 翻译为 ``(协议载荷增量, 提示词兜底约束)``。"""
    proto = (protocol or "openai").strip().lower()

    if constraint.mode == "json_object":
        if proto == "responses":
            return {"text": {"format": {"type": "json_object"}}}, ""
        if proto in {"gemini", "vertex"}:
            return {"generationConfig": {"responseMimeType": "application/json"}}, ""
        if proto == "bedrock":
            return {}, "请严格仅输出一个合法的 JSON 对象，禁止输出 Markdown 代码围栏或额外说明。"
        if proto == "anthropic":
            return {}, "请严格仅输出一个合法的 JSON 对象，禁止输出 Markdown 代码围栏或额外说明。"
        return {"response_format": {"type": "json_object"}}, ""

    if constraint.mode == "json_schema":
        base_schema = dict(constraint.schema or {"type": "object", "properties": {}})
        schema_body = (
            normalize_strict_json_schema(base_schema)
            if constraint.strict
            else copy.deepcopy(base_schema)
        )
        schema_name = _safe_schema_name(constraint.name)
        if proto == "responses":
            fmt: dict[str, Any] = {
                "type": "json_schema",
                "name": schema_name,
                "strict": bool(constraint.strict),
                "schema": schema_body,
            }
            if constraint.description.strip():
                fmt["description"] = constraint.description.strip()
            return {"text": {"format": fmt}}, ""
        if proto in {"gemini", "vertex"}:
            from app.ai.native_protocols import clean_schema_for_gemini

            return {
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "responseSchema": clean_schema_for_gemini(schema_body),
                }
            }, ""
        if proto == "bedrock":
            schema_preview = json.dumps(schema_body, ensure_ascii=False)
            return {}, (
                "请严格仅输出满足以下 JSON Schema 的单个 JSON 对象，禁止输出代码围栏或额外文本：\n"
                f"{schema_preview}"
            )
        if proto == "anthropic":
            return {
                "output_config": {
                    "format": {
                        "type": "json_schema",
                        "schema": schema_body,
                    }
                }
            }, ""
        json_schema_spec: dict[str, Any] = {
            "name": schema_name,
            "strict": bool(constraint.strict),
            "schema": schema_body,
        }
        if constraint.description.strip():
            json_schema_spec["description"] = constraint.description.strip()
        return {
            "response_format": {
                "type": "json_schema",
                "json_schema": json_schema_spec,
            }
        }, ""

    # mode == "grammar"
    grammar_text = constraint.grammar.strip()
    if not grammar_text:
        return {}, ""
    syntax = "regex" if constraint.grammar_syntax == "regex" else "lark"
    if proto == "responses":
        return {
            "text": {
                "format": {
                    "type": "grammar",
                    "syntax": syntax,
                    "definition": grammar_text,
                }
            }
        }, ""
    if proto in {"anthropic", "bedrock"}:
        return (
            {},
            f"请严格按以下 {syntax} 语法规则输出，不要输出任何额外说明或前后缀：\n{grammar_text}",
        )
    if proto in {"gemini", "vertex"}:
        return (
            {},
            f"请严格按以下 {syntax} 语法规则输出，不要输出任何额外说明或前后缀：\n{grammar_text}",
        )
    if syntax == "regex":
        return {"grammar": grammar_text, "guided_regex": grammar_text}, ""
    return {"grammar": grammar_text}, ""


def extract_json_candidate(raw_text: str) -> str:
    """剥离可选的 ```json ... ``` 围栏并返回干净的 JSON 候选字符串。"""
    text = str(raw_text or "").strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def validate_constrained_output(
    raw_text: str,
    constraint: OutputConstraint,
) -> tuple[bool, Any, str]:
    """按约束声明校验模型输出；返回 ``(是否合法, 解析值, 错误摘要)``。"""
    if constraint.mode == "grammar":
        text = str(raw_text or "")
        if not text.strip():
            return False, None, "模型返回空响应，无法满足 grammar 约束"
        if constraint.grammar_syntax == "regex" and constraint.grammar.strip():
            try:
                pattern = re.compile(constraint.grammar, re.DOTALL)
            except re.error as exc:
                return False, None, f"无效的正则 Grammar 表达式: {exc}"
            if pattern.fullmatch(text.strip()) is None:
                return False, None, "模型输出不匹配指定的正则 Grammar 约束"
        return True, text, ""

    candidate = extract_json_candidate(raw_text)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        return False, None, f"模型输出不是合法 JSON: {exc.msg}"

    if not isinstance(parsed, dict):
        return False, None, f"期望 JSON 对象（object），实际收到 {type(parsed).__name__}"

    if constraint.mode == "json_schema" and isinstance(constraint.schema, dict):
        from app.agent.tools.schema_validation import validate_arguments

        res = validate_arguments(constraint.schema, parsed)
        if not res.ok:
            summary = "; ".join(f"{issue.path}: {issue.message}" for issue in res.issues[:5])
            return False, parsed, f"结构化输出 Schema 校验失败: {summary}"
        return True, res.arguments, ""

    return True, parsed, ""
