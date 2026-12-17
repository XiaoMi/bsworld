# Simulation architecture

English | [简体中文](zh-CN/architecture.md)

Follow topology startup, time grants and Host traffic in the [BSWorld sequence diagrams](msc/bsworld.md).

A BSWorld test runs pytest on wall time. `topo.run(main)` runs `main()` in the simulation thread. The thread uses an `AsyncioSimulationEventLoop` driven by its `bsclock.BabbleSimClock`. Each Controller has its own thread and uses its radio endpoint as its clock. The Controllers, the simulation thread's clock and the interference sources are participants of one BabbleSim PHY, which grants execution to one participant at a time.

| Owner | Runs or owns |
| --- | --- |
| Test thread | Topology setup and teardown, pytest fixtures and results |
| Simulation thread | Radio session, `main()`, simulation timers and calls to Hosts |
| Controller thread | Link Layer, HCI and radio, plus the Bumble Host or the UML Guest scheduler and Virtio backends |
| UML Guest process | Guest kernel, Bluetooth Host stack and test tools |
| PHY process | Time grants, RF transactions, channel model and interference |

`main()` drives each Host through messages to its Controller's thread.

<div align="center"><img src="images/babblesim_arch.svg" alt="Bumble runs in the Controller thread and a UML Guest runs in its own process. The simulation thread and the Controllers share the BabbleSim PHY." width="80%"></div>

## Timing

Calls from `main()` wait in the Controller's inbox until its next poll. HCI from a Host on the Controller's loop reaches the Controller at once. [BSController](../components/bscontroller/README.md) describes the in-thread Host API.

The Controller runs due work before a radio request and when a transaction pauses. See [how the PHY pauses radio work for a timer](msc/bsworld.md#controller-radio-yields-at-timer-deadlines).

## UML Guests

A Guest boots from the read-only root filesystem. `/init` mounts writable runtime directories and starts a shell on the Virtio console. The Virtio Bluetooth backend in the Controller thread exchanges HCI packets with the Guest's `hci0`.

The Controller drives its Guest through UML's `time-travel=ext` socket and holds its PHY grant while the Guest runs. See [guest HCI delivery and clock grants](msc/bsworld.md#uml-exchanges-hci-with-a-controller) for device service before wakeup, UPDATE handling and interrupt acknowledgments.

BSWorld derives each Guest's random seed from its label and passes it to the kernel as `UML_RANDOM_SEED`.

## Startup and shutdown

BSWorld supplies the scenario and manages Host lifecycles. `RadioSession` reserves PHY endpoints for the Controllers and the test clock, starts the workers and synchronizes the clock. The simulation thread opens and closes the session around `main()`, keeping workers available for Host cleanup. [Topology lifecycle](msc/bsworld.md#topology-lifecycle)
