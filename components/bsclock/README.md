# BSClock

BSClock runs Python `asyncio` on simulation time. The time comes from a clock: `BabbleSimClock` shares the timeline of a [BabbleSim](https://babblesim.github.io/) PHY through [BS2G4PHY](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy), and any discrete-event scheduler of your own can supply one by implementing `SimulationClock`.

## Install the Python package

Use Linux and Python 3.11 or newer.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install bsclock
```

## Run on your own scheduler

A discrete-event scheduler supplies the loop's time by implementing `SimulationClock`. Its `advance_to_us()` runs the scheduler's own events up to the target, then grants the target. The sample schedules a callback with `call_at_us()`, runs an event in the external scheduler, and uses a standard `asyncio.sleep()` on the same timeline.

Download [scheduler.py](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/samples/scheduler.py) or use `samples/scheduler.py` from the source distribution.

```sh
python scheduler.py
```

```text
Callback at 2000 us
Scheduler event at 3000 us
Sleep completed at 5000 us
```

## Run on a BabbleSim PHY

The BabbleSim sample uses `sleep_until_us()` to wait until 5,000 microseconds after the first PHY grant. Follow the [native PHY setup](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#build-the-native-phy) to build BabbleSim with the BLE modem and default `NtNcable` channel.

Download [babblesim_clock.py](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/samples/babblesim_clock.py) or use `samples/babblesim_clock.py` from the source distribution.

```sh
export BSIM_OUT_PATH="$HOME/babblesim/build"
python babblesim_clock.py
```

```text
First PHY grant at 0 us
Sleep completed at 5000 us
PHY log: babblesim-clock-logs/phy.log
```

## API Reference

Import `SimulationClock`, `SimulationEventLoop`, `BabbleSimClock`, `DEFAULT_MAX_IDLE_STEP_US` and `MICROSECONDS_PER_SECOND` from `bsclock`. Clock timestamps and step sizes are integer microseconds. The standard asyncio timer interface uses seconds; `MICROSECONDS_PER_SECOND` (1,000,000) converts between them.

### SimulationClock

An application-supplied clock implements the `SimulationClock` protocol with these members.

| Member | Use |
| --- | --- |
| `now_us: int` | Current absolute simulation time in microseconds. |
| `def advance_to_us(self, target_us: int) -> int` | Advance to an absolute simulation time, update `now_us`, and return the granted timestamp. A clock backed by another simulator may block while it waits for the grant. |

`advance_to_us()` must return a value greater than the time before the call. Otherwise the loop raises `RuntimeError('simulation clock did not advance')`.

### BabbleSimClock

A `BabbleSimClock` is a BabbleSim PHY participant that only waits. Reserve its endpoint with `simulation.add_device()` before the PHY starts and pass it to `BabbleSimClock(endpoint, step_timeout_seconds=bs2g4phy.BSIM_IO_TIMEOUT_SECONDS)`. Inside the simulation, call `clock.connect()`, start the other participants, wait for their registration with `simulation.synchronize()`, then take the first grant at time 0 with `clock.synchronize()`. `advance_to_us(target_us)` blocks the calling thread until the PHY grants the target, for at most `step_timeout_seconds` of wall time, and updates `now_us`. Stop the loop running on the clock before `clock.close()`: the PHY waits for every participant that is still connected. Give each other participant whose I/O blocks its own thread.

### SimulationEventLoop

A `SimulationEventLoop` runs on one clock for its whole life. Create it once the clock is ready to grant time, and close it before the clock closes. Do work that needs wall time, such as starting and stopping the simulation, before and after the loop runs, or on a plain asyncio loop. Stop the work running on the loop while the clock can still advance. If the clock raises, the error propagates out of the loop, and any later wait asks the same clock again.

Pass `SimulationEventLoop` with its clock as the loop factory to `asyncio.Runner`. Use `functools.partial` to set constructor arguments.

```python
import asyncio
import functools

from bsclock import SimulationEventLoop

with asyncio.Runner(
    loop_factory=functools.partial(SimulationEventLoop, clock, max_idle_step_us=100)
) as runner:
    runner.run(main())
```

```text
SimulationEventLoop(clock, max_idle_step_us=DEFAULT_MAX_IDLE_STEP_US)
```

The loop dispatches ready callbacks and I/O at the current simulation time before advancing the clock. When idle, it advances toward the next timer deadline in steps of at most `max_idle_step_us`. With no pending timer, it still advances by `max_idle_step_us` on each idle iteration. As a result, simulation time passes while a task waits on I/O, a future, or a thread. Because that wait lasts a variable amount of wall time, work in threads or executors (such as `asyncio.to_thread()`) and waits on external I/O make a run nondeterministic.

| Parameter | Use |
| --- | --- |
| `clock` | The `SimulationClock` the loop runs on. |
| `max_idle_step_us` | Positive maximum idle step in integer microseconds. `DEFAULT_MAX_IDLE_STEP_US` is 1,000 µs. |

| Member | Use |
| --- | --- |
| `clock: SimulationClock` | The clock the loop runs on. |
| `max_idle_step_us: int` | Configured maximum idle step in microseconds. |
| `now_us: int` | The loop's current time in microseconds: `clock.now_us`. A subclass with its own notion of the current time overrides it. |
| `def time(self) -> float` | Return `now_us` in seconds for standard asyncio deadlines. |
| `uses_simulation_time: bool` | Always `True`, read-only: on this loop, simulation time passes while a task waits. A library that does not import BSClock can recognize the loop with `getattr(loop, 'uses_simulation_time', False)`; a nonblocking BS2G4PHY connection refuses requests on it. |

#### Timer deadlines

Use standard asyncio timers and sleeps with float seconds. With `call_at()`, an absolute deadline between ticks rounds up to the same tick regardless of when it was scheduled. With `call_later()` or `asyncio.sleep()`, a positive delay rounds to the nearest microsecond, with a minimum of one microsecond, before it is added to the integer clock. Both APIs share the integer timer queue. Their timer handles report the original deadline in seconds through `when()`.

Use `call_at_us(deadline_us, callback, *args, context=None)` or `await sleep_until_us(deadline_us)` when work must run at a specific simulation microsecond. Both take an absolute integer timestamp on the same clock as `now_us`. The loop caps its requested advance at the deadline and makes the work ready when the clock reaches it. If a clock grants a later tick, overdue work runs at the granted tick. `call_at_us()` returns a cancellable `asyncio.Handle`.

```python
loop.call_at_us(loop.now_us + 10, callback)
await loop.sleep_until_us(loop.now_us + 20)
```

#### Pass time another way

When nothing is ready at the current time, the loop calls `idle(timeout)`. `timeout` is the remaining time to the next timer in seconds, or `None` if the timer queue is empty. The default advances the clock by `idle_step_us(timeout)`, which honors the queued integer deadline and caps the step at `max_idle_step_us`. A subclass that passes simulation time another way overrides `idle()` and uses `idle_step_us(timeout)` to honor pending timers. It may schedule work at the current time or wait on wall time and return early when I/O becomes ready. `io_fileno()` is readable while the loop has I/O ready. Call `super().idle(timeout)` to advance the clock as usual.

```text
def idle(self, timeout: float | None) -> None
def idle_step_us(self, timeout: float | None) -> int
def io_fileno(self) -> int
```

```python
import select


class PacedLoop(SimulationEventLoop):
    def idle(self, timeout):
        # Wait up to 1 ms of wall time for I/O.
        if select.select([self.io_fileno()], [], [], 0.001)[0]:
            return  # Handle the I/O at the current simulation time.
        super().idle(timeout)
```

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

The tests in `tests/integration` run event loops on real `BabbleSimClock`s. They skip unless `BSIM_OUT_PATH` points to a BabbleSim build with the `ext_2G4_phy_v1`, `ext_2G4_modem_BLE_simple` and `ext_2G4_channel_NtNcable` outputs.

## License

Licensed under the [Apache License 2.0](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/LICENSE).
