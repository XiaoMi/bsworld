# BSClock sequence diagrams

[BSClock](../README.md) runs callbacks at integer microseconds on a caller-supplied clock. The synchronous scheduler owns the timer queue. The asyncio adapter uses that scheduler and lets asyncio execute ready tasks, futures and I/O callbacks. A clock can be a local scheduler or a BabbleSim PHY participant.

## Run integer timers step by step

The integer clock sample starts at 0 µs and schedules callbacks for 2,000 and 3,000 µs. The caller drives `SimulationEventLoop` from one thread. Each iteration asks the clock to advance once with `idle()`, then runs the callbacks due at the granted time with `run_due()`. [Integer clock sample](../samples/integer_clock.py)

```mermaid
sequenceDiagram
    accTitle: Drive integer timers to 2000 and 3000 microseconds
    accDescr: The caller advances one step and checks for due callbacks on each iteration. The first step reaches 1000 microseconds and runs none.
    participant App as Caller
    participant Scheduler as SimulationEventLoop
    participant Clock as SimulationClock

    App->>Scheduler: call_at_us(2000, record)
    Scheduler-->>App: Cancellable timer
    App->>Scheduler: call_at_us(3000, record)
    Scheduler-->>App: Cancellable timer
    loop While next_deadline_us() has a deadline
        App->>Scheduler: idle()
        Scheduler->>Clock: advance_to_us(target_us)
        Clock-->>Scheduler: Update now_us and return granted time
        Scheduler-->>App: Step complete
        Note over Scheduler,Clock: The sample grants 1000, 2000, then 3000 us
        App->>Scheduler: run_due()
        opt At 2000 or 3000 us
            Scheduler->>App: Invoke record()
        end
    end
```

The default `max_idle_step_us` is 1,000 µs, so `run_due()` finds nothing on the first step. `idle_step_us()` also limits the request to the next timer. An optional `timeout_us` limits how far this call to `idle()` may ask the clock to advance, in microseconds from the current tick. If a timer is already due, the step is zero.

`SimulationEventLoop.call_at_us()` accepts an absolute integer timestamp and returns a `SimulationTimer`. At the same deadline, callbacks run in registration order. Use `SimulationTimer.cancel()` to remove one pending callback and `SimulationEventLoop.clear()` to discard all pending work.

A custom `SimulationClock` supplies `now_us` and updates it in `advance_to_us()`. A positive step must advance the clock. If a grant goes past a timer's deadline, the callback runs at the granted tick. A driver can pass `now_us=...` to `idle_step_us()`, `idle()` and `run_due()` to select the tick for that operation. [Clock contract](../README.md#simulationclock) · [Scheduler API](../README.md#simulationeventloop) · [Scheduler source](../src/bsclock/event_loop/_loop.py)

## Use integer and asyncio timers together

`AsyncioSimulationEventLoop` uses the same scheduler for integer timers and standard asyncio timers. Each finite deadline goes into the integer queue. At the deadline, the scheduler invokes the callback registered by the adapter. The adapter then uses `call_soon()` to let asyncio run the user's callback or wake the sleeping task. [Asyncio custom clock sample](../samples/asyncio_custom_clock.py)

```mermaid
sequenceDiagram
    participant App as Task or caller
    participant Adapter as AsyncioSimulationEventLoop
    participant Timers as SimulationEventLoop
    participant Asyncio as Asyncio ready queue
    alt Absolute microseconds
        App->>Adapter: call_at_us() or await sleep_until_us()
        opt sleep_until_us()
            Adapter->>Adapter: Create future and schedule its wake callback
        end
    else Standard asyncio timer in seconds
        App->>Adapter: call_at(), call_later() or positive asyncio.sleep()
        Adapter->>Adapter: Convert seconds to an integer deadline
    end
    Adapter->>Timers: call_at_us(deadline_us, enqueue callback)
    opt Cancel the timer
        App->>Adapter: Cancel returned handle or sleeping task
        Adapter->>Timers: Remove the timer if still queued
        Note over Adapter,Asyncio: Cancel the ready handle if the timer already moved there
    end
    Adapter->>Timers: run_due(now_us=...)
    opt Timer is due and live
        Timers->>Adapter: Invoke the registered enqueue callback
        Adapter->>Asyncio: call_soon(callback) with captured context
        Asyncio->>App: Run callback or resolve sleep future
    end
```

`call_at_us()` and `sleep_until_us()` take absolute integer timestamps. `time()` reports simulation seconds. `call_at()` rounds between ticks up and treats `loop.time()` as due. `call_later()` converts a positive delay to the nearest microsecond, with a minimum of one, before adding it to `now_us`. It schedules a nonpositive delay at the current tick. Float timer handles preserve their deadlines in seconds for `when()`.

