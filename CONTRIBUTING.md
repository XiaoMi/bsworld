# Contributing to BSWorld

English | [简体中文](docs/zh-CN/CONTRIBUTING.md)

## Before you start

- Search existing issues before opening a new one.
- Report vulnerabilities privately using the [security reporting process](SECURITY.md).
- Open an issue to discuss the design and scope before starting a substantial architectural change, new backend, or broad API change.
- Small fixes, focused tests, and documentation corrections may be submitted directly as a pull request.
- Follow the [Code of Conduct](CODE_OF_CONDUCT.md) in all project spaces.

## Development setup

Set up a checkout as in the [README](README.md#install). The [Docker image](docker/README.md) runs the integration suites without a local UML setup.

## Making changes

- Keep each change focused on one behavior or problem. Leave unrelated refactoring and generated file changes out of the pull request.
- Keep reusable framework code in `src/bsworld/`. Put Host-specific configuration, build files and scenarios under `tests/`.
- Use standard asyncio APIs, such as `asyncio.sleep()` for waits, in async tests.
- Add or update tests for externally visible behavior and assert the public results where possible.
- Follow the [documentation rules](docs/development.md#documentation), including which guides need a Chinese edition.
- Keep locally compiled binaries, caches, and test logs out of commits.
- Use the Apache-2.0 copyright header from neighboring files for new first-party source, configuration, and scripts. Preserve upstream license headers and update `THIRD_PARTY_NOTICES*` when introducing an external component.

## Validation

Run the [tests](docs/development.md#tests) for the code you changed and Ruff. If you could not run a suite, say so in the pull request.

## Pull requests

- Explain the problem and why the change is needed.
- Describe the resulting behavior and any compatibility implications.
- List the exact validation commands and results.
- Include matching tests and documentation where applicable.
- Identify new dependencies, copied code, generated assets, and license implications.
- Keep credentials, private logs, machine-specific paths, and unrelated binary files out of the pull request.

Reviewers may ask you to split large changes into smaller commits. Write concise, imperative commit messages that describe the change and its effect.

## Developer Certificate of Origin

BSWorld uses the [Developer Certificate of Origin 1.1](https://developercertificate.org/) for contributor certification. Each pull request commit must carry a `Signed-off-by` line with the contributor's real name and email address.

```text
Signed-off-by: Jane Doe <jane@example.com>
```

Use `--signoff` to add the line when creating a commit.

```sh
git commit --signoff
```

To sign an existing local commit, amend it before publishing the pull request.

```sh
git commit --amend --signoff --no-edit
```

The sign-off certifies your agreement to the declaration below.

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
