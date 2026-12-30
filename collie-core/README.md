# Collie Core

Collie Core is the internal Python runtime for the Collie Windows desktop app.
It is launched and managed by the Electron shell in `../collie-ui`; it is not a
standalone public install, CLI, hosted service, or PyPI distribution.

For the product overview, supported alpha capabilities, and user installation
guidance, see the [repository root README](../README.md). Release artifacts are
published only through the Collie project release process.

## Development

Use Python 3.12 for desktop development. From `collie-core/`, create the
fresh environment Electron expects at the repository root. The build helper
verifies the engine wheel, installs dependencies and checks the Collie wheel.
It loads Collie from this source directory during development. Leave
`collie-core` itself uninstalled in this environment.

```powershell
py -3.12 -m venv ..\.venv-next
$python = "..\.venv-next\Scripts\python.exe"
& $python -I ..\tools\build_upstream.py --install --build
& $python ..\tools\check_engine_boundary.py
& $python -m pytest tests -q
& $python -m ruff check collie_core tests
```

The Electron/React shell lives in `../collie-ui` and communicates with this
runtime over localhost WebSocket. When a change affects the IPC contract, also
run its typecheck and production build:

```powershell
cd ../collie-ui
npm run typecheck
npm run build
```

## Architecture

- `collie_core/` contains Collie-owned runtime features: SQLite-backed
  settings and memory, IPC, permissions, providers, services, automations,
  messengers, and the desktop pet.
- [`collie_core/engine/`](collie_core/engine/) adapts the installed
  `nanobot-ai` wheel. `desktop.py` assembles the loop. `turns.py` and
  `lifecycle.py` handle requests. `tool_loader.py` discovers Collie's tools
  and `governance.py` gates execution. Keep changes in the adapter and never
  edit site-packages or add a local `nanobot/` tree.
- Secrets are stored by the Electron shell using OS-protected storage and are
  passed to the managed core process only when required. Do not add tokens to
  source, logs, tests, or documentation.

Read `AGENTS.md` for contributor-specific architecture and testing guidance.

## Engine upgrades

Review the [feature checklist](../docs/engineering/architecture/nanobot-coverage.md)
and [data migration checks](../docs/engineering/architecture/nanobot-data.md).
Update the dependency in `pyproject.toml` together with the reviewed hashes in
`../tools/nanobot-candidate.txt`. On Windows x64 with Python 3.12, run
`& $python ..\tools\build_upstream_lock.py <wheel-directory>` with a fresh
directory of production wheels for the new dependency set. Review all changes
to `../tools/build_upstream_win_amd64_cp312.txt`. Repeat the
clean build and test commands above, then test the packaged application on a
disposable profile. A Git worktree alone does not isolate user history.

The former fork and its upstream-derived test suites are archived in Git at
`e3cd838`. Use `git show e3cd838:collie-core/tests/agent/test_context_builder.py`
to inspect a historical test. Add current desktop contract coverage under
`tests/collie/`. The [source setup](../README.md#from-source-for-developers)
includes the isolated Electron preview command.

## Security and contributions

Report vulnerabilities privately to
[security@heycollie.com](mailto:security@heycollie.com); do not open a public
issue. See [SECURITY.md](./SECURITY.md) and [CONTRIBUTING.md](./CONTRIBUTING.md)
for the reporting and contribution workflows.

## Attribution and license

Collie Core uses [HKUDS/nanobot](https://github.com/HKUDS/nanobot)
and retains MIT attribution for adapted upstream code.
Collie Core is distributed under the MIT License; see `LICENSE` and
`THIRD_PARTY_NOTICES.md` for license and third-party notices.
