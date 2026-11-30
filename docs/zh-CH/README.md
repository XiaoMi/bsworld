<div align="center">

<img src="https://raw.githubusercontent.com/XiaoMi/bsworld/main/docs/images/bsworld-logo.svg" alt="BSWorld" width="200">

[English](https://github.com/XiaoMi/bsworld/blob/main/README.md) | 简体中文

[![CI](https://github.com/XiaoMi/bsworld/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/XiaoMi/bsworld/actions/workflows/ci.yml) [![最新版本](https://img.shields.io/github/v/release/XiaoMi/bsworld?label=release&filter=v*)](https://github.com/XiaoMi/bsworld/releases/latest) [![PyPI bscontroller](https://img.shields.io/pypi/v/bscontroller?label=pypi%20bscontroller)](https://pypi.org/project/bscontroller/) [![PyPI bsclock](https://img.shields.io/pypi/v/bsclock?label=pypi%20bsclock)](https://pypi.org/project/bsclock/) [![PyPI bs2g4phy](https://img.shields.io/pypi/v/bs2g4phy?label=pypi%20bs2g4phy)](https://pypi.org/project/bs2g4phy/) [![许可证](https://img.shields.io/github/license/XiaoMi/bsworld)](https://github.com/XiaoMi/bsworld/blob/main/LICENSE)

</div>

BSWorld 是一个在 Linux 上测试蓝牙 Host 和应用的确定性仿真框架。pytest 用例定义拓扑和预期行为。各 Host 通过 H4 HCI 连接 BSController，在同一个 BabbleSim 无线环境中通信。

- 直接测试上游 Host 协议栈，无需蓝牙硬件。
- 同一场景中的多台设备共享仿真时钟。独立场景可用 pytest-xdist 并行运行。
- 设置路径衰减，注入干扰或 WLAN 活动，也可以回放录制的无线信号。
- 通过应用日志、HCI BTSnoop 抓包、各 Controller 的空口抓包和共享 Ellisys 跟踪文件排查问题。

## 快速开始

BSWorld 运行于 Linux/x86_64。

### Docker

Docker 镜像包含 BabbleSim、32 位 UML 内核和 Guest 根文件系统。Host 可执行文件随根文件系统提供。安装 [Docker Engine](https://docs.docker.com/engine/install/ubuntu/) 后，在仓库根目录运行集成测试。

```sh
sudo docker pull ghcr.io/xiaomi/bsworld-linux:latest
mkdir -p .cache/docker-results
# 已发布镜像以 UID/GID 1000 运行。
sudo chown 1000:1000 .cache/docker-results
sudo docker run --rm \
  --security-opt seccomp=docker/uml-seccomp.json \
  --mount "type=bind,src=$PWD/.cache/docker-results,dst=/output" \
  ghcr.io/xiaomi/bsworld-linux:latest
```

测试结果写入 `.cache/docker-results`，包括 `pytest.xml`、进程日志、HCI 抓包和 RF 跟踪文件。测试套件、镜像版本和本地构建方式见 [Docker 使用说明](https://github.com/XiaoMi/bsworld/blob/main/docker/README.zh-CN.md)。

### 本地 Linux

开发和测试需要 Python 3.12 或更高版本。在 Ubuntu 24.04 上安装以下工具。

```sh
sudo apt-get update
sudo apt-get install -y \
  bash ca-certificates curl git repo file make binutils build-essential \
  python3.12 python3.12-dev python3.12-venv python3-pip \
  gcc-multilib g++-multilib coreutils findutils grep sed
```

克隆 BSWorld 并在虚拟环境中安装。

```sh
git clone https://github.com/XiaoMi/bsworld.git
cd bsworld
export BSWORLD_ROOT="$PWD"
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

运行开发检查。

```sh
ruff check .
ruff format --check .
pytest tests/unit -q
```

#### 构建与测试

获取 `components/babblesim.xml` 固定的 BabbleSim 版本。

```sh
mkdir -p "$BSWORLD_ROOT/.cache/babblesim"
cd "$BSWORLD_ROOT/.cache/babblesim"
repo init --standalone-manifest --depth=1 -u "file://$BSWORLD_ROOT/components/babblesim.xml"
repo sync -c --no-tags
```

设置构建路径并编译 BabbleSim。

```sh
export BSIM_OUT_PATH="$PWD/build"
export BSIM_COMPONENTS_PATH="$PWD/components"
export BSIM_BUILD_FAIL_ASAP=1
make -j"$(nproc)" everything
```

在仓库根目录运行 BabbleSim 集成测试。换用新 shell 时，先激活 `.venv`，并重新导出 `BSWORLD_ROOT` 和 `BSIM_OUT_PATH`。

```sh
cd "$BSWORLD_ROOT"
pytest tests/integration/babblesim -n auto
```

本地运行 Host 集成套件需要 32 位 Guest。准备步骤见 [UML 测试环境](https://github.com/XiaoMi/bsworld/blob/main/tests/integration/uml/README.zh-CN.md)。

## 支持的集成环境

各套件在 UML Guest 中运行对应的 Host，并与同一仿真无线环境中的 Bumble 对测。

| Guest 中的 Host | 测试覆盖 |
|---|---|
| [BlueZ](https://github.com/XiaoMi/bsworld/blob/main/tests/integration/uml/bluez/README.zh-CN.md) | 多 Guest 广播、扫描、连接与断开 |
| [Zephyr 蓝牙 shell](https://github.com/XiaoMi/bsworld/blob/main/tests/integration/uml/zephyr/README.zh-CN.md) | 广播与扫描、GATT、配对和隐私、链路更新、周期广播及同步转移 |
| [NuttX BTSak 与 NimBLE](https://github.com/XiaoMi/bsworld/blob/main/tests/integration/uml/nuttx/README.zh-CN.md) | 广播、多广播端扫描、定向干扰恢复、GATT 读写与通知 |
| [Apache NimBLE Linux](https://github.com/XiaoMi/bsworld/blob/main/tests/integration/uml/nimble/README.zh-CN.md) | 发现、连接 |
| [TrouBLE](https://github.com/XiaoMi/bsworld/blob/main/tests/integration/uml/trouble/README.zh-CN.md) | 两种角色下的 Battery Service 发现、读取和通知 |

## 技术架构

每个 Host 使用独立的 BSController。Bumble 直接连接 Controller 的 H4 socket。UML Guest 通过 Virtio Bluetooth 接入，由 BSWorld 将 HCI 包转发到对应的 H4 socket。

Controller、pytest 时钟和配置的干扰源共用一个 BabbleSim PHY。`bs2g4phy` 分配 PHY 设备编号、启动原生进程并完成首次同步。`bsclock` 根据 PHY 放行的时间驱动 pytest 事件循环。

BSWorld 组装拓扑并为各 Host 接入对应的 Controller。Bumble 运行在 pytest 事件循环中。各 UML Guest 独立运行，通过各自的 time-travel socket 从该循环获取仿真时间。同一拓扑可以同时运行多个 Guest。

<div align="center"><img src="https://raw.githubusercontent.com/XiaoMi/bsworld/main/docs/images/babblesim_arch.svg" alt="Bumble 在 pytest 的 BSClock 事件循环中运行，各 BSController worker 使用独立的 BSClock 事件循环。Controller 和 pytest 时钟通过 BS2G4PHY 接入共享的 BabbleSim PHY。" width="80%"><br><em>图 1：BSWorld 架构</em><br><br></div>

设备地址、缓冲区大小和蓝牙版本均可按 Controller 单独设置。设置方法见 [BSController 配置](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/controllers.md)。

用 Wireshark 打开 `hciN.snoop` 和 `radioN.pcapng`，即可查看对应 Controller 的 HCI 交互和空口活动。共享文件 `babblesim/ellisys.bttrp` 汇总了各 BSController 的发送记录，可用 Ellisys 打开。抓包范围和文件位置见[日志、跟踪文件与抓包](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/artifacts.md)。

### 离散时间调度

| 时间基准 | 含义 |
|---|---|
| **仿真时间** | 在所有 PHY 参与者同步后推进，决定协议定时器、报文时序、RF 事件、asyncio 等待和测试超时。 |
| **墙钟时间** | 测试在主机上的实际耗时，随 CPU 负载和 Linux 调度变化。 |

拓扑启动后，`asyncio` 的等待和超时使用仿真时间。示例见[异步等待与仿真时间](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/writing-tests.md#异步等待与仿真时间)。

稳定复现要求二进制和输入保持一致，并控制随机源。外部网络、依赖墙钟的服务和未适配的 Host I/O 仍可能引入非确定性。

## 文档

- [编写测试和 RF 场景](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/writing-tests.md)
- [分配和配置 BSController](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/controllers.md)
- [查找日志、跟踪文件与抓包](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/artifacts.md)
- [运行单元测试、代码检查和覆盖率统计](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/development.md)
- [构建或运行 Docker 测试镜像](https://github.com/XiaoMi/bsworld/blob/main/docker/README.zh-CN.md)

## 社区协作

- [贡献指南](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/CONTRIBUTING.md)
- [社区行为准则](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/CODE_OF_CONDUCT.md)
- [安全策略](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/SECURITY.md)

## 开源协议

BSWorld 使用 [Apache License 2.0](https://github.com/XiaoMi/bsworld/blob/main/LICENSE)。第三方组件的许可证见[第三方声明](https://github.com/XiaoMi/bsworld/blob/main/docs/zh-CH/THIRD_PARTY_NOTICES.md)。
