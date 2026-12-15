# Simulation architecture

English | [简体中文](zh-CN/architecture.md)

A BSWorld test runs pytest on wall time. `topo.run(main)` runs `main()` in the simulation thread. The thread uses an `AsyncioSimulationEventLoop` driven by its `bsclock.BabbleSimClock`. Each Controller has its own thread and uses its radio endpoint as its clock. The Controllers, the simulation thread's clock and the interference sources are participants of one BabbleSim PHY, which grants execution to one participant at a time.

| Owner | Runs or owns |
| --- | --- |
| Test thread | Topology setup and teardown, pytest fixtures and results |
| Simulation thread | `main()`, its simulation timers, and calls to Hosts |
| Controller thread | Link Layer, HCI, radio, and one Host. UML devices and the Guest scheduler run here while the kernel runs in its own process |
| PHY process | Time grants, RF transactions, channel model and interference |

A Bumble Host runs on its Controller's event loop. `main()` reaches a Host only through messages to its Controller's thread.

<div align="center"><img src="images/babblesim_arch.svg" alt="Each Controller and its Host share a thread. The simulation thread and the Controllers share the BabbleSim PHY." width="80%"></div>

## Timing

Calls from `main()` wait in the Controller's inbox until its next poll. HCI from a Host on the Controller's loop reaches the Controller at once. [BSController](../components/bscontroller/README.md) describes the in-thread Host API.

Before a TX, RX or WAIT, the Controller loop runs the work due before the request. A TX or RX can ask the PHY to pause at the next timer deadline. At that pause the Host runs at the corresponding radio time, and the radio resumes or aborts the transaction. Before a TX or RX starts, the work due before it runs at each timer's time, and the radio checks after each that its role still wants the operation. The operation runs only if it does, and a pause ends it once the role does not.

## UML Guests

A Guest boots from the read-only root filesystem. `/init` mounts writable runtime directories and starts a shell on the Virtio console. Virtio Bluetooth carries HCI packets between the Guest's `hci0` and its Controller, in the Controller's thread.

Each Guest's Controller loop drives the Guest's clock through UML's `time-travel=ext` socket. While the Guest waits, BSWorld drains its pending Virtio output, then lets the loop finish ready work at the current microsecond. It delivers the resulting input to the Guest and settles due interrupt acknowledgments before granting `FREE_UNTIL` and `RUN`. The Controller keeps its PHY turn while the Guest runs, so other PHY devices wait until the Guest yields. During a long radio transaction, the PHY pauses the Controller at the Guest's request, so the Guest still runs on time. `FREE_UNTIL` covers at least the current microsecond and can extend to the Controller's next timer or Link Layer action. Before the Guest notifies a device, it reports its time and is held there until simulation time reaches it. An idle Guest stops its scheduler tick, and incoming HCI packets or console input wake it.

BSWorld derives each Guest's random seed from its label and passes it to the kernel as `UML_RANDOM_SEED`.

## Startup and shutdown

BSWorld lays out Controller, clock and interference endpoints, then passes the Controller and clock endpoints to `RadioSession`. The session starts the PHY and Controllers and waits for the first grants.

`main()` closes its Hosts while the Controller loops are still running. The session requests all Controller stops, releases the PHY grant of the simulation thread's clock and joins the workers. Once a Controller stops sending PHY requests, its loop can finish local asynchronous cleanup without another grant. The session then closes the shared PHY. BSWorld finalizes the shared capture and cleans up any remaining Guest processes.

See [Writing tests](writing-tests.md) for Bumble and UML usage.
