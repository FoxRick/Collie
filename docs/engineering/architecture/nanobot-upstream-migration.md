# Collie Next · Upgrade nanobot without maintaining a permanent fork

**Status** Local branch `codex/nanobot-next` from `6749d5b` now runs
[upstream 0.5.1](https://github.com/HKUDS/nanobot/releases/tag/v0.5.1) by default.
Main, installed profiles and hosted services remain unchanged. The
[cutover review](nanobot-cutover-review.md) separates draft packaging from approval for real accounts.

## Implementation and handoff

| Step | Local implementation | What to verify before promotion |
|---|---|---|
| 1. Engine | `pyproject.toml` and `tools/nanobot-candidate.txt` pin one distribution. The last embedded engine and its supplier tests are in Git at `e3cd838`. | Rebuild from the platform lock. Compare loaded modules, hashes, notices and staged source. |
| 2. Runtime | `engine/desktop.py`, `turns.py`, `providers.py` and `lifecycle.py` adapt direct messages, streaming, cancellation, retries and usage. | Exercise authenticated sign-in, switch, refresh, failure and reconnect with disposable credentials. |
| 3. Tools | `governance.py` authorizes an explicit registry. Host tools retain file, device, connector and child policy. | Check denied and revoked operations leave zero external effects. Check all newly discovered upstream defaults before exposing them. |
| 4. Storage | `profile.py`, `migration.py`, `privacy.py` and `sessions.py` bind the account and own the transition to SQLite. | Rehearse restore on an offline copy. After accepting writes, recover forward. Never point an older build at the active profile. |
| 5. Connections | `connectors.py`, `message_tool.py` and `outbound.py` integrate MCP and delivery. | Test a disposable server, rejected requests, token changes, Phone pairing, disconnection and duplicate sends. |
| 6. Desktop | Electron validates the engine handshake. Renderer controls follow the current connection. | Check preview isolation, saved settings, missing capabilities, reconnect and a clean upgrade. |
| 7. Long-running work | Skills, Dream, Gardener, goal continuation and scheduled tasks keep Collie policy. | Check cancellation, wake, time zones, private history and restart with no duplicate scheduled work. |
| 8. Upgrades | Weekly discovery tests the current and proposed pins on Windows and Linux. Opt-in draft creation uses `NANOBOT_DRAFT_UPGRADES`. | Review the diff, regenerate the production lock, build offline and obtain fresh evidence. Never merge by version alone. |
| 9. Review | `tools/audit_nanobot_cutover.py` records a Windows package digest. | Attach the twelve reports to that digest, require full audit success, then pilot before changing channels. |

### Local build sequence on Windows

Run from this worktree in PowerShell with Python 3.12, Git, Node and the UI dependencies installed.
Use fresh virtual environments. Build from a clean commit for accurate provenance.

```powershell
python -m venv .venv-next
$py = ".venv-next/Scripts/python.exe"
& $py -I tools/build_upstream.py --install --build
& $py -I tools/test_nanobot_upgrade_desktop.py
& $py -I tools/test_nanobot_profile.py
& $py -I tools/test_nanobot_migration.py
& $py tools/check_engine_boundary.py
Push-Location collie-core
../.venv-next/Scripts/python.exe -m pytest tests -q
Pop-Location
python -m venv .venv-next/release
.venv-next/release/Scripts/python.exe -I tools/build_upstream.py --install --production
$env:COLLIE_NEXT_VENV = "release"
Push-Location collie-ui
npm.cmd run typecheck
npm.cmd run build
npm.cmd run provenance:write
npm.cmd run stage:core
npm.cmd run smoke:packaged-core -- --staged
node_modules/.bin/electron-builder.cmd --win --dir --publish never
npm.cmd run smoke:packaged-core
Pop-Location
& $py -I -B tools/audit_nanobot_cutover.py --resources collie-ui/dist/win-unpacked/resources --draft-package
```

Stop on any failed command. The last command verifies the draft only. Promotion requires the full evidence audit.

## What success means

One engine per build, supplied by a reviewed upstream package. Only
`collie_core/engine/` knows upstream APIs. The desktop knows Collie commands
and capabilities. Each upstream feature gets an explicit adoption decision.
Aim to take compatible improvements in the first tested build after release.
Everyday upgrades should change the pin, generated dependency locks, release
ledger and occasionally an adapter. A new product control can require UI work.
Keep performance measurements for diagnosis. No speed target blocks this work.

Read the implementation checklists alongside the steps below.

- [Engine, feature adoption and tests](nanobot-coverage.md) maps the seven
  reverse dependencies, owners, new upstream behavior and evidence to collect.
- [Desktop contract and UI rollout](nanobot-desktop.md) covers Electron main,
  preload, React, reconnect, streaming, settings and packaged builds.
- [Data and recovery](nanobot-data.md) covers the two stores, private history,
  offline conversion, deletion and downgrade boundaries.

## 1. Establish an independent baseline

1. Keep the original checkout on main. Use `git worktree list`, verify the
   current branch with `git status -sb` before edits, and keep dependencies in
   this worktree. Linked worktrees share Git history, remotes and tags. They
   do **not** isolate application data. Give every experiment separate
   `COLLIE_HOME`, Electron userData, credentials, ports and test accounts.
   Never run a development updater against the installed app.
2. Record `git rev-parse HEAD`, the previous public installer digest and its
   supported stores. For each candidate record [PyPI](https://pypi.org/project/nanobot-ai/)
   wheels, source tag and dependency diff. Initial tag `v0.5.1` resolves to
   `2e1abce9f61f8e930da7510b3256920eac80637d`. Compare the fork to its
   verified ancestor before assuming every 0.2.2 behavior is stock.
3. **Implemented** [Import check](../../../tools/check_engine_boundary.py)
   compares file and symbol pairs against an empty baseline in CI. All 183
   initial pairs were removed. Run `python tools/check_engine_boundary.py --inventory`
   to identify unexpected dependencies. A new
   dependency outside the adapter requires design review. Review computed
   imports, startup scripts and template paths separately.
4. **Implemented** [Desktop assembly](../../../collie-core/collie_core/engine/desktop.py)
   owns construction, tool loading, approval wiring, skills and hooks. Record
   the existing runtime's actual transcripts and side effects as synthetic
   regression fixtures. Keep headless and desktop on the same production path.

**Exit** Current behavior reproducible in tests, a feature owner and test for
every engine consumer, no untracked imports or new product behavior on main.

## 2. Prove the new engine independently · probe and integration tests

The [candidate adapter](../../../collie-core/collie_core/engine/upstream.py)
and [probe](../../../tools/probe_nanobot.py) load a real upstream wheel outside
the fork. A fake model calls one synthetic tool. A new loop reloads SQLite
and must see the earlier request and response. The registry admits explicitly
provided instances only, including when discovery attempts a name collision.
This is a compatibility test, not a security boundary for untrusted plugins.

### Historical compatibility findings before the port

The Windows wheel resolved 53 of 61 distinct legacy imports checked outside
the adapter. A matching name does not establish compatible behavior. Assign
the eight unresolved names in this order before assembling a full candidate.

| Unresolved API | Existing callers under `collie_core/` | Required replacement and test |
|---|---|---|
| `is_local_filesystem_path`, `live_local_file_scope`, `set_live_local_file_scope`, `validate_local_file_access_scope_payload` | `tools/local_files.py`, `ipc/server.py` | Own scope validation and lifetime in Collie. Translate only to equivalent or narrower engine access. Deny invalid roots, escapes and stale grants across simultaneous turns. |
| `store_inbound_attachments` | `ipc/server.py` | Normalize ingress through Collie's size, ownership and path checks. Test oversized input, orphan cleanup, filename collisions and private sessions. |
| `ArtifactEvent`, `outbound_event_from_message` | `runtime.py`, `messengers/manager.py`, `tools/artifacts.py` | Translate to a Collie event with typed attachment identity. Replay desktop cards and messenger output without duplicate delivery. |
| `reload_servers` | `runtime.py` | Bind connection changes to a managed MCP lifecycle. Test reconnect, credential rotation, removal and cancellation without reviving revoked tools. |

The probe prints unresolved names for each wheel. Keep this diagnostic separate
from the adapter contract so intentional retirement of a legacy API remains
possible. It does not cover the fork's inverse imports, method signatures or
the private-session contract.

From the new repository root on Windows with Python 3.12, use a fresh venv.
The exact installed candidate supplies the version for dependency resolution.

```powershell
python -m venv .venv-upstream
$py = ".venv-upstream/Scripts/python.exe"
& $py -m pip install packaging
& $py tools/check_nanobot_release.py
& $py -m pip install --only-binary=:all: --no-deps --require-hashes -r tools/nanobot-candidate.txt
$version = & $py -I -c "from importlib.metadata import version; print(version('nanobot-ai'))"
& $py -m pip install "nanobot-ai==$version"
& $py -m pip check
& $py -I tools/probe_nanobot.py
```

Stop on any failed command. For the probe, only the engine wheels have
reviewed hashes. Build platform-specific transitive locks before distribution.
The probe cannot prove live account behavior, private chat handling, connector
authorization or full Collie compatibility. Never install the candidate into
the fork's development interpreter.

## 3. Move the remaining backend behind the adapter · implemented locally

Deliver each row as a passing commit with equivalent tests on both builds.
Define Collie types before moving callers. Never pass upstream Python objects
over IPC. Do not provide a runtime switch for arbitrary engine versions.

| Order | Backend action | Desktop proof |
|---|---|---|
| 3a | Define typed turn request, progress, text, approval, tool result, usage and terminal events. Move direct calls in runtime, temporary chats and scheduled work into the adapter. Preserve account, conversation, turn and tool identifiers. | Replay captured protocol 1 events, including reordered chunks, superseded text, abort and reconnect. Assert one final message and one usage record. |
| 3b | Assemble the candidate in a separate build root containing Collie code without the fork. Map provider selection, OAuth refresh, overrides, preset IDs, context limits, media and streaming. Use the same fake provider for both builds. | Start with a verified test session, send two messages, switch provider, cancel, restart and continue the same conversation. No provider secrets in renderer events. |
| 3c | Replace call-site assumptions about subagents, runners, ToolContext and settings with adapter-owned handles. Bridge MCP, skill refresh and telemetry. Handle removal of the superseded-response callback using explicit draft replacement events. | Check tool cards, permission prompts, pending status, connector revocation mid-turn, child usage, failure and retry. |
| 3d | Move all seven engine-to-Collie imports out of vendor code. Wrap actual tool execution, including child and scheduled calls. Require an authorization decision before an effect. Apply redaction before checkpoint writes. | Denial, timeout, changed arguments, changed scope, revoked account and unknown tools produce zero effects. Synthetic private markers never appear in stores or diagnostics. |
| 3e | Port session access to the async owner. Map durable keys, temporary policy, fork and delete. Replace sync save calls, filesystem scans and cleanup paths. Bind a single scheduler to stable job IDs. | Exercise temporary, shared and personal chats, archive, export, clear-all, Dream, Gardener, disabled jobs, missed runs and restart. |
| 3f | Remove remaining imports from providers, messengers, tools and settings. Retire duplicate implementations only after equivalent tests. Require an empty legacy baseline once the fork is removed. | Run the full adoption checklist and verify no UI silently loses a working feature. |

**Fallback** Prefer upstream extension points, then a host wrapper, then a
small reviewed upstream contribution. Any temporary patch must record its
reason, upstream issue, test and removal trigger. Never silently skip a
permission check or persist private data to accommodate an API change.

## 4. Adopt features in the desktop · integrated locally

1. **Implemented** The authenticated ready event carries the active adapter's
   source, version and supported feature names. Electron validates known
   fields and tolerates older backends. Metadata describes support only.
2. **Implemented** Use the capability store scoped to the current core connection. Clear stale
   state on restart and logout. Render diagnostics and explicit upgrade or
   recovery states. Keep existing controls available for compatible old cores.
3. Prioritize inherited engine fixes, then provider and MCP options, then new
   visible workflows. For each feature add backend tests, permission rules,
   typed commands, UI states, accessibility checks and release notes. Keep
   web-only and terminal-only changes in the review ledger. Adopt equivalent
   desktop interactions where useful. Avoid shipping a second gateway or UI.
4. Confirm unsupported features keep their saved data and have a documented
   restoration condition. Use one approval experience across all entry points.

## 5. Migrate copies and rehearse failure · synthetic migration implemented

Run [read-only inventory](../../../tools/nanobot_sessions.py) only on a
trusted offline fixture directory. A passing inventory verifies structure,
not convertibility. The host converter reads the old records directly. Verify fidelity and reversibility with synthetic fixtures.
Follow the [data checklist](nanobot-data.md) before using any real profile.
Complete a crash-and-resume test at every journal step and a post-write
recovery drill before enabling the updater. Never allow two active writers.

## 6. Assemble the next release and switch over

1. Change Python package discovery, `pyproject.toml`, staging and provenance
   together. Stop copying `nanobot/`. Assert the active installed module, wheel
   hash, version, native dependencies and assets in the packaged interpreter.
   Preserve MIT notices. A clean machine must work without a developer checkout.
2. Run backend tests, typecheck, desktop tests, production build, packaged
   smoke and installer upgrade/rollback on each target. Include an offline
   startup, one live provider and a sandbox connector with denied actions.
3. Accept only documented nonessential gaps. Block promotion for unverified
   ownership, lost data, failed recovery, unauthorized actions, privacy leaks,
   duplicate job execution or missing critical workflows.
4. Keep commits local until upload is requested. Then push only the feature
   branch and open a draft PR against main. Fetch main again, merge changes
   into the integration branch, rerun checks, review the full diff and resolve
   conflicts there. Never force-push shared history. Use the existing protected
   checks and review process. Keep preview distribution separate.
5. After pilot approval, merge through GitHub and use the normal release job
   for a new version and immutable tag. Keep the prior installer and recovery
   instructions. Pause rollout on incident. A Git revert alone cannot undo a
   profile migration. Follow the data recovery procedure before downgrading.

## 7. Repeat for every upstream release

The [candidate workflow](../../../.github/workflows/nanobot-candidate.yml)
checks stable metadata and probes **the reviewed pin** on Windows and Linux
on relevant PRs, manual runs and Mondays after merge to the default branch.
A new version produces a warning. There is no automatic installation into
customers' apps. Until publication, run the same steps locally.

1. Read the release, migration and security notes. Assign every upstream
   addition or removal in the [adoption ledger](nanobot-coverage.md).
2. Create a short-lived upgrade branch from current main. Review
   `python tools/check_nanobot_release.py --render VERSION` against upstream
   provenance. Replace the candidate pin with reviewed UTF-8 output. Resolve
   platform locks and compare dependencies, tools and default permissions.
3. Run steps 2–5 on synthetic profiles and the previous release fixture.
   Update only affected adapters or feature controls. Record changed files,
   compatibility issues and any temporary patch. Add tests for every failure.
4. After a successful manual rehearsal, enable draft PR creation on the default branch with narrowly scoped permissions. Regenerate the Windows lock using `tools/build_upstream_lock.py` against a fresh wheel directory. Rehearse every storage change before approval.

## Access

Development needs local Git, package downloads and test interpreters. The
offline probe uses no personal account. Later use a disposable desktop login
and scoped provider or connector sandbox for live tests. GitHub write access
is needed for publication. Supabase and Cloudflare changes are outside this
migration unless a verified interface change requires a separate reviewed
staging deployment. Keep release keys in the existing protected pipeline.
