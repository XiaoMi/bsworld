# BSClock

BSClock runs Python `asyncio` applications on simulation time. Use it to test a timer-driven service, a protocol host, or a simulator control loop with an application-supplied clock. With a BabbleSim device clock, the Python loop can share the same simulation timeline as native radio participants.

## Install the Python package

Use Linux and Python 3.11 or newer.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install bsclock
```

## Verify the installation

The timer sample checks that an asyncio callback and sleep complete at the expected times on an application-supplied clock.

Download [timers.py](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/samples/timers.py) or use `samples/timers.py` from the source distribution.

```sh
python timers.py
```

```text
Callback at 2000 us
Sleep completed at 5000 us
```

## Share time with a BabbleSim PHY

The BabbleSim sample starts a PHY with a time-only participant. After the first grant, it runs an asyncio timer on the PHY's timeline.

Follow the [native PHY setup](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#build-the-native-phy) to build BabbleSim with the BLE modem and default `NtNcable` channel.

Download [babblesim_clock.py](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/samples/babblesim_clock.py) or use `samples/babblesim_clock.py` from the source distribution. It also needs BS2G4PHY.

```sh
python -m pip install bs2g4phy
export BSIM_OUT_PATH="$HOME/babblesim/build"
python babblesim_clock.py
```

```text
First PHY grant at 0 us
Sleep completed at 5000 us
PHY log: babblesim-clock-logs/phy.log
```

## API Reference

Import `SimulationClock`, `SimulationEventLoop` and `DEFAULT_MAX_STEP_US` from `bsclock`. Clock timestamps and step sizes are integer microseconds. The standard asyncio timer interface uses seconds.

### SimulationClock

`SimulationClock` is a protocol that an application-supplied clock can implement by providing these members.

| Member | Use |
| --- | --- |
| `now_us: int` | Current absolute simulation time in microseconds. |
| `def advance_to_us(self, target_us: int) -> int` | Advance to an absolute simulation time, update `now_us`, and return the granted timestamp. A clock backed by another simulator may block while it waits for the grant. |

`loop.time()` reads `now_us` while the clock is bound and returns it in seconds. `advance_to_us()` must return a value greater than the time before the call. Otherwise the loop raises `RuntimeError('simulation clock did not advance')`.

With `bs2g4phy.PhySimulation`, reserve the clock with `simulation.add_clock()`. Start the PHY, connect your other participants, and call `await simulation.synchronize()` to obtain the first grant. Bind the clock after synchronization and unbind it before the simulation closes.

### SimulationEventLoop

Pass `SimulationEventLoop` as the loop factory to `asyncio.Runner`. Use `functools.partial` to set constructor arguments. Bind your clock with `loop.bind_clock(clock)` and call `loop.unbind_clock()` before the clock closes.

```python
import asyncio
import functools

from bsclock import SimulationEventLoop

with asyncio.Runner(loop_factory=functools.partial(SimulationEventLoop, max_step_us=100)) as runner:
    runner.run(main(runner.get_loop()))
```

```text
SimulationEventLoop(max_step_us=DEFAULT_MAX_STEP_US, *, realtime=False, on_idle=None)
```

While a clock is bound, the loop dispatches ready callbacks and I/O at the current simulation time before advancing the clock. When idle, it advances toward the next timer deadline in steps of at most `max_step_us`. With no pending timer, it still advances by `max_step_us` on each idle iteration. As a result, simulation time passes while a task waits on I/O, a future, or a thread. Because that wait lasts a variable amount of wall time, work in threads or executors (such as `asyncio.to_thread()`) and waits on external I/O make a run nondeterministic.

| Parameter | Use |
| --- | --- |
| `max_step_us` | Positive maximum idle step in integer microseconds. `DEFAULT_MAX_STEP_US` is 1,000 µs. |
| `realtime` | With `True`, the loop waits for wall time to reach each target before advancing the clock, and handles I/O that becomes ready during the wait at the current simulation time. With the default `False`, it advances without waiting for wall time. |
| `on_idle` | Optional synchronous callback of type `Callable[[int \| None], bool]`. See [idle scheduling](https://github.com/XiaoMi/bsworld/tree/main/components/bsclock#schedule-work-before-advancing-time). |

| Member | Use |
| --- | --- |
| `clock: SimulationClock \| None` | Bound clock, or `None` while the loop uses wall time. |
| `max_step_us: int` | Configured maximum idle step in microseconds. |
| `def bind_clock(self, clock: SimulationClock) -> None` | Bind a clock before scheduling application timers. Raises `RuntimeError` if a clock is already bound or there are active timers. |
| `def unbind_clock(self) -> None` | Resume at wall-clock speed from the current simulation time. Pending timers keep their deadlines. |
| `def time(self) -> float` | Return the current loop time in seconds. Use this as the base for absolute timer deadlines. |
| `def run_forever(self) -> None` | Run the event loop until stopped. If an exception escapes the loop while a clock is bound, the loop cancels pending timers, unbinds the clock, and propagates the exception. |

#### Timer deadlines

```python
def call_at(
    self, when: float, callback: Callable[..., Any], *args: Any,
    context: Context | None = None,
) -> asyncio.TimerHandle: ...
```

`when` is an absolute timestamp in seconds on the loop's clock. Pass any callback arguments through `args` and an optional `contextvars.Context` through `context`. The returned handle can cancel the callback.

While a simulation clock is bound, align deadlines to integer microseconds. The same precision applies to delays passed to `loop.call_later()` and `asyncio.sleep()`. The loop tolerates floating-point roundoff and raises `ValueError` for deadlines between ticks.

#### Schedule work before advancing time

`on_idle(deadline_us)` runs before an idle wait or clock advance when asyncio has no ready callbacks or I/O. `deadline_us` is the next timer's absolute simulation deadline in microseconds, or `None` when the loop has no bound clock or pending timer.

Return `True` after scheduling ready work so it can run at the current time. Return `False` to let the loop continue its usual wait or advance.

## Develop from source

Install the package and its test tools from `components/bsclock` in the repository checkout.

```sh
python -m pip install -e '.[test]'
```

Run the tests and build the distributions.

```sh
python -m pytest
python -m build
```

## License

Licensed under the [Apache License 2.0](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/LICENSE).
