# 开发

[English](../development.md) | 简体中文

按 [README](README.md#安装) 准备源码检出目录和 BabbleSim，下面的命令都在仓库根目录、激活 `.venv` 后运行。

## 测试

| 套件 | 命令 | 前提 |
|---|---|---|
| BSWorld 单元测试 | `pytest tests/unit` | 无 |
| BabbleSim 集成测试 | `pytest tests/integration/babblesim -n auto` | `BSIM_OUT_PATH` |
| UML Host 套件 | `pytest tests/integration/uml --require-integration -n auto` | [UML 环境](../../tests/integration/uml/README.zh-CN.md) |
| 全部集成测试 | `pytest tests/integration --require-integration -n auto` | 以上两项 |
| 组件 | 在 `components/<name>` 中运行 `pytest` | 见 [BS2G4PHY](../../components/bs2g4phy/README.md#develop-from-source)、[BSClock](../../components/bsclock/README.md#develop-from-source)、[BSController](../../components/bscontroller/README.md#develop-from-source) 和 [BSUML](../../components/bsuml/README.md#develop-from-source) |

不加 `--require-integration` 时，缺少内核、根文件系统或 Host 程序的 UML 用例会被跳过。加上后，任何集成用例被跳过都会让本次运行失败。

BSWorld 的 Guest 适配层、Virtio Bluetooth 和控制台设备，以及它在 BabbleSim 时钟上的调度位于 [src/bsworld/uml](../../src/bsworld/uml)；time-travel 日历和 vhost-user 后端位于 [BSUML](../../components/bsuml/README.md)。它们的单元测试无需内核即可运行：`pytest tests/unit/uml`（包含用设备替身测试 `GuestRuntime`，以及对 `GuestVirtio` 和 `TimeTravelScheduler` 的直接测试），以及在 `components/bsuml` 中运行 `pytest`（直接测试 `TimeTravelCalendar` 和 `VhostUserBackend`）。

统计单元测试对 `src/bsworld` 的覆盖率，包括分支覆盖率：

```sh
pytest --cov=bsworld tests/unit
```

修改调度、无线行为、Host 环境或拓扑生命周期时，除单元测试外，还要运行受影响的集成套件。

## 代码风格

Ruff 检查并格式化仓库中的所有 Python 代码，版本固定在 `pyproject.toml` 中。

```sh
ruff check .
ruff format --check .
```

修正 import 顺序和格式：

```sh
ruff check --select I --fix .
ruff format .
```

88 字符的行宽限制同样适用于注释和字符串，说明性文字需要手动换行。

## 文档

以下文档有中文版，中文版必须与英文版在同一个 Pull Request 中修改：

| 英文版 | 中文版 |
|---|---|
| `README.md`、`CONTRIBUTING.md`、`SECURITY.md`、`CODE_OF_CONDUCT.md`、`THIRD_PARTY_NOTICES.md` | `docs/zh-CN/` |
| `docs/*.md` | `docs/zh-CN/` |
| `docker/README.md`、`tests/integration/uml/README.md` | 同目录下的 `README.zh-CN.md` |

其他文档只有英文版，包括 `components/` 下的全部文档。

修改接口或消息顺序时，检查对应的[时序图](../msc/bsworld.md)。组件 README 说明 API 的调用方式、参数和默认值，并提供可运行的示例。把相关用法链接到对应时序图。图前说明场景和负责的模块，图中标出 API 入口，字段和报文细节链接到定义。

协议交互由负责该协议的组件时序图说明。跨模块时序图说明 BSWorld 何时使用该流程，并链接到组件时序图。对照代码和测试核查顺序，并预览编辑后的 Mermaid 图。

修改调度或资源归属时，请阅读[仿真架构](architecture.md)。

## CI

针对 `main` 的 Pull Request 和向 `main` 的推送会运行汇总工作流 `CI`（汇总 `Checks`、`BS2G4PHY`、`BSClock`、`BSController`、`BSUML`、`BSWorld` 六项）以及独立的 `PyPI` 打包检查工作流。

| 工作流 | 运行内容 |
|---|---|
| `Checks` | 对整个仓库运行 Ruff 的 lint 和格式检查 |
| `BS2G4PHY` | BS2G4PHY 的单元测试，然后是基于 BabbleSim 的集成测试。将报告上传为 `bs2g4phy-results-<run-id>-<attempt>`，保留 14 天。 |
| `BSClock` | BSClock 的单元测试，然后是基于 BabbleSim 的集成测试。将报告上传为 `bsclock-results-<run-id>-<attempt>`，保留 14 天。 |
| `BSController` | BSController 的 lint 和单元测试、基于 BabbleSim 的 HCI 和链路层测试，以及 Bumble 示例。将报告上传为 `bscontroller-results-<run-id>-<attempt>`，保留 14 天。 |
| `BSUML` | BSUML 的单元测试，然后在 runner 的根文件系统上运行示例；UML 内核由工作流从固定的 Linux 版本编译 |
| `BSWorld` | `tests/unit`，然后构建 Docker 镜像并在其中运行 `tests/integration`。将报告、日志和抓包上传为 `bsworld-results-<run-id>-<attempt>`，保留 14 天。 |
| `PyPI`（独立工作流） | 构建各组件的发行包并运行 `twine check --strict`，然后把所有 wheel 安装到同一个干净环境中，运行 `pip check` 并导入每个包 |

需要 BabbleSim 的工作流通过 `.github/actions/babblesim` 构建它，并按 `components/babblesim.xml` 缓存构建结果。

## 发布

在 GitHub 上发布 release 后，工作流根据其标签执行操作。

| 标签 | 结果 |
|---|---|
| `bs2g4phy-v<version>` | 将 `bs2g4phy` 发布到 PyPI |
| `bsclock-v<version>` | 将 `bsclock` 发布到 PyPI |
| `bscontroller-v<version>` | 将 `bscontroller` 发布到 PyPI |
| `bsuml-v<version>` | 将 `bsuml` 发布到 PyPI |
| `v<version>` | 给 CI 为该标签对应提交构建的 Docker 镜像加上此标签 |

组件标签必须与该组件 `pyproject.toml` 中的 `version` 一致，包从 `pypi-<package>` 环境发布。PyPI 不接受已存在的版本号，所以组件的代码或 README 有改动时，发布前要先升版本号。BSClock 依赖 BS2G4PHY，BSController 依赖这两者：BSClock 需要 BS2G4PHY 的新版本时先发布 BS2G4PHY，BSController 需要它们的新版本时先发布这两个组件。

`v<version>` 发布需要 `sha-<commit>` 镜像。该提交在 `main` 上通过 CI 后，这个镜像才会存在。
