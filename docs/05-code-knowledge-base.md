# 05 代码知识库设计

> 版本：v0.1 · 2026-10-28
> 上游：02 / 03 · 下游：06 / 09

## 1. 目标与非目标

### 目标

1. 把 Python / Java 仓库解析成**可检索的结构化知识**：文件、符号、chunk、关系。
2. 支持**带位置引用**的检索：每个结果都能落到 `file:line`。
3. 支持**混合检索**：向量 + 关键词 + 符号 + 图扩展。
4. 支持**快照式索引**：查询只读活动快照，实验可复现。
5. 为多智能体提供稳定的上下文包，而不是把整个仓库塞进 prompt。

### 非目标

- 不做完整类型求解（Java 泛型、Spring 代理、反射、动态调用不保证解析）。
- 不做跨语言调用图。
- 不做在线 IDE 级别的语义补全。
- 不做代码克隆检测、漏洞扫描。

## 2. 总体管道

```text
scan files
  → filter (ignore / binary / size / secret)
  → language detect
  → parse (tree-sitter)
  → extract symbols / imports / calls / inheritance
  → chunk (function / method / class header / module header)
  → resolve relations (name → symbol)
  → embed (content_hash 去重)
  → persist (snapshot)
```

## 3. 文件扫描

### 3.1 忽略目录

```text
.git, .svn, .hg
node_modules, vendor, third_party
.venv, venv, env, __pycache__, .pytest_cache, .mypy_cache
target, build, dist, out, bin, obj
.idea, .vscode, .gradle
coverage, .next, .nuxt
```

### 3.2 忽略文件

```text
*.min.js, *.map, *.lock, package-lock.json, pnpm-lock.yaml, yarn.lock
*.class, *.jar, *.war, *.exe, *.dll, *.so, *.dylib
*.png, *.jpg, *.jpeg, *.gif, *.svg, *.ico, *.pdf, *.zip, *.tar, *.gz
*.pem, *.key, *.p12, *.jks, id_rsa*, .env*, *.secret
```

### 3.3 大小与二进制

- 单文件 > 1MB：跳过，`skip_reason=too_large`。
- 前 8KB 含 NUL 字节：视为二进制，`skip_reason=binary`。
- 总文件数 > 50,000：拒绝索引，提示缩小范围。

### 3.4 密钥过滤

索引前用正则扫描：

```text
AKIA[0-9A-Z]{16}
sk-[A-Za-z0-9]{20,}
ghp_[A-Za-z0-9]{36}
-----BEGIN (RSA|EC|OPENSSH) PRIVATE KEY-----
```

命中则跳过整个文件，`skip_reason=secret`，并在索引统计中计数。**不要把命中内容写入日志。**

## 4. 语言插件

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

@dataclass
class LanguageInfo:
    id: str
    display_name: str
    extensions: set[str]
    manifest_files: set[str]

@dataclass
class ParseResult:
    language: str
    symbols: list[SymbolDraft]
    imports: list[ImportDraft]
    calls: list[CallDraft]
    inheritance: list[InheritanceDraft]

class LanguagePlugin(Protocol):
    info: LanguageInfo

    def detect(self, root: Path) -> bool: ...
    def parse(self, path: Path, source: bytes) -> ParseResult: ...
    def chunk(self, parsed: ParseResult, source: str) -> list[ChunkDraft]: ...
    def test_command(self, root: Path) -> list[str] | None: ...
    def sandbox_image(self) -> str: ...
