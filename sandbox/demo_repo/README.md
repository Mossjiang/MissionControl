# Sandbox demo repository

This tiny Python repository is the target of the local Jira Mission Control
sandbox. It is copied to `sandbox/.state/demo-repo/` by `sandbox/bootstrap.py`
and seeded as a git repository.

The baseline intentionally has a failing test:

- `src/app.py` defines `RETRY_LIMIT = 0`;
- `tests/test_app.py` expects a retry limit of `3`.

The sandbox tickets (`DEMO-101`, `DEMO-102`, `DEMO-103`) ask the agent to fix
the retry limit. The test stage runs:

```bash
<project-venv>/bin/python -m pytest -q
```

No network or external toolchain is required.
