# 日志与抓包

[English](../artifacts.md) | 简体中文

每个测试都有独立的日志和抓包，因此可以从 Host 的控制台出发，经 HCI 一直追查到仿真空口。

## 输出目录

pytest 在会话开始时打印本次运行的目录。

```text
[bsworld] log dir: /tmp/run-<timestamp>/<uid>
```

根目录默认为 `/tmp`，可用 `--out-dir` 或环境变量 `OUT_DIR` 修改。`RUN_UID` 设置 `<uid>`，不设置时随机生成。同一会话的所有 pytest-xdist worker 共用这个运行目录。

每个用例写入运行目录下的 `log/<去掉 .py 的测试文件路径>/<用例名>/`。例如，`tests/integration/uml/nuttx/test_btsak.py::test_bumble_scans_nuttx_advertising` 生成：

```text
/tmp/run-<timestamp>/<uid>/log/tests/integration/uml/nuttx/test_btsak/test_bumble_scans_nuttx_advertising/
├── bsworld.log
├── babblesim/
│   ├── phy.log
│   └── ellisys.bttrp
├── uml/nuttx/
│   ├── nuttx.log
│   ├── hci0.snoop
│   └── radio0.pcapng
└── bumble/scanner/
    ├── hci1.snoop
    └── radio1.pcapng
```

## 文件

| 文件 | 内容 |
|---|---|
| `bsworld.log` | 仿真 ID，每次 Guest 启动的命令、工作目录和 PID，以及进程出错退出等告警，告警后附该进程日志的最后 20 行。时间戳为墙钟时间。 |
| `babblesim/phy.log` | BabbleSim PHY 进程的输出，通常为空。 |
| `babblesim/interf_<id>.log` | PHY 设备编号为 `<id>` 的干扰进程的输出。 |
| `babblesim/ellisys.bttrp` | 用例中所有 Controller 的发送记录，可导入 Ellisys。 |
| `babblesim/att_matrix.txt`、`timed_att_*.txt` | 传给 PHY 的衰减矩阵和时变路径曲线。仅在用例设置了静态或时变路径时生成。 |
| `<log_subdir>/hci<N>.snoop` | Host 与 Controller `<N>` 之间 H4 流量的 BTSnoop 抓包。`<log_subdir>` 默认为 `controllers/hci<N>`。 |
| `<log_subdir>/radio<N>.pcapng` | Controller `<N>` 发送和接收的报文。 |
| `<log_subdir>/<label>.log` | UML Guest 的控制台输出。`<log_subdir>` 默认为 `uml/<label>`（即默认路径为 `uml/<label>/<label>.log`）。 |

BSWorld 为 BTSnoop、PCAPNG 和 UML Guest 的系统时间设置同一个日期零点，默认为 Unix 纪元（1970-01-01 00:00 UTC，即 UTC+8 的 08:00）。如需更改，在运行 pytest 前将 `BSWORLD_START_TIME` 设为带 UTC 偏移的 ISO 8601 日期时间，例如 `2026-12-12T09:30:00+08:00`。Ellisys 抓包以纳秒记录从仿真零点开始的经过时间，内核运行时长从 Guest 启动起算。各格式及打开方式见 [BSController](../../components/bscontroller/README.md#hci-and-radio-captures)。

抓包写入和关闭的顺序见[Controller 抓包时序](../../components/bscontroller/docs/msc.md#capture-and-shutdown)。

要在测试运行时跟踪 Guest 控制台，对其日志文件执行 `tail -f`：

```sh
tail -f /tmp/run-<timestamp>/<uid>/log/tests/integration/uml/nuttx/test_btsak/test_bumble_scans_nuttx_advertising/uml/nuttx/nuttx.log
```

## 排查失败

1. 阅读 pytest traceback。启动阶段的失败会指出出错的阶段或缺失的文件。然后在 `bsworld.log` 中检查 Guest 启动情况，在 `babblesim/phy.log` 中检查 PHY。
2. 在 Guest 控制台日志中查看 Host 最后报告的状态，以及 `wait_log()` 等待的那一行。
3. 在 `hci<N>.snoop` 中检查 Host 命令和 Controller 事件。
4. 在 `radio<N>.pcapng` 中检查某个 Controller 发送和接收的内容，在 `ellisys.bttrp` 中查看各 Controller 的时间线。
5. 无线路径不符合预期时，对照 `att_matrix.txt` 和 `timed_att_*.txt` 中的设备编号、方向和时间。

清理阶段会删除 BabbleSim 状态目录和 Unix socket。日志目录中的所有内容都会保留。
