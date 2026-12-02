# BSUML sample

User Mode Linux (UML) runs a Linux kernel as an ordinary process. In `time-travel=ext` mode, the kernel's clock moves only when an external calendar lets it, so a program can run a guest on simulation time. [virtio_console_shell.py](virtio_console_shell.py) is such a program, built on BSUML. It boots a guest whose shell console is a Virtio console, types `date`, `sleep 5` and `echo` into it, and prints the output. The script is the only other participant, so the guest's clock jumps to each time it asks for, and `sleep 5` finishes at once.

## Set up

Use x86_64 Linux and Python 3.11 or newer. UML needs `ptrace`; inside a container, allow it in the seccomp profile.

Create a virtual environment and install BSUML.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install bsuml
```

In a checkout of the BSWorld repository, install it from `components/bsuml` instead.

```sh
python -m pip install -e components/bsuml
```

Install the kernel build tools: `gcc`, `make`, `flex`, `bison` and `bc`. Then fetch the Linux source.

```sh
git clone --depth=1 https://github.com/torvalds/linux.git
cd linux
```

Start from the UML default configuration, and enable time travel, Virtio devices over vhost-user, and the Virtio console.

```sh
make ARCH=um defconfig
scripts/config --enable UML_TIME_TRAVEL_SUPPORT --enable VIRTIO_UML --enable VIRTIO_CONSOLE
make ARCH=um olddefconfig
```

Build the kernel. It is the `linux` executable in the source directory.

```sh
make ARCH=um -j"$(nproc)" linux
cd ..
```

## Run the sample

Pass the kernel to the sample. The guest mounts your root filesystem read-only and runs `/bin/sh` from it.

```sh
python virtio_console_shell.py linux/linux
```

```text
guest| /bin/sh: 0: can't access tty; job control turned off
guest| # date -u +%T
guest| 00:00:00
guest| # sleep 5
guest| # date -u +%T
guest| 00:00:05
guest| # echo done
guest| done
5.004 s of simulation time in 0.036 s of wall-clock time
```

The guest's clock starts at 2026-01-01 00:00:00 UTC, and the wall-clock time varies. For a kernel built for another architecture than your system, such as a 32-bit one, pass a root filesystem for it with `--rootfs`.

## How it works

The sample is a calendar, one device and a small scheduling loop.

| Part | Role |
| --- | --- |
| `TimeTravelCalendar` | Answers the kernel on the `time-travel=ext` socket. The guest asks to run at a time, and the sample decides when. |
| `VirtioConsole` | A `VhostUserBackend` that implements `GuestDevices`. The kernel attaches it with `virtio_uml.device=<socket>:3`, and `console=hvc0` makes it the shell's console. Guest output arrives on the transmit queue; typed commands fill the buffers the guest posts on the receive queue. |
| Scheduling loop | When the shell shows its prompt, type the next command. Otherwise, move simulation time to `calendar.next_ns`, the guest's next turn. Then `service_idle()` delivers the console interrupt, and `resume()` runs the guest until it waits again. |

`resume()` gives the guest a FREE_UNTIL limit 1 ms after its turn. Before that time the guest handles its own timers without asking, which is safe here because nothing else runs. When the commands are done, the sample stops the kernel and then closes the calendar: UML panics when the calendar socket closes while it runs.

## Test

The BSUML tests play the kernel's side of the time-travel and vhost-user sockets, so they need no kernel. Install the test tools from `components/bsuml` in the repository checkout and run them.

```sh
python -m pip install -e '.[test]'
python -m pytest
```

The sample checks the whole path with a real kernel. It exits with an error if the guest fails, stops without finishing, or does not yield within `UML_TIMEOUT` (60 seconds of wall-clock time).
