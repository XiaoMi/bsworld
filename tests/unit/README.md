# BSWorld unit tests

These tests cover `src/bsworld`: registration, lifecycle and cleanup, radio endpoint mapping, artifact isolation and UML scheduling. They need no BabbleSim build or UML kernel. Run them with `pytest tests/unit`.

- Put a new test in the directory of the `src/bsworld` package it exercises.
- Check that a rejected registration or Guest start leaves the topology usable.
- Assert one observable behavior per test.
- Use small deterministic fakes for processes, clocks and the radio. Tests that start a native PHY belong in `tests/integration`.
- Derive expected protocol values and file contents independently of the implementation where practical.
