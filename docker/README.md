# Docker image

English | [简体中文](README.zh-CN.md)

The BSWorld test image contains BSWorld, BabbleSim, the UML kernel and a Guest root filesystem with every Host program the [UML suites](../tests/integration/uml/README.md) use, all built from the revisions pinned in the [Dockerfile](linux.Dockerfile). It is published as `ghcr.io/xiaomi/bsworld-linux`. CI runs `tests/integration` in this image and publishes every passing commit on `main` as `sha-<commit>`. Because the simulation is deterministic, the same image and test code give the same results locally as in CI, so you can run the integration suites without a local setup, reproduce a CI failure with the image of that commit, or validate a change against every Host before opening a pull request.

## Run the tests

Use [Docker Engine](https://docs.docker.com/engine/install/ubuntu/) on Linux x86_64. The commands below run without `sudo` once your user is in the `docker` group. Add it once, then log out and back in, or run `newgrp docker` in the current shell. Members of this group have root-equivalent access to the host machine.

```sh
sudo usermod -aG docker "$USER"
```

Run the following commands from the repository root. Pull the latest image.

```sh
docker pull ghcr.io/xiaomi/bsworld-linux:latest
```

Create the output directory. The image user may have a different UID from yours, so let every user write to it.

```sh
mkdir -p .cache/docker-results
chmod a+rwx .cache/docker-results
```

Run all integration tests. The run fails if any test is skipped. `.cache/docker-results` receives `pytest.xml` and the [log directories](../docs/artifacts.md).

```sh
docker run --rm \
  --security-opt seccomp=docker/uml-seccomp.json \
  --mount "type=bind,src=$PWD/.cache/docker-results,dst=/output" \
  ghcr.io/xiaomi/bsworld-linux:latest
```

### Test your checkout

Mount the checkout over the image's copy to run its tests with the image's Python packages and Host programs.

Choose the image and the tests, and create the output directory. `TEST_SUITE` can be any test directory, such as `tests/integration/uml/zephyr`.

```sh
TEST_IMAGE="${TEST_IMAGE:-ghcr.io/xiaomi/bsworld-linux:latest}"
TEST_SUITE="${TEST_SUITE:-tests/integration}"
mkdir -p .cache/docker-results && chmod a+rwx .cache/docker-results
```

Run the tests with the checkout mounted read-only at `/workspace`. Logs, captures and `pytest.xml` go to `.cache/docker-results`.

```sh
docker run --rm \
  --security-opt seccomp=docker/uml-seccomp.json \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --mount "type=bind,src=$PWD/.cache/docker-results,dst=/output" \
  --env PYTHONDONTWRITEBYTECODE=1 \
  "$TEST_IMAGE" pytest "$TEST_SUITE" --require-integration -n auto -p no:cacheprovider \
    --out-dir /output --junitxml=/output/pytest.xml
```

The checkout's dependencies must match the image. If pytest reports `ModuleNotFoundError`, or the change touches dependencies, Host programs or the Dockerfile, [build a local image](#build).

Unit tests need neither the seccomp profile nor the output directory. To run Ruff instead, replace `pytest tests/unit -q -p no:cacheprovider` with `ruff check --no-cache .`.

```sh
docker run --rm \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --env PYTHONDONTWRITEBYTECODE=1 \
  "${TEST_IMAGE:-ghcr.io/xiaomi/bsworld-linux:latest}" pytest tests/unit -q -p no:cacheprovider
```

## Image tags

| Tag | Image |
|---|---|
| `latest` | The latest commit on `main` that passed CI |
| `sha-<40-character-commit>` | A commit on `main` that passed CI |
| `v<version>` | A release |
| `dev` | A local build, named `bsworld-linux:dev` |

## Build

Build the image from the checkout when a change touches dependencies, Host programs or the Dockerfile. `BUILD_UID` and `BUILD_GID` set the image user's IDs, and `BUILD_JOBS` sets the build parallelism.

```sh
BUILD_UID="$(id -u)" BUILD_GID="$(id -g)" BUILD_JOBS=4 \
  docker buildx bake -f docker/docker-bake.hcl --load
```

To test with the local image, set `TEST_IMAGE=bsworld-linux:dev`.
