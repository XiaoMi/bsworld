# 仿真架构

[English](../architecture.md) | 简体中文

拓扑启动、时间分配和 Host 通信的执行顺序见 [BSWorld 时序图](../msc/bsworld.md)。

BSWorld 测试中，pytest 运行在墙钟时间上。`topo.run(main)` 在仿真线程中运行 `main()`。该线程使用由其 `bsclock.BabbleSimClock` 驱动的 `AsyncioSimulationEventLoop`。每个 Controller 有自己的线程，并以自己的无线端点作为时钟。各 Controller、仿真线程的时钟和干扰源都是同一个 BabbleSim PHY 的参与者，PHY 每次只让一个参与者执行。

| 归属 | 运行或拥有的内容 |
| --- | --- |
| 测试线程 | 拓扑的建立和清理、pytest fixture 和测试结果 |
| 仿真线程 | `main()`、它的仿真定时器，以及对 Host 的调用 |
| Controller 线程 | 链路层、HCI 和无线电，以及 Bumble Host 或 UML Guest 的调度器和 Virtio 后端 |
| UML Guest 进程 | Guest 内核、蓝牙 Host 协议栈和测试工具 |
| PHY 进程 | 时间分配、射频收发、信道模型和干扰 |

`main()` 通过发往 Controller 线程的消息驱动各 Host。

<div align="center"><img src="../images/babblesim_arch.svg" alt="Bumble 运行在 Controller 线程中，UML Guest 运行在独立的进程中。仿真线程与各 Controller 共用同一个 BabbleSim PHY。" width="80%"></div>

## 时序

`main()` 发出的调用在 Controller 的收件队列中等待，直到 Controller 下一次轮询。Controller 循环上的 Host 发出的 HCI 会立即到达 Controller。线程内 Host 的 API 见 [BSController](../../components/bscontroller/README.md)。

Controller 在无线请求之前和收发暂停时处理到期工作。详见[PHY 如何为定时器暂停无线收发](../msc/bsworld.md#controller-radio-yields-at-timer-deadlines)。

## UML Guest

Guest 从只读根文件系统启动。`/init` 挂载可写的运行时目录，并在 Virtio 控制台上启动 shell。Controller 线程中的 Virtio Bluetooth 后端与 Guest 的 `hci0` 交换 HCI 报文。

Controller 通过 UML 的 `time-travel=ext` socket 推进 Guest 时钟。Guest 运行期间，Controller 持有 PHY 轮次。唤醒前的设备处理、UPDATE 和中断确认顺序见[Guest 的 HCI 交付与时间分配](../msc/bsworld.md#uml-exchanges-hci-with-a-controller)。

BSWorld 根据每个 Guest 的 label 生成随机种子，并以 `UML_RANDOM_SEED` 传给内核。

## 启动与关闭

BSWorld 布置端点并管理 Host 和 Guest 的生命周期，`RadioSession` 管理 PHY 和 Controller worker。[会话启动与关闭时序](../msc/bsworld.md#session-startup-and-shutdown)展示了 BSWorld 如何取得测试时钟，以及如何让 worker 持续运行到 Host 清理完成。
