# 07 沙箱与测试执行

> 版本：v0.1 · 2026-10-28
> 上游：02 / 06 · 下游：09

## 1. 目标

让 AI 生成的代码在**可控、可复现、可审计**的环境中运行测试，返回真实结果，而不是“看起来通过了”。

## 2. 威胁模型

| 威胁 | 例子 | 防护 |
|---|---|---|
| 恶意代码 | 删除文件、写系统目录 | 工作区副本隔离、容器根文件系统只读、非 root |
| 网络外联 | 下载恶意依赖、回传源码 | 默认 `--network none` |
| 资源耗尽 | 死循环、内存炸弹 | CPU / 内存 / 超时 / 输出上限 |
| 命令注入 | 用户传入任意命令 | 固定命令白名单，不接受客户端命令 |
| 路径逃逸 | `../../etc/passwd` | `WorkspaceFS` 边界校验 + `validate_target` 拒绝绝对路径与 `..` |
| 密钥泄露 | 读取 `.env` | 索引过滤 + 沙箱只读根文件系统 + 环境变量清理 |
| 宿主逃逸 | 挂载 docker.sock | 不挂载宿主 Docker socket |

## 3. 两种模式

### 3.1 subprocess（开发期）

- 直接在本机子进程执行，`cwd=workspace`。
- 优点：快，无需构建镜像。
- 缺点：隔离弱，只用于开发和单元测试。
- 配置：`SANDBOX_MODE=subprocess`。

### 3.2 docker（演示 / 论文口径）

- 每次执行启动一个临时容器。
- 测试前把工作区复制到临时目录，副本挂载到 `/workspace` 可写；容器根文件系统 `--read-only`，只额外挂载 `tmpfs /tmp`。
- 默认无网络、非 root、CPU / 内存 / 超时受限。
- 配置：`SANDBOX_MODE=docker`。

## 4. 镜像

### 4.1 Python

```dockerfile
FROM python:3.12-slim
RUN useradd -m runner
RUN pip install --no-cache-dir pytest pytest-cov
USER runner
WORKDIR /workspace
```

镜像名：`codehive/sandbox-python:0.1`

### 4.2 Java

```dockerfile
FROM maven:3.9-eclipse-temurin-21
RUN useradd -m runner
USER runner
WORKDIR /workspace
```

镜像名：`codehive/sandbox-java:0.1`

说明：

- Java 依赖需要预热。镜像构建时用 `sandbox/java/warmup` 执行 `mvn -B -q dependency:go-offline` 和一次测试，把依赖与插件写进 `~/.m2`；运行时通过命名卷 `codehive-m2:/home/runner/.m2` 复用。
- Docker 模式用 `mvn -B -o test`（离线）运行；subprocess 模式用 `mvn -B test`。不要加 `-q`，否则 Surefire 的 `Tests run:` 摘要会被隐藏。
- 无网络时不能下载新依赖；缺少依赖返回 `error`，不返回 `failed`。

## 5. 执行协议

后端只接受语言和目标，不接受任意命令：

```json
{ "language": "python", "target": "tests/test_auth.py" }
```

后端选择命令：

| 语言 | 条件 | 命令 |
|---|---|---|
| Python | 有 `pytest` | `python -m pytest -q <target>` |
| Java | `pom.xml` | `mvn -B test`（Docker 内 `mvn -B -o test`） |

Phase 1 只实现 pytest 与 Maven；`unittest`、Gradle 在后续阶段通过 language plugin 扩展。`target` 只允许工作区内的相对路径或测试 node id，拒绝绝对路径、`..`、shell 元字符和超过 300 字符的输入。

Docker 命令模板：

```bash
docker run --rm \
  --network none \
  --cpus 2 \
  --memory 512m \
  --pids-limit 256 \
  --read-only \
  --tmpfs /tmp:rw,size=256m \
  -v "<workspace_copy>:/workspace:rw" \
  -w /workspace \
  codehive/sandbox-python:0.1 \
  python -m pytest -q
```

Java 额外挂载 `-v codehive-m2:/home/runner/.m2`；内存上限由 `SANDBOX_MEMORY_PYTHON` / `SANDBOX_MEMORY_JAVA` 配置。

要点：

