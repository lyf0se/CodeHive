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
_NESTED_QUANTIFIER_RE = re.compile(r"\([^()]*[+*?][^()]*\)[+*?{]")
_MAX_REGEX_GRAMMAR_CHARS = 1024
_MAX_REGEX_INPUT_CHARS = 32_768
_MAX_GRAMMAR_TEXT_CHARS = 16_384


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
    if isinstance(updated.get("enum"), list) and None not in updated["enum"]:
        updated["enum"] = [*updated["enum"], None]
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


def _clone_value(val: Any) -> Any:
    if isinstance(val, dict):
        return {k: _clone_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clone_value(item) for item in val]
    return val


def _normalize_schema_node(node: Any, *, depth: int = 0, seen: set[int] | None = None) -> Any:
    if not isinstance(node, dict):
        return _clone_value(node)
    if depth > 32:
        raise ValueError("JSON schema exceeds maximum nesting depth (32)")
    active_seen = seen if seen is not None else set()
    node_id = id(node)
    if node_id in active_seen:
        raise ValueError("cyclic JSON schema is not supported")
    active_seen.add(node_id)
    try:
        out = dict(node)

        for def_key in ("$defs", "definitions"):
            defs = out.get(def_key)
            if isinstance(defs, dict):
                out[def_key] = {
                    k: _normalize_schema_node(v, depth=depth + 1, seen=active_seen)
                    for k, v in defs.items()
                }

        for branch_key in ("anyOf", "oneOf", "allOf"):
            branches = out.get(branch_key)
            if isinstance(branches, list):
                out[branch_key] = [
                    _normalize_schema_node(b, depth=depth + 1, seen=active_seen) for b in branches
                ]

        items = out.get("items")
        if isinstance(items, dict):
            out["items"] = _normalize_schema_node(items, depth=depth + 1, seen=active_seen)
        elif isinstance(items, list):
            out["items"] = [
                _normalize_schema_node(b, depth=depth + 1, seen=active_seen) for b in items
            ]

        prefix_items = out.get("prefixItems")
        if isinstance(prefix_items, list):
            out["prefixItems"] = [
                _normalize_schema_node(b, depth=depth + 1, seen=active_seen) for b in prefix_items
            ]

        orig_additional = out.get("additionalProperties")
        raw_type = out.get("type")
        props = out.get("properties")
        is_object = (
            raw_type == "object"
            or (isinstance(raw_type, list) and "object" in raw_type)
            or isinstance(props, dict)
        )
        if is_object:
            if not isinstance(props, dict) and isinstance(orig_additional, dict):
                out["additionalProperties"] = _normalize_schema_node(
                    orig_additional, depth=depth + 1, seen=active_seen
                )
            else:
                out["additionalProperties"] = False
            if isinstance(props, dict):
                orig_required = set(out.get("required") or [])
                normalized_props: dict[str, Any] = {}
                for key, sub in props.items():
                    norm_sub = _normalize_schema_node(sub, depth=depth + 1, seen=active_seen)
                    if isinstance(norm_sub, dict) and key not in orig_required:
                        norm_sub = _make_nullable(norm_sub)
                    normalized_props[key] = norm_sub
                out["properties"] = normalized_props
                out["required"] = list(normalized_props.keys())
        elif isinstance(orig_additional, dict):
            out["additionalProperties"] = _normalize_schema_node(
                orig_additional, depth=depth + 1, seen=active_seen
            )
        return out
    finally:
        active_seen.discard(node_id)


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


def _canonical_protocol(protocol: str | None) -> str:
    """统一归一化供应商/协议别名（若 protocols 尚未导出别名映射则回退标准归一化）。"""
    import app.ai.protocols as _protocols_mod

    resolver = getattr(
        _protocols_mod, "resolve_native_protocol_alias", _protocols_mod.normalize_protocol
    )
    return resolver(protocol or "openai")


def build_constraint_payload(
    protocol: str,
    constraint: OutputConstraint,
) -> tuple[dict[str, Any], str]:
    """将 ``OutputConstraint`` 翻译为 ``(协议载荷增量, 提示词兜底约束)``。"""
    proto = _canonical_protocol(protocol)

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
        return (
            {},
            f"请严格按以下 regex 语法规则输出，不要输出任何额外说明或前后缀：\n{grammar_text}",
        )
    return (
        {},
        f"请严格按以下 lark 语法规则输出，不要输出任何额外说明或前后缀：\n{grammar_text}",
    )


