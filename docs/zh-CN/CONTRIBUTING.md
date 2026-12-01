# 为 BSWorld 贡献

[English](../../CONTRIBUTING.md) | 简体中文

## 开始之前

- 提交新 Issue 前，先检索已有的 Issue。
- 按[安全漏洞报告流程](SECURITY.md)私下报告漏洞。
- 大范围架构调整、新后端或大范围 API 变更，请先提交 Issue 讨论设计和范围，再开始修改。
- 小范围修复、针对性测试和文档勘误可以直接提交 Pull Request。
- 在项目的所有交流空间中遵守[行为准则](CODE_OF_CONDUCT.md)。

## 搭建开发环境

按 [README](README.md#安装) 准备源码检出目录。[Docker 镜像](../../docker/README.zh-CN.md)无需本地 UML 环境即可运行集成套件。

## 修改代码

- 每项修改只针对一个行为或问题。无关的重构和生成文件的变更不要放进同一个 Pull Request。
- 可复用的框架代码放在 `src/bsworld/`。特定 Host 的配置、构建文件和测试场景放在 `tests/` 下。
- 异步测试使用标准 asyncio API，例如用 `asyncio.sleep()` 等待。
- 为对外可见的行为新增或更新测试，尽量对公开结果作断言。
- 遵守[文档规则](development.md#文档)，其中说明了哪些文档需要中文版。
- 不要提交本地编译的二进制文件、缓存和测试日志。
- 新增自有源码、配置和脚本时，沿用相邻文件的 Apache-2.0 版权头。保留上游的许可证头，引入外部组件时更新 `THIRD_PARTY_NOTICES*`。

## 验证修改

运行与所改代码相关的[测试](development.md#测试)和 Ruff。如果有套件无法运行，在 Pull Request 中说明。

## 提交 Pull Request

- 说明问题和修改原因。
- 描述修改后的行为和对兼容性的影响。
- 列出实际执行的验证命令和结果。
- 视情况附上相应的测试和文档。
- 说明新增依赖、复制的代码、生成的资源及许可证影响。
- 不要在 Pull Request 中包含凭据、私有日志、机器专用路径和无关的二进制文件。

审查者可能要求把较大的修改拆成多个较小的提交。提交信息使用简洁的祈使句，描述改动及其效果。

## 开发者原创声明

BSWorld 使用[开发者原创声明 1.1](https://developercertificate.org/)（Developer Certificate of Origin，DCO）作为贡献者声明。Pull Request 中的每个提交都必须包含 `Signed-off-by` 行，写明贡献者的真实姓名和邮箱。

```text
Signed-off-by: Jane Doe <jane@example.com>
```

创建提交时用 `--signoff` 添加这一行。

```sh
git commit --signoff
```

要为已有的本地提交签署，在发布 Pull Request 前修改该提交。

```sh
git commit --amend --signoff --no-edit
```

签署即表示你同意下方的声明。

```text
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.
1 Letterman Drive
Suite D4700
San Francisco, CA, 94129

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.

Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```
