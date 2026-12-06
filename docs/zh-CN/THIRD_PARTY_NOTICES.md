# 第三方声明

[English](../../THIRD_PARTY_NOTICES.md) | 简体中文

BSWorld 使用的第三方软件保留各自的许可证。BSController 特有的归属说明见 [BSController 的 NOTICE](../../components/bscontroller/NOTICE)。

## BabbleSim

- 源码：https://github.com/BabbleSim
- 用途：[共用的 RF 仿真环境](README.md#安装)
- 许可证：Apache License 2.0，个别组件另有声明的除外。

BSWorld 使用 BabbleSim 上游源码及各组件的许可证文件。

## Apache NuttX

- 源码：https://github.com/apache/nuttx
- 用途：[NuttX 测试程序](../../tests/integration/uml/nuttx/README.md)
- 许可证：Apache License 2.0

## Apache NimBLE

- 源码：https://github.com/apache/mynewt-nimble
- 用途：[NuttX NimBLE 套件](../../tests/integration/uml/nuttx/README.md)和 [NimBLE Linux 套件](../../tests/integration/uml/nimble/README.md)的蓝牙 Host 协议栈
- 许可证：Apache License 2.0

## Bumble

- 源码：https://github.com/google/bumble
- 用途：[BSWorld 的 Bumble Host](../../src/bsworld/bumble.py)、[Bumble 测试对端](../../tests/integration/uml/bumble_peer.py)和 [BSController 示例](../../components/bscontroller/samples/README.md)使用的 Python 蓝牙 Host 协议栈
- 许可证：Apache License 2.0

BSWorld 使用 Bumble 公开的 Python 和 HCI transport API。

## Zephyr Project

- 源码：https://github.com/zephyrproject-rtos/zephyr
- 用途：[Zephyr 蓝牙 shell 测试](../../tests/integration/uml/zephyr/README.md)
- 许可证：Apache License 2.0

BSWorld 使用自己的 [native_sim 配置](../../tests/integration/uml/zephyr/prj.conf)，从外部 Zephyr 源码构建蓝牙 shell。

## TrouBLE

BSWorld 为 [UML TrouBLE 套件](../../tests/integration/uml/trouble/README.md)构建 TrouBLE 上游的 Linux 示例。TrouBLE 采用 MIT 或 Apache License 2.0 双许可证。见[上游源码](https://github.com/embassy-rs/trouble)。

## Linux

- 源码：https://github.com/torvalds/linux
- 用途：以 User Mode Linux 形式[运行 Linux Guest](../../tests/integration/uml/README.zh-CN.md)，并通过 time-travel 与 BabbleSim 同步
- 许可证：GNU General Public License version 2。个别文件使用的兼容许可证见上游 `COPYING` 文件。

BSWorld 使用自己的[配置片段](../../components/uml/linux.fragment)和 [UML 测试种子补丁](../../components/uml/random-seed.patch)构建 Guest 内核。

## BlueZ

- 源码：https://git.kernel.org/pub/scm/bluetooth/bluez.git
- 用途：[Linux Guest 测试](../../tests/integration/uml/bluez/README.md)使用的蓝牙 Host 协议栈和工具
- 许可证：视组件而定，为 GNU General Public License version 2 or later 或 GNU Lesser General Public License version 2.1 or later

UML Guest 根文件系统由 Ubuntu 24.04 i386 软件包组装而成。各软件包的许可证位于 Guest 内的 `/usr/share/doc/<package>/copyright`。
