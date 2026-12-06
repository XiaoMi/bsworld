# 仿真架构

[English](../architecture.md) | 简体中文

BSWorld 测试中，pytest 运行在墙钟时间上。`topo.run(main)` 在仿真线程中运行 `main()`，该线程有自己的事件循环和 `bsclock.BabbleSimClock`。每个 Controller 有自己的线程，并以自己的无线端点作为时钟。各 Controller、仿真线程的时钟和干扰源都是同一个 BabbleSim PHY 的参与者，PHY 每次只让一个参与者执行。

| 归属 | 运行或拥有的内容 |
| --- | --- |
| 测试线程 | 拓扑的建立和清理、pytest fixture 和测试结果 |
| 仿真线程 | `main()`、它的仿真定时器，以及对 Host 的调用 |
| Controller 线程 | 链路层、HCI、无线电和一个 Host。UML 设备和 Guest 调度器在这里运行，内核在自己的进程中运行 |
| PHY 进程 | 时间分配、射频收发、信道模型和干扰 |

Bumble Host 运行在其 Controller 的事件循环上。`main()` 只能通过发往 Controller 线程的消息访问 Host。

<div align="center"><img src="../images/babblesim_arch.svg" alt="每个 Controller 和它的 Host 共用一个线程。仿真线程与各 Controller 共用同一个 BabbleSim PHY。" width="80%"></div>

## 时序

`main()` 发出的调用在 Controller 的收件队列中等待，直到 Controller 下一次轮询。Controller 循环上的 Host 发出的 HCI 会立即到达 Controller。线程内 Host 的 API 见 [BSController](../../components/bscontroller/README.md)。

在每次 TX、RX 或 WAIT 之前，Controller 循环先运行在该请求之前到期的工作。TX 或 RX 可以请求 PHY 在下一个定时器截止时刻暂停。暂停时，Host 在对应的无线时刻运行，之后无线电继续或中止该次收发。每个无线操作只有在之前到期的工作运行完后其角色仍需要它时才会执行；角色不再需要它时，暂停会结束该操作。

## UML Guest

Guest 从只读根文件系统启动。`/init` 挂载可写的运行时目录，并在 Virtio 控制台上启动 shell。Virtio Bluetooth 在 Guest 的 `hci0` 与其 Controller 之间传递 HCI 报文，这一过程在 Controller 的线程中进行。

每个 Guest 的 Controller 循环通过 UML 的 `time-travel=ext` socket 推进该 Guest 的时钟。每个 Guest 各自调度：仿真时间到达它的请求时，它开始运行，它的 Controller 一直占用 PHY 轮次，所以其他 PHY 设备都不运行，直到它交出控制权。在较长的无线收发过程中，PHY 会在 Guest 的请求时刻暂停该 Controller，因此 Guest 仍能按时运行。在同一微秒到期的多个 Guest 依次运行。空闲的 Guest 会停止调度 tick，收到 HCI 报文或控制台输入时被唤醒。

BSWorld 根据每个 Guest 的 label 生成随机种子，并以 `UML_RANDOM_SEED` 传给内核。

## 启动与关闭

BSWorld 先布置 Controller、时钟和干扰源的端点，再把 Controller 和时钟的端点交给 `RadioSession`。会话启动 PHY 和各 Controller，并等待第一次时间分配。

`main()` 在 Controller 循环仍在运行时关闭它的 Host。会话请求所有 Controller 停止，释放仿真线程时钟持有的 PHY 时间分配，并等待各 worker 结束。Controller 不再发送 PHY 请求后，它的循环无需再次获得时间分配即可完成本地的异步清理。随后会话关闭共享的 PHY。BSWorld 完成共享抓包文件的写入，并清理剩余的 Guest 进程。

Bumble 和 UML 的用法见[编写测试](writing-tests.md)。