Positive infinity creates a timer handle outside the finite deadline queue, and NaN raises `ValueError`. Use integer deadlines when adjacent ticks must remain distinguishable at large timestamps. Awaited work should finish before closing the adapter. `close()` clears timers and idle waiters. [Timer API](../README.md#timer-deadlines) · [Adapter source](../src/bsclock/asyncio_adapter/event_loop.py)

## Drain current work and advance when idle

Each selector iteration begins with a nonblocking I/O poll. Due timers join the tail of the ready queue before the I/O callbacks from that poll. An empty poll without ready callbacks or due timers allows one idle waiter to complete in registration order. Later I/O is handled on a subsequent poll. [Selector source](../src/bsclock/asyncio_adapter/_dispatch.py)

```mermaid
sequenceDiagram
    participant App as Caller
    participant Adapter as AsyncioSimulationEventLoop
    participant Selector as Selector
    participant Timers as SimulationEventLoop
    participant Clock as SimulationClock
    App->>Adapter: when_idle()
    Adapter-->>App: Cancellable future
    Adapter->>Selector: Poll ready descriptors without blocking
    alt Ready callback, due timer or polled I/O
        Adapter->>Timers: Enqueue due timers
        Adapter->>Adapter: Queue polled I/O after due timers
    else Empty current tick
        Adapter->>Adapter: _dispatch_idle_work()
        alt Pending idle future
            Adapter-->>App: Complete one idle future at current tick
        else No idle work
            Adapter->>Adapter: idle(timeout_us)
            Adapter->>Timers: Bound advance using idle_step_us()
            Timers->>Clock: advance_to_us(target_us)
            Clock-->>Timers: Grant new tick
            Adapter->>Selector: Poll again at granted tick
            Adapter->>Timers: Enqueue due timers
        end
    end
    Adapter->>App: Dispatch asyncio ready work
```

For the adapter's `idle(timeout_us)`, the argument is the time remaining to `next_deadline_us()` in microseconds, or `None` with an empty timer queue. The default implementation delegates to the integer scheduler, which also applies `max_idle_step_us`.

`has_idle_waiters()` reports pending idle futures. A subclass extending `_dispatch_idle_work()` calls the base hook first to give those futures priority. A subclass overriding `idle()` can check the bounded step with `idle_step_us()` and wait on `io_fileno()` to let I/O wake the loop at the current tick.

`uses_simulation_time` identifies a loop that can advance while a task waits. External I/O and worker threads can make results depend on host timing. [Adapter extension points](../README.md#pass-time-another-way)

## Run on a BabbleSim grant

`BabbleSimClock` owns a waiting-only PHY endpoint. The application reserves it before starting the simulation and takes its first grant after all participants register. In the sample, `AsyncioSimulationEventLoop` runs `main()` and delegates clock advances to `SimulationEventLoop`. Give blocking participants separate threads. Closing the clock releases its PHY registration. [BabbleSim clock sample](../samples/babblesim_clock.py)

```mermaid
sequenceDiagram
    participant App as Simulation owner
    participant Setup as PhySimulation
    participant Adapter as AsyncioSimulationEventLoop
    participant Timers as SimulationEventLoop
    participant Clock as BabbleSimClock
    participant Endpoint as PhyConnection
    participant PHY as BabbleSim PHY
    App->>Setup: add_device()
    App->>Clock: Construct with reserved endpoint
    Clock->>Endpoint: endpoint.connection()
    App->>Setup: Enter context
    App->>Clock: connect()
    Clock->>Endpoint: connect(timeout)
    App->>Setup: synchronize() after all participants connect
    App->>Clock: synchronize()
    Clock->>Endpoint: wait_sync(now_us)
    Endpoint->>PHY: WAIT
    PHY-->>Endpoint: WAIT_END
    App->>Adapter: Run main()
    loop Each idle advance
        Adapter->>Timers: idle(timeout_us)
        Timers->>Clock: advance_to_us(target_us)
        Clock->>Endpoint: wait_sync(target_us, step_timeout_seconds)
        Endpoint->>PHY: WAIT
        PHY-->>Endpoint: WAIT_END
        Clock-->>Timers: Update now_us and return target_us
    end
    Adapter-->>App: Return main() result
    App->>Adapter: Close the event loop
    App->>Clock: close()
    Clock->>Endpoint: close()
    App->>Setup: Exit context after all participants close
```

`BabbleSimClock.advance_to_us()` accepts nondecreasing targets below `NEVER`. The clock's starting tick is zero and its wait timeout uses wall time. [BabbleSimClock source](../src/bsclock/babblesim.py)

<details>
<summary>Interfaces in this flow</summary>

- `BabbleSimClock`, `BabbleSimClock.dev_id`, `BabbleSimClock.connection`, `BabbleSimClock.now_us`, `BabbleSimClock.step_timeout_seconds`
- `BabbleSimClock.connect`, `BabbleSimClock.synchronize`, `BabbleSimClock.advance_to_us`, `BabbleSimClock.close`

</details>
