# 编写测试

[English](../writing-tests.md) | 简体中文

BSWorld 测试是异步的 pytest 测试。它构建一个拓扑：每个蓝牙 Host 对应一个 Controller，所有 Controller 共用一个仿真无线环境；可按需加入干扰和路径衰减；然后驱动各 Host 并检查它们的输出。Host 可以是运行在测试进程中的 Bumble，也可以是运行在 UML Guest 中的 Host 协议栈。本文逐一介绍这些部分，以及仿真时间如何影响等待和超时。

## 测试生命周期

`topo` fixture 为每个测试提供独立的 `BluetoothTopology`。

1. 添加 Controller、干扰源和信道衰减。
2. `await topo.start()` 启动 PHY、Controller 和干扰源，并把事件循环切换到仿真时间。此后不能再修改拓扑。
3. 连接 Host：[Bumble](#bumble-host) 通过 `controller.hci_sock` 连接，UML Guest 通过 [`UmlGuest`](#uml-guest) 启动。
4. 清理阶段，fixture 停止 Guest、Controller 和 PHY。

每个测试有独立的仿真 ID、socket 目录和[日志目录](artifacts.md)，因此可以用 `pytest -n auto` 并行运行。

## Controller

为每个 Host 添加一个 Controller。

```python
from bscontroller import ControllerConfig

controller = topo.add_controller(
    public_address="F0:F1:F2:F3:F4:01",
    config=ControllerConfig(max_connections=1),
)
```

| 参数 | 含义 |
|---|---|
| `public_address` | 格式为 `AA:BB:CC:DD:EE:FF`。默认为 `F0:F1:F2` 加上 24 位 PHY 设备编号。Controller 按添加顺序依次获得设备编号 0、1、2 等。 |
| `config` | Controller 参数，例如缓冲区大小和列表大小。见 [BSController 配置](../../components/bscontroller/README.md#configuration)。 |
| `log_subdir` | 抓包目录，相对于用例日志目录。默认为 `controllers/hci<N>`。 |
| `max_step_us` | 该 Controller 时钟的最长空闲步长，单位为微秒。 |

## Bumble Host

Bumble Host 运行在测试的事件循环中，打开对应 Controller 的 H4 socket。测试返回前要关闭 transport。

```python
from bumble.device import Device
from bumble.transport import open_transport

controller = topo.add_controller()
await topo.start()

async with await open_transport(f"unix:{controller.hci_sock}") as transport:
    device = Device.with_hci(
        "scanner", "F0:F1:F2:00:00:01", transport.source, transport.sink
    )
    await device.power_on()
    await device.start_scanning()
```

[bumble_peer.py](../../tests/integration/uml/bumble_peer.py) 提供了 UML 套件使用的广播、扫描和连接辅助函数。

## 仿真时间

`topo.start()` 返回前，事件循环使用墙钟时间。返回后，`loop.time()`、`asyncio.sleep()`、`asyncio.wait_for()` 和 `asyncio.timeout()` 都按仿真时间计算。

```python
await topo.start()
await asyncio.sleep(0.2)  # 200 ms 仿真时间
```

下图展示测试与各无线参与者共用的时钟如何推进一步。事件循环如何选择步长见 [BSClock](../../components/bsclock/README.md#simulationeventloop)。

<div align="center"><img src="../images/bluetooth-diagram.svg" alt="BSWorld 的一个离散时间步" width="80%"></div>

> [!WARNING]
> `topo.start()` 之后，测试中不要执行阻塞操作，也不要把工作放到线程中。`time.sleep()` 等阻塞调用会让事件循环停住，所有参与者随之停住。放进 `asyncio.to_thread()` 的工作不会阻止事件循环继续运行，因此它占用的仿真时间取决于宿主机速度，运行结果不再可复现。

## UML Guest

`UmlGuest` 启动一个 UML 内核，其 Virtio Bluetooth 设备连接到一个 Controller。Guest 中看到的设备是 `hci0`。在 `topo.start()` 之后用 `with` 打开 Guest，不要用 `async with`。启动和停止会阻塞事件循环，期间仿真时间不推进。

```python
import os
from pathlib import Path

from bsworld.uml import UmlGuest

# 把 Controller 抓包放在 Guest 控制台日志旁边。
controller = topo.add_controller(log_subdir="uml/host")
await topo.start()

with UmlGuest(
    topo,
    controller,
    kernel=Path(os.environ["BSWORLD_UML_KERNEL"]),
    rootfs=Path(os.environ["BSWORLD_UML_ROOTFS"]),
    init="/init",
    label="host",
) as guest:
    await guest.wait_log(r"^BSWORLD_UML_READY$")
```

| 参数 | 含义 |
|---|---|
| `kernel` | 按 [UML Host 测试](../../tests/integration/uml/README.zh-CN.md)构建的 UML 内核。 |
| `rootfs` | Guest 根目录，以只读方式挂载。默认为宿主机的 `/`。 |
| `init` | init 程序在 `rootfs` 内的绝对路径。测试根文件系统的 `/init` 会输出 `BSWORLD_UML_READY`，并在控制台启动 shell。 |
| `label` | Guest 名称，在拓扑内唯一。 |
| `log_subdir` | 控制台日志 `<label>.log` 所在目录。默认为 `uml/<label>`。 |

运行多个 Guest 时，为每个 Guest 指定独立的 label 和 Controller。

### 控制台输出

`guest.wait_log(pattern, timeout=30.0)` 等待一行控制台输出。

- 它按到达顺序对每个完整行执行 `re.search()`。
- 读过的每一行都会被消耗，包括匹配的那一行。下一次调用只能看到之后到达的行，所以连续的等待要按预期的输出顺序编写。
- 返回匹配的行，已去掉行尾空白。
- 超时按仿真秒计算，超时后抛出 `TimeoutError`。如果 Guest 先退出，`wait_log()` 改为抛出相应的错误。

### Shell 命令

`guest.shell.run(line)` 向 Guest 控制台写入一行，`guest.shell.run_many(lines)` 按顺序写入多行。用 `wait_log()` 确认命令的效果。

```python
await guest.shell.run('echo "BSWORLD_$((6 * 7))"')
# 控制台也会回显命令行，所以只匹配 shell 的输出。
await guest.wait_log(r"BSWORLD_42", timeout=5)
```

各 Host 的命令及其等待的输出行写在套件测试中，例如 [zephyr/shell.py](../../tests/integration/uml/zephyr/shell.py)、[bluez/test_uml_bluez.py](../../tests/integration/uml/bluez/test_uml_bluez.py) 和 [nuttx/test_btsak.py](../../tests/integration/uml/nuttx/test_btsak.py)。

## 无线条件

在 `topo.start()` 之前添加干扰源并设置衰减。下例在仿真时间第 1 s 到第 2 s 运行一个突发干扰源，它到扫描端的衰减为 80 dB。其他路径使用 60 dB。

```python
from bsworld.interference import StaticAttenuation

scanner = topo.add_controller()
jammer = topo.add_burst_interference(
    center_freq_mhz=2402.0,
    power_dbm=10.0,
    windows=[(1_000_000, 2_000_000)],
)
topo.set_channel_attenuation(
    default_db=60.0,
    static_paths=[StaticAttenuation(tx=jammer, rx=scanner, attenuation_db=80.0)],
)
```

- `windows` 是 `(start_us, end_us)` 对的列表。不设置时，干扰源在整个运行期间都处于活动状态。
- 路径端点可以是 Controller、干扰源或 PHY 设备编号。每条路径只有一个方向，从 `tx` 到 `rx`。
- `timed_paths` 接受 `TimedAttenuation` 值，用于随时间变化的衰减。`extra_db` 给所有路径叠加损耗，`matrix_file` 则改为传入原生衰减矩阵。
- `topo.add_wlan_interference()` 模拟 WLAN 流量，`topo.add_playback_interference()` 回放录制内容。

取值范围和文件格式见 [BS2G4PHY](../../components/bs2g4phy/README.md#configure-path-attenuation-and-interference)。

## 示例

- [BlueZ](../../tests/integration/uml/bluez/test_uml_bluez.py)：两个 Guest 向一个 Bumble 观察者广播。
- [NuttX BTSak](../../tests/integration/uml/nuttx/test_btsak.py)：定向干扰阻断两个扫描端之一，直到干扰结束。
- [BabbleSim 抓包](../../tests/integration/babblesim/test_hci_snoop.py)：不带 Host 协议栈的原始 H4 流量。