def extract_json_candidate(raw_text: str) -> str:
    """剥离可选的 ```json ... ``` 围栏并返回干净的 JSON 候选字符串。"""
    text = str(raw_text or "").strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _validate_lark_grammar(text: str, grammar_text: str) -> tuple[bool, str]:
    """解析并校验轻量级 Lark/EBNF 语法规则，禁止对无效或违规输出静默放行。"""
    rules: dict[str, str] = {}
    ignores: list[str] = []
    cur_name: str | None = None
    cur_parts: list[str] = []

    for raw_line in grammar_text.splitlines():
        line = raw_line.split("//", 1)[0].strip()
        if not line:
            continue
        if line.startswith("%ignore"):
            ignores.append(line[len("%ignore") :].strip())
            continue
        if line.startswith("%"):
            continue
        if ":" in line and not line.startswith("|"):
            head, rhs = line.split(":", 1)
            head_name = head.strip().lstrip("?! ")
            if head_name and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", head_name):
                if cur_name is not None:
                    rules[cur_name] = " ".join(cur_parts).strip()
                cur_name = head_name
                cur_parts = [rhs.strip()]
                continue
        if cur_name is not None:
            cur_parts.append(line)
    if cur_name is not None:
        rules[cur_name] = " ".join(cur_parts).strip()

    if not rules:
        return False, "无效的 Lark Grammar 语法：未找到任何产生式规则"

    start_rule = "start" if "start" in rules else next(iter(rules))
    try:
        regex_src = _lark_expr_to_regex(rules[start_rule], rules, depth=0, visiting=set())
        compiled = re.compile(f"^(?:{regex_src})$", re.DOTALL)
    except (ValueError, re.error) as exc:
        return False, f"无效的 Lark Grammar 语法: {exc}"

    candidate = text.strip()
    for ign in ignores:
        if ign in {"WS", "WS_INLINE"} or ign.startswith("/"):
            candidate = re.sub(r"\s+", " ", candidate).strip()
    if compiled.match(candidate) is None:
        return False, "模型输出不满足指定的 Lark Grammar 约束"
    return True, ""


def _lark_split_top(expr: str, sep: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    paren = 0
    quote: str | None = None
    in_regex = False
    escaped = False
    for ch in expr:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and (quote or in_regex):
            buf.append(ch)
            escaped = True
            continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if in_regex:
            buf.append(ch)
            if ch == "/":
                in_regex = False
            continue
        if ch in {'"', "'"}:
            quote = ch
            buf.append(ch)
        elif ch == "/":
            in_regex = True
            buf.append(ch)
        elif ch in "([":
            paren += 1
            buf.append(ch)
        elif ch in ")]" and paren > 0:
            paren -= 1
            buf.append(ch)
        elif ch == sep and paren == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf).strip())
    return [p for p in parts if p]