```

注册表：

```python
PLUGINS = {
    "python": PythonPlugin(),
    "java": JavaPlugin(),
}
```

新增语言只需实现接口并注册；索引管道、存储、检索不需要改。

## 5. Python 解析

### 5.1 节点映射

| Python 语法 | 符号 / 关系 |
|---|---|
| `module` | `module` 符号（每个文件一个） |
| `class_definition` | `class` |
| `function_definition`（模块级） | `function` |
| `function_definition`（类内） | `method` |
| `decorated_definition` | 装饰器写入 metadata |
| `import_statement` | `imports` |
| `import_from_statement` | `imports` |
| `call` | `calls` |
| `class_definition.superclasses` | `extends` |

### 5.2 抽取规则

- `qualified_name`：`<module.path>.<Class>.<function>`，例如 `app.auth.service.AuthService.login`。
- `signature`：函数名 + 参数列表 + 返回注解。
- `docstring`：函数 / 类 body 第一条字符串表达式。
- 调用目标：
  - `foo()` → `foo`
  - `self.foo()` → `foo`，scope hint = 当前类
  - `obj.foo()` → `foo`，scope hint = `obj`（无法确定类型时保持 UNRESOLVED）
  - `module.foo()` → `foo`，scope hint = `module`
- 装饰器：`@router.get("/login")` 写入 metadata，可作为 API 线索。

### 5.3 已知限制

- 动态导入、`getattr`、反射、元类无法解析。
- 类型推断不做；`obj.foo()` 只记录名字。
- 同名函数多时标记 `AMBIGUOUS`，不猜。

## 6. Java 解析

### 6.1 节点映射

| Java 语法 | 符号 / 关系 |
|---|---|
| `program` | `module` 符号 |
| `package_declaration` | `package` 符号 |
| `class_declaration` | `class` |
| `interface_declaration` | `interface` |
| `enum_declaration` | `enum` |
| `method_declaration` | `method` |
| `constructor_declaration` | `constructor` |
| `field_declaration` | `field` |
| `import_declaration` | `imports` |
| `method_invocation` | `calls` |
| `object_creation_expression` | `calls`（构造） |
| `superclass` | `extends` |
| `super_interfaces` | `implements` |
| `marker_annotation` / `annotation` | metadata |

### 6.2 抽取规则

- `qualified_name`：`<package>.<Class>.<method>`。
- `signature`：修饰符 + 返回类型 + 方法名 + 参数。
- 调用目标：
  - `foo()` → `foo`，scope = 当前类
  - `this.foo()` → `foo`，scope = 当前类
  - `orderService.save()` → `save`，scope hint = `orderService`（类型未知）
  - `new OrderService()` → `OrderService`，type = constructor
- 继承：`class A extends B implements C` 产生 `extends` / `implements`。
- 注解：`@RestController`、`@RequestMapping` 写入 metadata，用于识别 API 入口。

### 6.3 已知限制

- 没有类型求解器：接口实现、Spring 代理、重载、泛型、反射无法完全解析。
- 同名方法多时标记 `AMBIGUOUS`。
- 跨文件调用只按名字和包路径解析，可能误连；用 `resolution_status` 如实标注。

## 7. 关系解析

### 7.1 解析顺序

```text
1. 精确匹配 qualified_name
2. 同文件内匹配 name
3. 同类 / 同包内匹配 name
4. 全局唯一 name
5. 多个候选 → AMBIGUOUS（保留 candidates）
6. 无候选 → UNRESOLVED（保留原始表达式）
```

### 7.2 解析状态

| 状态 | 含义 | 处理 |
|---|---|---|
| `resolved` | 唯一目标 | 填 `target_symbol_id` |
| `ambiguous` | 多个候选 | 不填 target，metadata 存候选 |
| `unresolved` | 没有候选 | 不填 target，保留表达式 |

**规则：静态解析用 `resolution_status`，LLM 判断才用 `confidence`。两者不能混。**

### 7.3 影响分析方向

```text
CALLS 方向：caller → callee

查“这个符号依赖谁”：从 source 正向遍历 target
查“修改它会影响谁”：从 target 反向遍历 source
```

反向遍历深度默认 2，递归去环；结果必须带 `coverageNote`。

## 8. Chunk 策略

### 8.1 切块粒度

| 语言 | 主 chunk | 辅助 chunk |
|---|---|---|
| Python | function / method | class header、module header |
| Java | method / constructor | class header、file header |

- 函数体 ≤ 200 行：一个 chunk。
- > 200 行：按语句边界切分，每块 ≤ 200 行，保留相同 `symbol_id`。
- 类 chunk 只包含类签名、docstring、字段声明，不包含方法体（避免重复）。
- 模块 / 文件 chunk 包含 import 和顶层常量。

### 8.2 上下文头

每个 chunk 前加：

```text
# file: app/auth/service.py
# symbol: AuthService.login (method)
# lines: 42-78
# language: python

