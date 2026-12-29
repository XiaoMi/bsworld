# 编写测试

[English](../writing-tests.md) | 简体中文

BSWorld 测试是异步的 pytest 测试。它为每个蓝牙 Host 配置一个 Controller，各 Controller 共用仿真无线环境，并可按需加入干扰和路径衰减。测试在仿真时间中驱动各 Host 并检查它们的输出。Bumble Host 运行在其 Controller 线程中。UML Host 运行在 Guest 进程中，通过 Virtio Bluetooth 连接到 Controller。

## 测试生命周期

`topo` fixture 为每个测试提供独立的 `BluetoothTopology`。添加 Controller，并按需配置干扰和衰减，然后调用 `await topo.run(main)`。它冻结场景，打开无线会话，按仿真时间运行 `main()`，并在返回前关闭会话。流程见[拓扑生命周期](../msc/bsworld.md#topology-lifecycle)。

在 `main()` 中打开并驱动 [Bumble Host](#bumble-host) 或 [UML Guest](#uml-guest)。每个拓扑运行一次。fixture 在清理阶段等待尚未完成的仿真工作并释放测试资源。

```python
async def test_scan(topo):
    controller = topo.add_controller()

    async def main():
        ...  # 在这里打开并驱动 Host。

    await topo.run(main)
```

在 `main()` 内打开 Host，结果用普通的值传出来。`main()` 只能通过发往 Controller 线程的消息访问 Host；消息何时到达见[仿真时间](#仿真时间)。

如果绕开 `topo` fixture 直接构造 `BluetoothTopology`，请用 `try / finally` 包裹 `run()`，确保被取消时仍等待仿真线程退出并释放进程级日志、信号和活动拓扑占用：

```python
try:
    await topo.run(main)
finally:
    await topo.stop()
```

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
| `inbox_poll_us` | 该 Controller 读取 `main()` 消息的周期，单位为仿真微秒，在它的每个整数倍时刻读取。消息最多等待这么久，Controller 在 PHY 上的每次等待也不会更长。默认为 100,000 µs。 |

## Bumble Host

`open_bumble_host(stack, controller, name)` 在 Controller 的线程中启动一个 Bumble `Device` 作为它的 Host，并返回供 `main()` 使用的 `BumbleHost`。Device 默认使用 Controller 的地址字节，可用 `address` 指定其他地址。`stack` 关闭时 Device 随之关闭。可以用 `config` 传入 Bumble 的 `DeviceConfiguration`。流程见 [Bumble Host 的挂接与关闭](../msc/bsworld.md#bumble-host-attachment)。

`main()` 把需要操作 Device 的函数发给 Controller 线程执行。[跨线程调用时序](../msc/bsworld.md#controller-calls-and-messages)展示了这些函数何时开始执行，以及消息和结果如何返回。

- `await host.call(function, *args)` 运行 `function(device, *args)` 并返回其结果。
- `host.submit(function, *args)` 运行 `function(channel, device, *args)`，并立即返回一个 `RemoteTask`。协程与 `main()` 之间通过 `channel.send()` 和 `task.receive()`、`task.send()` 和 `channel.receive()` 交换消息。`await task` 返回协程的结果或抛出它的异常；取消该任务会取消协程。

返回普通的值。返回到 `main()` 的 Bumble 对象只能再传给之后的调用。

```python
import asyncio
from contextlib import AsyncExitStack

from bsworld.bumble import open_bumble_host

advertiser_controller = topo.add_controller()
scanner_controller = topo.add_controller()


async def first_advertiser(channel, device):
    """在 Controller 线程中运行：扫描到第一个广播设备为止。"""
    found = asyncio.get_running_loop().create_future()

    def on_advertisement(advertisement):
        if not found.done():
            found.set_result(advertisement)

    device.on("advertisement", on_advertisement)
    await device.start_scanning()
    try:
        channel.send("scanning")
        advertisement = await found
        return advertisement.address.to_string(with_type_qualifier=False)
    finally:
        device.remove_listener("advertisement", on_advertisement)
        await device.stop_scanning()


async def main():
    async with AsyncExitStack() as stack:
        advertiser = await open_bumble_host(stack, advertiser_controller, "advertiser")
        await advertiser.call(lambda device: device.start_advertising())
        stack.push_async_callback(advertiser.call, lambda device: device.stop_advertising())
        scanner = await open_bumble_host(stack, scanner_controller, "scanner")
        task = scanner.submit(first_advertiser)
        assert await task.receive() == "scanning"
        return await asyncio.wait_for(task, timeout=10)

address = await topo.run(main)
```

[bumble_peer.py](../../tests/integration/uml/bumble_peer.py) 提供了 UML 套件使用的广播和扫描辅助函数。

## 仿真时间

在 `main()` 和各 Host 中，`loop.time()`、`asyncio.sleep()`、`asyncio.wait_for()` 和 `asyncio.timeout()` 都按仿真时间计算。测试函数自己的事件循环仍使用墙钟时间。

```python
async def main():
    await asyncio.sleep(0.2)  # 200 ms 仿真时间

await topo.run(main)
```

仿真时间的两个推进场景见[测试时钟如何取得 PHY 时间分配](../msc/bsworld.md#test-clock-advances-to-a-timer)和[PHY 如何为定时器暂停无线收发](../msc/bsworld.md#controller-radio-yields-at-timer-deadlines)。

`main()` 和每个 Controller 运行在各自的线程中，各自是 PHY 的一个参与者。线程之间的消息在接收方下一次读取消息时生效：默认最多晚 100 ms 仿真时间，并且每次运行的生效时刻都相同。所以不要指望 Host 立即响应 `main()` 发来的消息，应等待它的回复，或让 Host 自己等待，例如在交给 `submit()` 的协程中等待。Host 自己的定时器总能按时运行，在较长的无线收发过程中也是如此：PHY 会在 Host 的下一个定时器时刻暂停该次收发。

> [!WARNING]
> `main()` 和发给 Host 的函数中都不要执行阻塞操作，也不要把工作放到线程中。`time.sleep()` 等阻塞调用会让所在的事件循环停住，所有参与者随之停住。放进 `asyncio.to_thread()` 的工作不会阻止事件循环继续运行，因此它占用的仿真时间取决于宿主机速度，运行结果不再可复现。

## UML Guest

`UmlGuest` 启动一个 UML 内核，Guest 的 Host 协议栈通过 Virtio Bluetooth 设备连接到 Controller。Guest 中看到的设备是 `hci0`。Controller 线程运行 Guest 的时间调度器和 Virtio 后端。在 `main()` 中用 `async with` 打开 Guest，使它在 `main()` 返回前停止。启动和停止会有意阻塞 Controller 的事件循环，期间仿真时间不推进。流程见[Guest 启动与控制台交互](../msc/bsworld.md#uml-guest-lifecycle-and-console)。

```python
import os
from pathlib import Path

from bsworld.uml import UmlGuest

# 把 Controller 抓包放在 Guest 控制台日志旁边。
controller = topo.add_controller(log_subdir="uml/host")

async def main():
    async with UmlGuest(
        topo,
        controller,
        kernel=Path(os.environ["BSWORLD_UML_KERNEL"]),
        rootfs=Path(os.environ["BSWORLD_UML_ROOTFS"]),
        init="/init",
        label="host",
    ) as guest:
        await guest.wait_log(r"^BSWORLD_UML_READY$")

await topo.run(main)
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
- 超时按 Guest 时钟上的仿真秒计算，超时后抛出 `TimeoutError`。如果 Guest 先退出，`wait_log()` 改为抛出相应的错误。

### Shell 命令

`guest.shell.run(line)` 向 Guest 控制台写入一行，`guest.shell.run_many(lines)` 按顺序写入多行。两者都立即返回：Guest 在其 Controller 线程下一次运行时收到这些行。写入失败会由下一次 `wait_log()` 抛出，或在 `async with` 块结束时抛出。用 `wait_log()` 确认命令的效果。

```python
await guest.shell.run('echo "BSWORLD_$((6 * 7))"')
# 控制台也会回显命令行，所以只匹配 shell 的输出。
await guest.wait_log(r"BSWORLD_42", timeout=5)
```

各 Host 的命令及其等待的输出行写在套件测试中，例如 [zephyr/shell.py](../../tests/integration/uml/zephyr/shell.py)、[bluez/test_uml_bluez.py](../../tests/integration/uml/bluez/test_uml_bluez.py) 和 [nuttx/test_btsak.py](../../tests/integration/uml/nuttx/test_btsak.py)。

## 无线条件

在 `topo.run(main)` 之前添加干扰源并设置衰减。下例在仿真时间第 1 s 到第 2 s 运行一个突发干扰源，它到扫描端的衰减为 80 dB。其他路径使用 60 dB。流程见[衰减和干扰端点如何映射到 PHY](../msc/bsworld.md#radio-conditions-and-endpoint-mapping)。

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
- 路径端点可以是 Controller、干扰源或整数 PHY 设备编号。建议优先直接传入 Controller 或干扰源引用；若使用整数编号，当前分配顺序为：`N` 个 Controller 占用 `0..N-1`，`RadioSession` 为仿真时钟保留 `N`，干扰源随后按注册顺序从 `N+1` 起分配。每条路径只有一个方向，从 `tx` 到 `rx`。
- `timed_paths` 接受 `TimedAttenuation` 值，用于随时间变化的衰减。`extra_db` 给所有路径叠加损耗，`matrix_file` 则改为传入原生衰减矩阵。
- `topo.add_wlan_interference()` 模拟 WLAN 流量，`topo.add_playback_interference()` 回放录制内容。

取值范围和文件格式见 [BS2G4PHY](../../components/bs2g4phy/README.md#configure-path-attenuation-and-interference)。

## 示例

- [BlueZ](../../tests/integration/uml/bluez/test_uml_bluez.py)：两个 Guest 向一个 Bumble 观察者广播。
- [NuttX BTSak](../../tests/integration/uml/nuttx/test_btsak.py)：定向干扰阻断两个扫描端之一，直到干扰结束。
