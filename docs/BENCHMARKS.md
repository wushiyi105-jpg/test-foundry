# References read

Two real references were inspected from source at the recorded commits. No code or full repository
was copied; only mechanisms and data-shape ideas were used. Licenses are recorded below.

## pytest

- Repo: https://github.com/pytest-dev/pytest
- Commit read: `f0b067d1921ab1fcb96aa484aa9ce0574e1fe8c0` (default branch `main` at read time)
- License: MIT
- File read: `src/_pytest/junitxml.py`
- Mechanism adopted: JUnit `testcase` elements carry the test name/class, `failure`/`error` distinction comes from the report phase, and collection errors are represented separately. Test Foundry does not call pytest internals; it executes pytest as a subprocess and parses the JUnit produced by that interface.

What was not copied: pytest's plugin system, XML implementation, test runner or any source code. The JUnit schema is a public interchange format; parsing is implemented in `test_foundry/domain/quality.py`.

## pytest-regressions

- Repo: https://github.com/ESSS/pytest-regressions
- Commit read: `b1e4824befa19d60fb786a259e36208969fa2a49` (default branch `master` at read time)
- License: MIT
- File read: `src/pytest_regressions/data_regression.py`
- Mechanism adopted: a regression check compares a current result to a recorded result and gives a deliberate update path. Test Foundry changes the comparison object: the recorded evidence is a pair of immutable source snapshots plus the same test version's red/green runs.

What was not copied: pytest-regressions' fixture implementation, YAML dumper, data directory conventions, plugin registration or CLI. The test editor and runner are original code.

## Difference statement

Test Foundry is not a fork or a reskin of either project. Its unique combination is:

- import a defect and fixed snapshot as immutable, hash-addressed artifacts;
- model expected behavior as a numbered tree with source lines;
- compare-and-swap test versions instead of overwriting;
- require the **same test version** to produce red on defect and green on fix;
- bind every controlled run to source revision, test version, command and idempotency key;
- expose the assistant as a closed read-tool chain whose proposal must become an editable draft.

The interface is also independent: a paper/charcoal/vermilion test bench, not a pytest terminal or a pytest-regressions fixture page.