<code>
```

目的：embedding 能看到文件路径和符号名，检索“登录”时更容易命中。

### 8.3 Token 估算

```python
token_count = max(1, len(content) // 4)
```

不引入 tiktoken，避免额外依赖；文档说明这是估算值。

## 9. Embedding

### 9.1 Provider

```python
class EmbeddingProvider(Protocol):
    dimension: int
    async def embed(self, texts: list[str]) -> list[list[float]]: ...
```

实现：

| Provider | 用途 | 说明 |
|---|---|---|
| `hash` | 开发 / 测试 | 词袋哈希到 1024 维，确定性，无需网络 |
| `openai` | 正式 | OpenAI 兼容 `/embeddings`，默认 bge-m3 |
| `local` | P1 | sentence-transformers / Ollama |

### 9.2 去重

- 计算 chunk `content_hash = sha256(content)`。
- 先查 `embedding_cache(content_hash, model)`；命中直接复用。
- 未命中批量请求，batch size 32，失败重试 3 次（指数退避）。
- 单次索引 embedding 失败 > 10%：任务标记 `failed`，不切换活动快照。

### 9.3 向量维度

- 统一 1024 维；换模型时新建索引代，不混用。
- pgvector 列：`vector(1024)`，HNSW 索引 `vector_cosine_ops`。

## 10. 检索

### 10.1 查询处理

```text
原始 query
→ 归一化（去多余空白、统一大小写）
→ 关键词提取（标识符、驼峰拆分、文件路径）
→ 可选 LLM 改写（生成 2~3 个检索意图 + 候选符号名）
```

Phase 0 不做 LLM 改写；Phase 1 加入。

### 10.2 召回

| 通道 | 实现 | 数量 |
|---|---|---|
| 向量 | pgvector cosine | top 50 |
| 关键词 | `content ILIKE` / Postgres FTS | top 50 |
| 符号 | `symbols.name` / `qualified_name` | top 20 |
| 图扩展 | 1-hop CALLS / IMPORTS | top 20 |

### 10.3 融合

RRF（Reciprocal Rank Fusion）：

```text
score(d) = Σ 1 / (k + rank_i(d))，k = 60
```

去重键：`chunk_id`。

### 10.4 重排

P1：调用 bge-reranker-v2-m3，对 top 30 重排；失败时降级为 RRF 分数。

### 10.5 图扩展

- 对 top 5 chunk 的符号，查 1-hop 关系。
- 把 callee / caller 的 chunk 加入候选，分数乘以 0.8。
- 不超过总候选的 30%。

### 10.6 上下文打包

```text
按文件分组
→ 每个文件最多 3 个 chunk
→ 总 token ≤ 6000
→ 按分数排序，保留 file:line 头
→ 生成 citations
```

## 11. 增量索引

```text
新索引任务开始
→ 以上一次 completed 快照为基线
→ 逐文件比较 content_hash / size / skip_reason / language / indexed
→ 未变文件：把 files / symbols / chunks / file_imports 拷进新代（符号 id 重映射）
             embedding 留空，由 EmbeddingCache 按哈希回填
→ 变更/新增文件：重新解析
→ 删除文件：不出现在新代里
→ 未变文件的 relations 复用，但按新符号表重新解析目标（避免悬空引用）
→ 新代完成后原子切换 active_index_job_id
```

- 基线必须是 `completed` 快照；上一次失败时自动退回全量。
- `force=true` 强制全量重建；`run_index_job` 会把排队阶段的 `force` 标记保留到执行阶段。
- 端点返回的 `stats` 里有 `reused_files / shortcut_files / parsed_files / removed_files / incremental`，
  前端和实验脚本用它确认是否真的走了增量。
- 实测（CodeHive 仓库，136 文件）：全量 9.7–14s（分批并行解析 + 4 路 embedding），
  无改动增量约 5s，符号/分块/关系计数一致。
- 文件读取、tree-sitter 解析与切块通过 `asyncio.to_thread` 移出事件循环，索引期间 API 仍可响应
  （并行化后的实测：全量 136 文件 10.9s，期间 `/health` 中位 11ms、p95 39ms）。
- 分批流水线：每 24 个文件一批，先并行 stat，再并行读取/解析，最后按顺序写库。
- `RepoFile.meta.mtime_ns` 记录修改时间；下次索引 mtime + size + 语言都没变就直接复用，
  连文件都不读（stats 里的 `shortcut_files`）。旧快照没有 mtime 时，复用路径会顺手补上。

## 12. 评测数据格式

`benchmarks/<language>/retrieval.jsonl`：

```json
{"id":"py-001","query":"用户登录逻辑在哪里","language":"python","gold_files":["app/auth/service.py"],"gold_symbols":["AuthService.login"]}
```

指标：

- Recall@k：gold file 是否出现在 top k。
- MRR：第一个 gold 的倒数排名。
- Top-1 accuracy：第一名是否是 gold。

## 13. 失败模式

| 失败 | 影响 | 处理 |
|---|---|---|
| tree-sitter 解析报错 | 文件跳过 | 记录 `parse_error`，不阻断整个索引 |
| 编码错误 | 文件跳过 | 尝试 utf-8 / gbk，失败则跳过 |
| embedding 超时 | chunk 无向量 | 重试；仍失败则任务 failed |
| 同名符号过多 | 关系 AMBIGUOUS | 如实标注，不猜 |
| 大文件 | 跳过 | 记录 skip_reason |
| 密钥命中 | 跳过 | 不写日志内容 |

## 14. 面试 / 答辩可能被问的问题

1. **为什么不用 LangChain 的 splitter？**
   固定窗口切块会切断函数，检索命中后上下文不完整；AST 切块保留签名、docstring、所属类。
2. **为什么不用 Neo4j？**
   MVP 的 1~2 跳查询用 PostgreSQL 递归 CTE 足够；Neo4j 只在需要多跳可视化时再加。
3. **关系解析不准怎么办？**
   不假装准确：用 `RESOLVED / AMBIGUOUS / UNRESOLVED` 三态标注，影响分析输出 `coverageNote`。
4. **为什么不把所有代码塞进长上下文？**
   成本高、延迟高、lost-in-the-middle；检索 + 结构化上下文更可控，也便于引用。
