# UML Host 测试

[English](README.md) | 简体中文

这些套件把蓝牙 Host 协议栈作为 32 位 User Mode Linux（UML）Guest 运行，并与 Bumble 对测。[Docker 镜像](../../../docker/README.zh-CN.md)包含所需的全部环境。本文介绍如何在宿主机上搭建环境。

## 准备环境

先完成 [README 中的安装](../../../docs/zh-CN/README.md#安装)，包括 BabbleSim。

启用 i386 软件包，并安装内核构建工具。

```sh
sudo dpkg --add-architecture i386
sudo apt-get update
sudo apt-get install -y bc bison flex
```

选定内核和 Guest 根文件系统的位置。测试通过 `BSWORLD_UML_KERNEL` 和 `BSWORLD_UML_ROOTFS` 找到它们。

```sh
UML_DIR="$BSWORLD_ROOT/.cache/uml"
LINUX_DIR="$UML_DIR/linux-src"
mkdir -p "$UML_DIR"
export BSWORLD_UML_KERNEL="$LINUX_DIR/linux"
export BSWORLD_UML_ROOTFS="$UML_DIR/rootfs"
```

### 构建内核

获取 [Dockerfile](../../../docker/linux.Dockerfile) 中固定的 Linux 版本，并应用[测试种子补丁](../../../components/uml/random-seed.patch)。

```sh
LINUX_REVISION=$(sed -n 's/^ARG LINUX_REVISION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
git init "$LINUX_DIR"
git -C "$LINUX_DIR" fetch --depth=1 https://github.com/torvalds/linux.git "${LINUX_REVISION:?}"
git -C "$LINUX_DIR" checkout --detach FETCH_HEAD
git -C "$LINUX_DIR" apply "$BSWORLD_ROOT/components/uml/random-seed.patch"
```

用 [BSWorld 配置片段](../../../components/uml/linux.fragment)配置 i386 UML 内核并构建。

```sh
(
  set -e
  cd "$LINUX_DIR"
  make ARCH=um SUBARCH=i386 defconfig
  scripts/kconfig/merge_config.sh -m .config "$BSWORLD_ROOT/components/uml/linux.fragment"
  make ARCH=um SUBARCH=i386 olddefconfig
  make ARCH=um SUBARCH=i386 -j"$(nproc)"
)
```

### 构建根文件系统

[rootfs.sh](../../../components/uml/rootfs.sh) 解包 Guest 所需的 Ubuntu i386 软件包，[init.sh](../../../components/uml/init.sh) 安装为 Guest 的 `/init`。两者都以当前用户运行。宿主机必须是未添加额外 apt 源的 Ubuntu 24.04，这样软件包才能与 Docker 镜像一致。

```sh
sh "$BSWORLD_ROOT/components/uml/rootfs.sh" "${BSWORLD_UML_ROOTFS:?}" &&
install -m 0755 "$BSWORLD_ROOT/components/uml/init.sh" "$BSWORLD_UML_ROOTFS/init"
```

### 构建 Host 程序

各套件的指南说明如何构建其 Host 程序并安装到根文件系统中：[BlueZ](bluez/README.md)、[Zephyr 蓝牙 shell](zephyr/README.md)、[NuttX BTSak 与 NimBLE](nuttx/README.md)、[Apache NimBLE Linux](nimble/README.md) 和 [TrouBLE](trouble/README.md)。

## 运行

```sh
pytest tests/integration/uml --require-integration -n auto
```

传入某个套件的目录即可只运行该套件。每个 Guest 以 256 MiB 内存启动，因此含两个 Guest 的用例最多需要 512 MiB，再乘以 `-n` 的 worker 数。

| 变量 | 取值 | 未设置或无效时 |
|---|---|---|
| `BSWORLD_UML_KERNEL` | 宿主机上的 UML 内核 | 用例跳过 |
| `BSWORLD_UML_ROOTFS` | 宿主机上包含 `/init` 的 Guest 根目录 | 用例跳过 |
| `BSWORLD_UML_<HOST>_BIN` | Host 程序在 Guest 内的绝对路径。各套件指南列出了对应的变量和默认值。 | 文件不存在或不可执行时跳过。路径为相对路径或包含 `..` 时失败。 |
| `BSIM_OUT_PATH` | BabbleSim 构建目录 | 用例失败 |

安装在 `$BSWORLD_UML_ROOTFS/opt/bsworld/my-shell` 的程序，用 `/opt/bsworld/my-shell` 指定。加上 `--require-integration` 时，被跳过的用例会让本次运行失败，pytest 会在 "Required integration tests skipped" 下列出这些用例。

## 添加套件

在 `topo.start()` 之前，为每个 Guest 调用一次 [common.py](common.py) 中的 `add_uml_controller()`。缺少内核或根文件系统时，它会跳过该用例。然后在 `AsyncExitStack` 中用 `open_uml_guest()` 打开各个 Guest，使 Guest 先于拓扑停止。Guest API 见[编写测试](../../../docs/zh-CN/writing-tests.md#uml-guest)。

BSWorld 的 Guest 适配层、Virtio Bluetooth 和控制台设备，以及它在 BabbleSim 时钟上的调度位于 [src/bsworld/uml](../../../src/bsworld/uml)；time-travel 日历和 vhost-user 后端位于 [BSUML](../../../components/bsuml/README.md)。它们的单元测试无需内核即可运行：`pytest tests/unit/uml`，以及在 `components/bsuml` 中运行 `pytest`。

## 工作原理

Guest 从只读根文件系统启动。`/init` 挂载可写的运行时目录，并在 Virtio 控制台上启动 shell。Virtio Bluetooth 在 Guest 的 `hci0` 与其 Controller 的 H4 socket 之间传递 HCI 报文。

pytest 事件循环通过 UML 的 `time-travel=ext` socket 推进每个 Guest 的时钟。每个 Guest 各自调度：仿真时间到达它的请求时，它开始运行，测试时钟一直占用 PHY 轮次，所以 Controller 和其他 PHY 设备都不运行，直到它交出控制权。在同一微秒到期的多个 Guest 依次运行。空闲的 Guest 会停止调度 tick，收到 HCI 报文或控制台输入时被唤醒。

BSWorld 根据每个 Guest 的 label 生成随机种子，并以 `UML_RANDOM_SEED` 传给内核。
