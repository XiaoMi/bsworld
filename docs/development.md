# Development

English | [简体中文](zh-CN/development.md)

Set up the checkout and BabbleSim as in the [README](../README.md#install), and run the commands from the repository root with `.venv` active.

## Tests

| Suite | Command | Requires |
|---|---|---|
| BSWorld unit tests | `pytest tests/unit` | Nothing else |
| BabbleSim integration | `pytest tests/integration/babblesim -n auto` | `BSIM_OUT_PATH` |
| UML Host suites | `pytest tests/integration/uml --require-integration -n auto` | The [UML environment](../tests/integration/uml/README.md) |
| All integration tests | `pytest tests/integration --require-integration -n auto` | Both of the above |
| Components | `pytest` in `components/<name>` | See [BS2G4PHY](../components/bs2g4phy/README.md#develop-from-source), [BSClock](../components/bsclock/README.md#develop-from-source), [BSController](../components/bscontroller/README.md#develop-from-source) and [BSUML](../components/bsuml/README.md#develop-from-source) |

Without `--require-integration`, a UML test whose kernel, root filesystem or Host program is missing is skipped. With it, any skipped integration test fails the run.

BSWorld's Guest adapter, its Virtio Bluetooth and console devices, and its scheduling on the BabbleSim clock are in [src/bsworld/uml](../src/bsworld/uml). The time-travel calendar and the vhost-user backend are in [BSUML](../components/bsuml/README.md). Their unit tests run without a kernel: `pytest tests/unit/uml` (covering `GuestRuntime` with device doubles as well as direct tests for `GuestVirtio` and `TimeTravelScheduler`), and `pytest` in `components/bsuml` (testing `TimeTravelCalendar` and `VhostUserBackend`).

Measure unit-test coverage of `src/bsworld` with branch coverage:

```sh
pytest --cov=bsworld tests/unit
```

For a change to scheduling, radio behavior, Host setup or topology lifecycle, run the affected integration suites as well as the unit tests.

## Code style

Ruff checks and formats all Python in the repository. Its version is pinned in `pyproject.toml`.

```sh
ruff check .
ruff format --check .
```

To fix import order and formatting:

```sh
ruff check --select I --fix .
ruff format .
```

The line limit of 88 characters also applies to comments and strings, so wrap prose by hand.

## Documentation

These guides have a Chinese edition, which must change in the same pull request as the English one:

| English | Chinese |
|---|---|
| `README.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `THIRD_PARTY_NOTICES.md` | `docs/zh-CN/` |
| `docs/*.md` | `docs/zh-CN/` |
| `docker/README.md`, `tests/integration/uml/README.md` | `README.zh-CN.md` in the same directory |

All other documentation, including everything under `components/`, is English only.

When changing an interface or message order, check the relevant [sequence diagrams](msc/bsworld.md). Component READMEs explain how to call the API, including parameters, defaults and runnable examples. Link from the workflow in the README to its diagram. Introduce the scenario and its owner, show the entry points and link to definitions for field and packet details.

Keep each protocol exchange in the diagram of the component that owns it. Cross-module diagrams show when BSWorld uses that exchange and link to the component diagram. Check the sequence against the code and tests and preview the edited Mermaid block.

Read [Simulation architecture](architecture.md) when changing scheduling or resource ownership.

## CI

Pull requests to `main` and pushes to `main` run the aggregated `CI` workflow (`Checks`, `BS2G4PHY`, `BSClock`, `BSController`, `BSUML`, `BSWorld`) plus the standalone `PyPI` packaging workflow.

| Workflow | Runs |
|---|---|
| `Checks` | Ruff lint and format checks over the repository |
| `BS2G4PHY` | BS2G4PHY unit tests, then its integration tests on BabbleSim. Uploads the reports as `bs2g4phy-results-<run-id>-<attempt>` for 14 days. |
| `BSClock` | BSClock unit tests, then its integration tests on BabbleSim. Uploads the reports as `bsclock-results-<run-id>-<attempt>` for 14 days. |
| `BSController` | BSController lint and unit tests, its HCI and Link Layer tests on BabbleSim, and its Bumble samples. Uploads the reports as `bscontroller-results-<run-id>-<attempt>` for 14 days. |
| `BSUML` | BSUML unit tests, then the sample on the runner's root filesystem, with a UML kernel the workflow builds from a pinned Linux revision |
| `BSWorld` | `tests/unit`, then builds the Docker image and runs `tests/integration` in it. Uploads the reports, logs and captures as `bsworld-results-<run-id>-<attempt>` for 14 days. |
| `PyPI` *(standalone)* | Builds the component distributions and runs `twine check --strict`, then installs all the wheels into one clean environment, runs `pip check` and imports each package |

The workflows that run on BabbleSim build it with `.github/actions/babblesim`, which caches the build for each `components/babblesim.xml`.

## Releases

A published GitHub release acts on its tag.

| Tag | Result |
|---|---|
| `bs2g4phy-v<version>` | Publishes `bs2g4phy` to PyPI |
| `bsclock-v<version>` | Publishes `bsclock` to PyPI |
| `bscontroller-v<version>` | Publishes `bscontroller` to PyPI |
| `bsuml-v<version>` | Publishes `bsuml` to PyPI |
| `v<version>` | Adds the tag to the Docker image that CI built for the tagged commit |

A component tag must match `version` in that component's `pyproject.toml`, and the package publishes from the `pypi-<package>` environment. PyPI rejects a version that already exists, so raise the version before releasing a change to a component's code or README. BSClock depends on BS2G4PHY, and BSController on both: publish a new BS2G4PHY before the BSClock that needs it, and both before such a BSController.

A `v<version>` release needs the `sha-<commit>` image, which exists once CI has passed for that commit on `main`.
