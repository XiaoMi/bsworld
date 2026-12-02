<div align="center">

<img src="../images/bsworld-logo.svg" alt="BSWorld" width="200">

[English](../../README.md) | 简体中文

[![CI](https://github.com/XiaoMi/bsworld/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/XiaoMi/bsworld/actions/workflows/ci.yml) [![PyPI bscontroller](https://img.shields.io/pypi/v/bscontroller?label=pypi%20bscontroller)](https://pypi.org/project/bscontroller/) [![PyPI bsclock](https://img.shields.io/pypi/v/bsclock?label=pypi%20bsclock)](https://pypi.org/project/bsclock/) [![PyPI bs2g4phy](https://img.shields.io/pypi/v/bs2g4phy?label=pypi%20bs2g4phy)](https://pypi.org/project/bs2g4phy/) [![PyPI bsuml](https://img.shields.io/pypi/v/bsuml?label=pypi%20bsuml)](https://pypi.org/project/bsuml/) [![许可证](https://img.shields.io/github/license/XiaoMi/bsworld)](../../LICENSE)

</div>

BSWorld 在 Linux 上测试蓝牙 LE Host，无需射频硬件。pytest 用例定义设备和无线条件。每个 Host 通过 H4 HCI 连接各自的 BSController，所有 Controller 共用一个仿真无线环境和一个仿真时钟。

- 直接测试上游 Host 协议栈，无需蓝牙硬件。
- 多次运行结果完全一致。协议计时器、无线事件和测试超时都按仿真时间计算，与宿主机速度无关。
- 设置路径衰减，注入干扰或 WLAN 流量，或回放录制的无线活动。
- 借助每个用例的控制台日志、HCI 抓包、空口抓包和共享的 Ellisys 跟踪文件排查问题。

## 安装

BSWorld 需要 x86_64 Linux 和 Python 3.12 或更新版本。按 [BS2G4PHY 构建指南](../../components/bs2g4phy/README.md#build-the-native-phy)构建 BabbleSim，包含其表中的全部目标，并在当前 shell 中保持 `BSIM_OUT_PATH` 已设置。

安装 Python 3.12 开发包。

```sh
sudo apt-get install -y python3.12-dev python3.12-venv
```

克隆 BSWorld。各文档用 `BSWORLD_ROOT` 表示检出目录。

```sh
git clone https://github.com/XiaoMi/bsworld.git
cd bsworld
export BSWORLD_ROOT="$PWD"
```

在虚拟环境中安装 BSWorld 及其组件。

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

检查环境。该套件启动 BabbleSim PHY 和 BSController，并检查它们的抓包。

```sh
pytest tests/integration/babblesim -q
```

打开新 shell 后，先运行 `source .venv/bin/activate`，并重新设置 `BSWORLD_ROOT` 和 `BSIM_OUT_PATH`。

## 支持的 Host

每个套件在 UML Guest 中运行 Host，与 Bumble 对端对测。

| Host | 测试覆盖 |
|---|---|
| [BlueZ](../../tests/integration/uml/bluez/README.md) | 两个 Guest 广播、扫描、连接与断开 |
| [Zephyr 蓝牙 shell](../../tests/integration/uml/zephyr/README.md) | 扫描、广播、GATT、配对、隐私、链路更新、周期广播和同步转移 |
| [NuttX BTSak 与 NimBLE](../../tests/integration/uml/nuttx/README.md) | 广播、扫描、干扰后恢复、GATT 读、写和通知 |
| [Apache NimBLE Linux](../../tests/integration/uml/nimble/README.md) | 广播与连接 |
| [TrouBLE](../../tests/integration/uml/trouble/README.md) | 两种角色下的 Battery Service 发现、读取和通知 |

## 工作原理

每个 Host 有自己的 BSController。Bumble 运行在 pytest 事件循环中，连接 Controller 的 H4 socket。UML Guest 作为独立进程运行。BSWorld 把 Guest 的 Virtio Bluetooth 设备桥接到 Controller，并通过 UML time-travel 推进 Guest 的时钟。

各 Controller、pytest 事件循环和所有干扰源都是同一个 BabbleSim PHY 的参与者。PHY 每次只把仿真时间分配给一个参与者。`topo.start()` 之后，测试中的 `asyncio.sleep()` 和超时都按仿真时间计算。

<div align="center"><img src="../images/babblesim_arch.svg" alt="Bumble 运行在 pytest 事件循环中，每个 BSController 运行在各自的 worker 循环中。BS2G4PHY 把各 Controller 和 pytest 时钟接入共享的 BabbleSim PHY。" width="80%"></div>

BSWorld 由四个组件构成，每个组件都发布在 PyPI 上：

| 组件 | 作用 |
|---|---|
| [BS2G4PHY](../../components/bs2g4phy/README.md) | BabbleSim 2.4 GHz PHY 上的 Python 参与者：进程启动、设备编号、帧、衰减和干扰 |
| [BSClock](../../components/bsclock/README.md) | 按仿真时间运行的 asyncio 事件循环 |
| [BSController](../../components/bscontroller/README.md) | 提供 H4 HCI 接口的软件蓝牙 LE Controller |
| [BSUML](../../components/bsuml/README.md) | 按仿真时间运行的 User Mode Linux Guest：time-travel 日历和 Virtio 设备的 vhost-user 后端 |

## 文档

- [编写测试](writing-tests.md)：拓扑、仿真时间、UML Guest 和无线条件
- [日志与抓包](artifacts.md)：每个用例的产物位置和查看方法
- [UML Host 测试](../../tests/integration/uml/README.zh-CN.md)：构建 Guest 内核、根文件系统和 Host 程序
- [Docker 镜像](../../docker/README.zh-CN.md)：在容器中运行集成套件
- [开发](development.md)：测试套件、代码风格、CI 和发布
- [贡献指南](CONTRIBUTING.md)、[行为准则](CODE_OF_CONDUCT.md)、[安全策略](SECURITY.md)

## 许可证

BSWorld 使用 [Apache License 2.0](../../LICENSE) 许可证。BSWorld 所基于的第三方软件见[第三方声明](THIRD_PARTY_NOTICES.md)。