def _lark_tokenize_seq(seq: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(seq)
    while i < n:
        if seq[i].isspace():
            i += 1
            continue
        ch = seq[i]
        if ch in {'"', "'"}:
            q = ch
            j = i + 1
            while j < n and seq[j] != q:
                if seq[j] == "\\" and j + 1 < n:
                    j += 2
                else:
                    j += 1
            tok = seq[i : j + 1]
            i = j + 1
            if i < n and seq[i] in "*+?":
                tok += seq[i]
                i += 1
            tokens.append(tok)
        elif ch == "/":
            j = i + 1
            while j < n and seq[j] != "/":
                if seq[j] == "\\" and j + 1 < n:
                    j += 2
                else:
                    j += 1
            tok = seq[i : j + 1]
            i = j + 1
            if i < n and seq[i] in "*+?":
                tok += seq[i]
                i += 1
            tokens.append(tok)
        elif ch in "([":
            open_c, close_c = ch, (")" if ch == "(" else "]")
            depth = 1
            j = i + 1
            while j < n and depth > 0:
                if seq[j] == open_c:
                    depth += 1
                elif seq[j] == close_c:
                    depth -= 1
                j += 1
            tok = seq[i:j]
            i = j
            if i < n and seq[i] in "*+?":
                tok += seq[i]
                i += 1
            tokens.append(tok)
        else:
            j = i
            while j < n and not seq[j].isspace() and seq[j] not in "([\"'/":
                j += 1
            tokens.append(seq[i:j])
            i = j
    return tokens


def _lark_expr_to_regex(
    expr: str,
    rules: dict[str, str],
    *,
    depth: int,
    visiting: set[str],
) -> str:
    if depth > 24:
        raise ValueError("Lark 嵌套过深")
    branches = _lark_split_top(expr, "|")
    if len(branches) > 1:
        return (
            "(?:"
            + "|".join(
                _lark_expr_to_regex(b, rules, depth=depth + 1, visiting=visiting) for b in branches
            )
            + ")"
        )

    atoms = _lark_tokenize_seq(expr)
    if not atoms:
        return ""
    builtin_terminals = {
        "SIGNED_NUMBER": r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",
        "NUMBER": r"(?:\d+(?:\.\d*)?|\.\d+)",
        "INT": r"\d+",
        "WORD": r"[A-Za-z]+",
        "CNAME": r"[A-Za-z_][A-Za-z0-9_]*",
        "ESCAPED_STRING": r'"(?:[^"\\]|\\.)*"',
        "WS": r"\s+",
        "WS_INLINE": r"[ \t]+",
        "NEWLINE": r"(?:\r?\n)+",
    }
    compiled_atoms: list[str] = []
    for atom in atoms:
        quant = ""
        core = atom
        if (
            len(core) >= 2
            and core[-1] in "*+?"
            and not core.startswith("/")
            and not core.startswith('"')
        ):
            quant = core[-1]
            core = core[:-1]
        elif (
            len(core) >= 3
            and core[-1] in "*+?"
            and (core.startswith('"') or core.startswith("'") or core.startswith("/"))
        ):
            quant = core[-1]
            core = core[:-1]

        if (core.startswith('"') and core.endswith('"')) or (
            core.startswith("'") and core.endswith("'")
        ):
            inner = (
                core[1:-1].encode("utf-8").decode("unicode_escape") if "\\" in core else core[1:-1]
            )
            sub = re.escape(inner)
        elif core.startswith("/") and core.endswith("/") and len(core) >= 2:
            sub = f"(?:{core[1:-1]})"
        elif core.startswith("(") and core.endswith(")"):
            sub = _lark_expr_to_regex(core[1:-1], rules, depth=depth + 1, visiting=visiting)
        elif core.startswith("[") and core.endswith("]"):
            sub = (
                f"(?:{_lark_expr_to_regex(core[1:-1], rules, depth=depth + 1, visiting=visiting)})?"
            )
        elif core in builtin_terminals:
            sub = f"(?:{builtin_terminals[core]})"
        elif core in rules:
            if core in visiting:
                raise ValueError(f"暂不支持自递归 Lark 规则 '{core}'")
            visiting.add(core)
            try:
                sub = _lark_expr_to_regex(rules[core], rules, depth=depth + 1, visiting=visiting)
            finally:
                visiting.discard(core)
        else:
            raise ValueError(f"未定义的 Lark 符号 '{core}'")
        compiled_atoms.append(f"(?:{sub}){quant}" if quant else sub)
    return r"\s*".join(compiled_atoms)


def _resolve_local_schema_refs(
    node: Any,
    *,
    root_schema: dict[str, Any],
    depth: int = 0,
    visiting: set[str] | None = None,
) -> Any:
    """展开本地 JSON Pointer ``#/$defs/...`` 与 ``#/definitions/...``，便于校验器递归校验。"""
    if depth > 16:
        return node
    if isinstance(node, list):
        return [
            _resolve_local_schema_refs(
                item, root_schema=root_schema, depth=depth + 1, visiting=visiting
            )
            for item in node
        ]
    if not isinstance(node, dict):
        return node

    active_visiting = visiting if visiting is not None else set()
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in active_visiting:
            return {k: v for k, v in node.items() if k != "$ref"}
        target: Any = root_schema
        for seg in ref[2:].split("/"):
            unescaped = seg.replace("~1", "/").replace("~0", "~")
            if isinstance(target, dict) and unescaped in target:
                target = target[unescaped]
            else:
                target = None
                break
        if isinstance(target, dict):
            active_visiting.add(ref)
            try:
                merged = dict(target)
                for k, v in node.items():
                    if k != "$ref":
                        merged[k] = v
                return _resolve_local_schema_refs(
                    merged, root_schema=root_schema, depth=depth + 1, visiting=active_visiting
                )
            finally:
                active_visiting.discard(ref)

    return {
        k: _resolve_local_schema_refs(
            v, root_schema=root_schema, depth=depth + 1, visiting=active_visiting
        )
        for k, v in node.items()
    }


def _check_json_value_against_schema(value: Any, schema: dict[str, Any]) -> tuple[bool, Any, str]:
    """根据顶层及嵌套类型检查解析后的 JSON 值，支持非 object 顶层类型。"""
    if isinstance(value, dict):
        from app.agent.tools.schema_validation import validate_arguments

        res = validate_arguments(schema, value)
        if not res.ok:
            summary = "; ".join(f"{issue.path}: {issue.message}" for issue in res.issues[:5])
            return False, value, f"结构化输出 Schema 校验失败: {summary}"
        return True, res.arguments, ""

    declared_type = schema.get("type")
    type_map = {
        "string": (str,),
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "array": (list,),
        "null": (type(None),),
        "object": (dict,),
    }
    allowed = (
        declared_type
        if isinstance(declared_type, list)
        else ([declared_type] if isinstance(declared_type, str) else [])
    )
    if allowed:
        ok_type = False
        for tname in allowed:
            py_types = type_map.get(str(tname))
            if py_types is None:
                continue
            if tname == "integer" and isinstance(value, bool):
                continue
            if tname == "number" and isinstance(value, bool):
                continue
            if isinstance(value, py_types):
                ok_type = True
                break
        if not ok_type:
            return False, None, f"期望 JSON 类型 {allowed}，实际收到 {type(value).__name__}"
        if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
            return False, None, f"值 {value!r} 不在允许枚举集合内"
        if isinstance(value, list) and isinstance(schema.get("items"), dict):
            item_schema = schema["items"]
            out_items: list[Any] = []
            for idx, item in enumerate(value):
                ok_item, parsed_item, err = _check_json_value_against_schema(item, item_schema)
                if not ok_item:
                    return False, None, f"第 {idx} 项校验失败: {err}"
                out_items.append(parsed_item)
            return True, out_items, ""
        return True, value, ""
    return False, None, f"期望 JSON 对象（object），实际收到 {type(value).__name__}"


def validate_constrained_output(
    raw_text: str,
    constraint: OutputConstraint,
) -> tuple[bool, Any, str]:
    """按约束声明校验模型输出；返回 ``(是否合法, 解析值, 错误摘要)``。"""
    if constraint.mode == "grammar":
        text = str(raw_text or "")
        if not text.strip():
            return False, None, "模型返回空响应，无法满足 grammar 约束"
        grammar_text = constraint.grammar.strip()
        if len(grammar_text) > _MAX_GRAMMAR_TEXT_CHARS:
            return False, None, "Grammar 定义超出长度上限"
        if constraint.grammar_syntax == "regex" and grammar_text:
            if len(grammar_text) > _MAX_REGEX_GRAMMAR_CHARS or _NESTED_QUANTIFIER_RE.search(
                grammar_text
            ):
                return False, None, "正则 Grammar 存在潜在回溯风险或超出长度限制"
            candidate_text = text.strip()
            if len(candidate_text) > _MAX_REGEX_INPUT_CHARS:
                return False, None, "输出文本超出正则 Grammar 校验长度上限"
            try:
                pattern = re.compile(grammar_text, re.DOTALL)
            except re.error as exc:
                return False, None, f"无效的正则 Grammar 表达式: {exc}"
            if pattern.fullmatch(candidate_text) is None:
                return False, None, "模型输出不匹配指定的正则 Grammar 约束"
        elif constraint.grammar_syntax == "lark" and grammar_text:
            if len(text.strip()) > _MAX_REGEX_INPUT_CHARS:
                return False, None, "输出文本超出 Lark Grammar 校验长度上限"
            ok_lark, err_lark = _validate_lark_grammar(text, grammar_text)
            if not ok_lark:
                return False, None, err_lark
        return True, text, ""

    candidate = extract_json_candidate(raw_text)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        return False, None, f"模型输出不是合法 JSON: {exc.msg}"

    if constraint.mode == "json_schema" and isinstance(constraint.schema, dict):
        resolved_schema = _resolve_local_schema_refs(
            constraint.schema, root_schema=constraint.schema
        )
        return _check_json_value_against_schema(parsed, resolved_schema)

    if not isinstance(parsed, dict):
        return False, None, f"期望 JSON 对象（object），实际收到 {type(parsed).__name__}"

    return True, parsed, ""
