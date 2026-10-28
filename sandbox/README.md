# Sandbox images

测试沙箱镜像。后端通过 `SANDBOX_MODE=docker` 启用。

## 构建

```bash
docker build -t codehive/sandbox-python:0.1 sandbox/python
docker build -t codehive/sandbox-java:0.1 sandbox/java
```

或使用脚本：

```bash
bash scripts/build_sandbox.sh
```

## 设计

- **Python**：`python:3.12-slim` + pytest，非 root 用户 `runner`，关闭 `.pyc` 写入。
- **Java**：`maven:3.9-eclipse-temurin-21`，构建时预热 JUnit 5 与 Surefire 到
  `/home/runner/.m2`。运行时使用命名卷 `codehive-m2` 挂载该目录，
  Docker 会用镜像内容初始化空卷，因此离线 `mvn -o test` 可以工作。
- 运行参数由 `backend/app/sandbox/docker_runner.py` 固定：`--network none`、
  `--read-only`、CPU / 内存 / pids 限制、临时 `/tmp`、工作区副本 rw 挂载。
- 不使用 `--user` 覆盖镜像用户：演示环境为 Docker Desktop on Windows，绑定挂载
  对所有用户可写。Linux 宿主如遇权限问题，可改为以宿主 UID 运行，并把 Maven
  本地仓库换成可写卷。

## 注意

- Maven 依赖必须已在镜像中预热；离线缺失依赖会返回 `error`，不会伪装成 `failed`。
- 修改依赖版本后需要重新构建镜像，并删除旧的 `codehive-m2` 卷：

```bash
docker volume rm codehive-m2
```