- 使用工作区**副本**，不是原目录；避免测试写入污染源码。
- `--read-only` + `tmpfs /tmp` 限制根文件系统写入。
- `--network none` 默认断网；如果确实需要装依赖，单独提供“准备阶段”，不放在测试阶段。
- 超时由宿主机 `asyncio.wait_for` 控制，容器内不依赖 `timeout` 命令。

## 6. 资源限制

| 资源 | 限制 |
|---|---|
| CPU | 1 core |
| 内存 | 512 MB（Python）/ 1 GB（Java） |
| 进程数 | 128 |
| 执行时间 | 120s（Python）/ 300s（Java） |
| stdout | 64 KB |
| stderr | 64 KB |
| 工作区副本 | 500 MB |

超限行为：

- 超时 → `status=timeout`，kill 容器。
- 内存超限 → 容器退出码 137 → `status=error`，原因 `oom`。
- 输出超限 → 截断，保留头尾各 32KB，标记 `truncated=true`。
- 依赖缺失 → `status=error`，不触发 Coder 返工。

## 7. 结果模型

```json
{
  "id": "test-run-uuid",
  "status": "failed",
  "language": "python",
  "command": "python -m pytest -q",
  "exit_code": 1,
  "stdout": "...",
  "stderr": "...",
  "duration_ms": 1840,
  "truncated": false,
  "summary": {
    "passed": 2,
    "failed": 1,
    "errors": 0,
    "skipped": 0
  },
  "failure_excerpt": "AssertionError: expected 200, got 401"
}
```

状态判定：

| 状态 | 条件 |
|---|---|
| `passed` | exit_code = 0 |
| `failed` | exit_code != 0 且能解析出测试失败 |
| `error` | 环境 / 依赖 / 编译错误 |
| `timeout` | 超过时间限制 |

**编译通过不等于测试通过**；**测试失败不等于环境失败**。三者必须分开。

## 8. 测试生成

### 8.1 输入

- 目标符号（qualified_name）
- 符号源码 + 所属类 / 模块
- 相关依赖的签名
- 项目测试框架（pytest / JUnit）

### 8.2 输出

```json
{
  "language": "python",
  "file_path": "tests/test_auth_service.py",
  "content": "def test_login_success():\n    ...",
  "cases": [
    { "name": "login_success", "type": "normal" },
    { "name": "login_wrong_password", "type": "error" },
    { "name": "login_empty_password", "type": "boundary" }
  ]
}
```

### 8.3 约束

- 不修改被测源码。
- 测试文件写到临时工作区，审批后才进入用户工作区。
- 生成的测试必须能被沙箱命令发现（路径 / 命名符合框架约定）。
- 断言必须针对行为，不要只断言“不抛异常”。

## 9. 安全实现细节

### 9.1 路径

```python
def resolve_within(root: Path, relative: str) -> Path:
    root = root.resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root):
        raise PathEscapeError(relative)
    return candidate
```

- 拒绝 `..`、绝对路径、符号链接逃逸、空字节。
- Windows 下统一 `Path.resolve()`，注意大小写不敏感。

### 9.2 命令

- 客户端不能传命令，只能传语言 + 目标。
- 命令由后端根据 manifest 生成。
- 使用 `asyncio.create_subprocess_exec`，不用 `shell=True`。
- Docker 参数固定，不拼接用户输入。

### 9.3 环境变量

清理：

```text
*_KEY, *_TOKEN, *_SECRET, DATABASE_URL, AWS_*, GITHUB_TOKEN
```

只保留 `PATH`、`HOME`、`LANG`、`PYTHONDONTWRITEBYTECODE`。

### 9.4 日志

- 不打印完整源码。
- stdout / stderr 截断后入库。
- 失败摘要只保留错误类型和关键行。

## 10. 演示检查清单

- [ ] `docker build` 两个镜像成功
- [ ] Python 示例项目 `pytest` 通过
- [ ] Java 示例项目 `mvn test` 通过（依赖已预热）
- [ ] 超时用例返回 `timeout`
- [ ] 断网用例返回 `error` 而不是卡死
- [ ] 路径逃逸用例被拒绝
- [ ] 输出截断生效
- [ ] 测试结果出现在前端 Tests 页面
- [ ] Agent Trace 中有 `run_tests` 工具调用记录

## 11. 后续扩展

- 测试覆盖率（pytest-cov / JaCoCo）
- 多版本 JDK / Python 镜像
- 依赖预热流水线
- 远程沙箱（Kubernetes Job）
- 结果缓存（同一 workspace + commit + command）
