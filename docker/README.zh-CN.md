# Docker 镜像

[English](README.md) | 简体中文

BSWorld 测试镜像包含 BSWorld、BabbleSim、UML 内核，以及装有 [UML 套件](../tests/integration/uml/README.zh-CN.md)所需全部 Host 程序的 Guest 根文件系统，均按 [Dockerfile](linux.Dockerfile) 中固定的版本构建，发布为 `ghcr.io/xiaomi/bsworld-linux`。CI 在该镜像中运行 `tests/integration`，并把 `main` 上每个通过的提交发布为 `sha-<commit>`。由于仿真是确定性的，使用相同的镜像和测试代码，本地结果与 CI 一致。因此无需本地环境即可运行集成测试，也可以用对应提交的镜像复现 CI 失败，或在提交 Pull Request 前用所有 Host 验证改动。

## 运行测试

在 Linux x86_64 上使用 [Docker Engine](https://docs.docker.com/engine/install/ubuntu/)。当前用户加入 `docker` 组后，以下命令无需 `sudo`。加入一次即可，之后重新登录，或在当前 shell 中运行 `newgrp docker`。该组成员对宿主机拥有等同 root 的权限。

```sh
sudo usermod -aG docker "$USER"
```

在仓库根目录运行以下命令。先拉取最新镜像。

```sh
docker pull ghcr.io/xiaomi/bsworld-linux:latest
```

创建输出目录。镜像用户的 UID 可能与宿主机用户不同，所以允许所有用户写入。

```sh
mkdir -p .cache/docker-results
chmod a+rwx .cache/docker-results
```

运行全部集成测试，只要有用例被跳过就判为失败。`.cache/docker-results` 中保存 `pytest.xml` 和[日志目录](../docs/zh-CN/artifacts.md)。

```sh
docker run --rm \
  --security-opt seccomp=docker/uml-seccomp.json \
  --mount "type=bind,src=$PWD/.cache/docker-results,dst=/output" \
  ghcr.io/xiaomi/bsworld-linux:latest
```

### 测试本地检出的代码

把检出目录挂载到镜像中的副本之上，即可用镜像中的 Python 包和 Host 程序运行它的测试。

选择镜像和要运行的测试，并创建输出目录。`TEST_SUITE` 可以是任意测试目录，例如 `tests/integration/uml/zephyr`。

```sh
TEST_IMAGE="${TEST_IMAGE:-ghcr.io/xiaomi/bsworld-linux:latest}"
TEST_SUITE="${TEST_SUITE:-tests/integration}"
mkdir -p .cache/docker-results && chmod a+rwx .cache/docker-results
```

运行测试，检出目录以只读方式挂载到 `/workspace`。日志、抓包和 `pytest.xml` 写入 `.cache/docker-results`。

```sh
docker run --rm \
  --security-opt seccomp=docker/uml-seccomp.json \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --mount "type=bind,src=$PWD/.cache/docker-results,dst=/output" \
  --env PYTHONDONTWRITEBYTECODE=1 \
  "$TEST_IMAGE" pytest "$TEST_SUITE" --require-integration -n auto -p no:cacheprovider \
    --out-dir /output --junitxml=/output/pytest.xml
```

检出代码的依赖必须与镜像一致。如果 pytest 报 `ModuleNotFoundError`，或者修改涉及依赖、Host 程序或 Dockerfile，请[构建本地镜像](#构建)。

单元测试既不需要 seccomp 配置，也不需要输出目录。要改为运行 Ruff，把 `pytest tests/unit -q -p no:cacheprovider` 换成 `ruff check --no-cache .`。

```sh
docker run --rm \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --env PYTHONDONTWRITEBYTECODE=1 \
  "${TEST_IMAGE:-ghcr.io/xiaomi/bsworld-linux:latest}" pytest tests/unit -q -p no:cacheprovider
```

## 镜像标签

| 标签 | 镜像 |
|---|---|
| `latest` | `main` 上最新一个通过 CI 的提交 |
| `sha-<40-character-commit>` | `main` 上某个通过 CI 的提交 |
| `v<version>` | 某个发行版 |
| `dev` | 本地构建，镜像名为 `bsworld-linux:dev` |

## 构建

修改涉及依赖、Host 程序或 Dockerfile 时，从检出目录构建镜像。`BUILD_UID` 和 `BUILD_GID` 设置镜像用户的 UID 和 GID，`BUILD_JOBS` 设置构建并行度。

```sh
BUILD_UID="$(id -u)" BUILD_GID="$(id -g)" BUILD_JOBS=4 \
  docker buildx bake -f docker/docker-bake.hcl --load
```

要用本地镜像测试，设置 `TEST_IMAGE=bsworld-linux:dev`。
