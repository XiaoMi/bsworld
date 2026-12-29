# BSClock

BSClock schedules callbacks on an integer microsecond timeline. `SimulationEventLoop` drives the clock and timer queue. `AsyncioSimulationEventLoop` uses the same scheduler to run Python `asyncio` tasks and I/O. `BabbleSimClock` supplies time from a [BabbleSim](https://babblesim.github.io/) PHY through [BS2G4PHY](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy). A scheduler of your own can supply time by implementing `SimulationClock`.

## Install the Python package

Use Linux and Python 3.11 or newer.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install bsclock
```

## Run integer timers

Use [integer_clock.py](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/samples/integer_clock.py) for a synchronous example. It schedules two callbacks, advances the clock in bounded steps and dispatches due callbacks at each new tick.

```sh
python samples/integer_clock.py
```

## Run asyncio on your own scheduler

A discrete-event scheduler supplies the loop's time by implementing `SimulationClock`. Its `advance_to_us()` runs the scheduler's own events up to the target, then grants the target. The sample schedules a callback with `call_at_us()`, runs an event in the external scheduler, and uses a standard `asyncio.sleep()` on the same timeline.

Download [asyncio_custom_clock.py](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/samples/asyncio_custom_clock.py) or use `samples/asyncio_custom_clock.py` from the source distribution.

```sh
python asyncio_custom_clock.py
```

```text
Callback at 2000 us
Scheduler event at 3000 us
Sleep completed at 5000 us
```

## Run on a BabbleSim PHY

The BabbleSim sample starts a task that waits for an integer deadline with `sleep_until_us()` and concurrently waits with `asyncio.sleep()`. Both use the same PHY clock. Follow the [native PHY setup](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#build-the-native-phy) to build BabbleSim with the BLE modem and default `NtNcable` channel.

Download [babblesim_clock.py](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/samples/babblesim_clock.py) or use `samples/babblesim_clock.py` from the source distribution.

```sh
export BSIM_OUT_PATH="$HOME/babblesim/build"
python babblesim_clock.py
```

```text
First PHY grant at 0 us
asyncio.sleep() completed at 2000 us
sleep_until_us() completed at 5000 us
PHY log: babblesim-clock-logs/phy.log
```

## API Reference

Import the clocks and both loop classes from `bsclock`. Clock timestamps and step sizes are integer microseconds. `AsyncioSimulationEventLoop` converts the standard asyncio timer interface between seconds and microseconds using `MICROSECONDS_PER_SECOND` (1,000,000).

### SimulationClock

An application-supplied clock implements the `SimulationClock` protocol with these members.

| Member | Use |
| --- | --- |
| `now_us: int` | Current absolute simulation time in microseconds. |
| `def advance_to_us(self, target_us: int) -> int` | Advance to an absolute simulation time, update `now_us`, and return the granted timestamp. A clock backed by another simulator may block while it waits for the grant. |

When `SimulationEventLoop.idle()` requests a positive step, `advance_to_us()` must return a value greater than the time before the call; otherwise the loop raises `RuntimeError('simulation clock did not advance')`. Direct `advance_to_us()` calls on clocks that support it (such as `BabbleSimClock`) may accept the current timestamp (`target_us == now_us`).

### BabbleSimClock

A `BabbleSimClock` is a BabbleSim PHY participant that only waits. Reserve its endpoint with `simulation.add_device()` before the PHY starts and pass it to `BabbleSimClock(endpoint, step_timeout_seconds=bs2g4phy.BSIM_IO_TIMEOUT_SECONDS)`. Inside the simulation, use `clock.connect()` to join the clock. If joining participants serially, connect them in PHY device ID order. Wait for registration with `simulation.synchronize()`, then take the first grant at time 0 with `clock.synchronize()`. `advance_to_us(target_us)` blocks the calling thread until the PHY grants the target, for at most `step_timeout_seconds` of wall time, and updates `now_us`. Stop the loop running on the clock before `clock.close()`, since the PHY waits for every participant that is still connected. Give each other participant whose I/O blocks its own thread. See [how the clock obtains a PHY grant](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/docs/msc.md#run-on-a-babblesim-grant).

### SimulationEventLoop

Construct `SimulationEventLoop(clock, max_idle_step_us=DEFAULT_MAX_IDLE_STEP_US)` to drive a `SimulationClock` synchronously. Schedule and dispatch callbacks from the same thread. Use `now_us` for the current tick and `clock` for the clock supplying time. See [how the integer timer sample advances and runs callbacks](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/docs/msc.md#run-integer-timers-step-by-step).

| Member | Use |
| --- | --- |
| `call_at_us(deadline_us, callback, *args)` | Schedule a callback and return a `SimulationTimer`. Call `cancel()` on the timer to remove it. |
| `next_deadline_us()` | Return the earliest pending deadline, or `None`. |
| `run_due(*, now_us=None)` | Run callbacks due at `now_us` (default `clock.now_us`) in deadline order, with registration order breaking ties. |
| `idle_step_us(timeout_us=None, *, now_us=None)` | Compute the next step from `now_us` (default `clock.now_us`). The pending deadline, `max_idle_step_us` and an optional integer timeout bound the step. |
| `idle(timeout_us=None, *, now_us=None)` | Request one bounded step from the clock starting at `now_us` (default `clock.now_us`). Call `run_due()` to dispatch callbacks at the granted tick. |
| `clear()` | Discard all pending callbacks. |

### AsyncioSimulationEventLoop

An `AsyncioSimulationEventLoop` wraps a `SimulationEventLoop` on one clock. Create it once the clock is ready to grant time, and close it before the clock closes. Do wall-time work such as starting and stopping the simulation before and after the loop runs, or on a plain asyncio loop. Stop tasks while the clock can still advance. If the clock raises, the error propagates out of the loop, and any later wait asks the same clock again.

Pass `AsyncioSimulationEventLoop` with its clock as the loop factory to `asyncio.Runner`. Use `functools.partial` to set constructor arguments.

```python
import asyncio
import functools

from bsclock import AsyncioSimulationEventLoop

with asyncio.Runner(
    loop_factory=functools.partial(AsyncioSimulationEventLoop, clock, max_idle_step_us=100)
) as runner:
    runner.run(main())
```

```text
AsyncioSimulationEventLoop(clock, max_idle_step_us=DEFAULT_MAX_IDLE_STEP_US)
```

The loop dispatches ready callbacks and I/O at the current simulation time before advancing the clock. After each poll, due timers join the end of the ready queue ahead of the I/O callbacks from that poll. When idle, the loop advances toward the next timer deadline in steps of at most `max_idle_step_us`. With no pending timer, it still advances by `max_idle_step_us` on each idle iteration. As a result, simulation time passes while a task waits on I/O, a future, or a thread. Because that wait lasts a variable amount of wall time, work in threads or executors (such as `asyncio.to_thread()`) and waits on external I/O make a run nondeterministic.

| Parameter | Use |
| --- | --- |
| `clock` | The `SimulationClock` the loop runs on. |
| `max_idle_step_us` | Positive maximum idle step in integer microseconds. `DEFAULT_MAX_IDLE_STEP_US` is 1,000 µs. |

| Member | Use |
| --- | --- |
| `clock: SimulationClock` | The clock the loop runs on. |
| `max_idle_step_us: int` | Configured maximum idle step in microseconds. |
| `now_us: int` | The loop's current time in microseconds: `clock.now_us`. A subclass with its own notion of the current time overrides it. |
| `next_deadline_us()` | Return the earliest pending timer tick, or `None`. |
| `when_idle()` | Return a cancellable future that completes after ready callbacks, due timers and polled I/O have run at the current tick. |
| `has_idle_waiters()` | Return whether any idle futures are still pending. |
| `def time(self) -> float` | Return `now_us` in seconds for standard asyncio deadlines. |
| `uses_simulation_time: bool` | Always `True`, read-only: on this loop, simulation time passes while a task waits. A library that does not import BSClock can recognize the loop with `getattr(loop, 'uses_simulation_time', False)`; a nonblocking BS2G4PHY connection refuses requests on it. |

#### Timer deadlines

Use standard asyncio timers and sleeps with float seconds. With `call_at()`, a deadline between ticks rounds up, and a deadline at `loop.time()` is already due. At large simulation times, adjacent microseconds can share the same float representation. With `call_later()` or `asyncio.sleep()`, a positive delay rounds to the nearest microsecond, with a minimum of one microsecond, before it is added to the integer clock. Both APIs share the integer timer queue. Their timer handles report the original deadline in seconds through `when()`. See [How asyncio and integer timers share the queue](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/docs/msc.md#use-integer-and-asyncio-timers-together).

Use `call_at_us(deadline_us, callback, *args, context=None)` or `await sleep_until_us(deadline_us)` when work must run at a specific simulation microsecond. Both take an absolute integer timestamp on the same clock as `now_us`. The loop caps its requested advance at the deadline and makes the work ready when the clock reaches it. If a clock grants a later tick, overdue work runs at the granted tick. `call_at_us()` returns a cancellable `asyncio.Handle`.

```python
loop.call_at_us(loop.now_us + 10, callback)
await loop.sleep_until_us(loop.now_us + 20)
```

#### Pass time another way

Each empty poll with no callbacks or due timers completes at most one `when_idle()` future, in registration order. Its callbacks run at the current tick before I/O that arrived after that poll is processed on the next iteration. See [Idle waiters and time advancement](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/docs/msc.md#drain-current-work-and-advance-when-idle).

When no work or idle waiter is ready, the loop calls `idle(timeout_us)`. `timeout_us` is the remaining time to the next timer in microseconds, or `None` if the timer queue is empty. The default advances the clock by `idle_step_us(timeout_us)`, which honors the queued deadline and caps the step at `max_idle_step_us`. A subclass can override `idle()` to schedule work at the current time or wait on wall time and return early when I/O becomes ready. `io_fileno()` is readable while the loop has I/O ready. Call `super().idle(timeout_us)` to advance the clock as usual.

A subclass can override `_dispatch_idle_work()` to schedule work at the empty poll before `idle()` runs. Call the base hook first to give pending idle futures priority. Return `True` when work was scheduled at the current tick so the next I/O poll runs on the following iteration.

```text
def idle(self, timeout_us: int | None) -> None
def idle_step_us(self, timeout_us: int | None) -> int
def io_fileno(self) -> int
```

```python
import select


class PacedLoop(AsyncioSimulationEventLoop):
    def idle(self, timeout_us):
        # Wait up to 1 ms of wall time for I/O.
        if select.select([self.io_fileno()], [], [], 0.001)[0]:
            return  # Handle the I/O at the current simulation time.
        super().idle(timeout_us)
```

## Develop from source

Install the package and its test tools from `components/bsclock` in the repository checkout.

```sh
python -m pip install -e '.[test]'
```

The command above installs a published `bs2g4phy` from PyPI. To test against the sibling checkout in this repository instead, install it editable first (or alongside):

```sh
python -m pip install -e ../bs2g4phy -e '.[test]'
```

Run the tests and build the distributions.

```sh
python -m pytest
python -m build
```

The tests in `tests/integration` run event loops on real `BabbleSimClock`s. They skip unless `BSIM_OUT_PATH` points to a BabbleSim build with the `ext_2G4_phy_v1`, `ext_2G4_modem_BLE_simple` and `ext_2G4_channel_NtNcable` outputs.

## License

Licensed under the [Apache License 2.0](https://github.com/XiaoMi/bsworld/blob/main/components/bsclock/LICENSE).
