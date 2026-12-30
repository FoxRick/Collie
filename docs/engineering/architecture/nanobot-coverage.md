# Nanobot adoption and feature parity

**Status** Local integration and promotion checklist for the next Collie desktop release.
Baseline `6749d5b`, candidate `nanobot-ai==0.5.1`. Each row is pending
verification against the packaged candidate. An upstream release note
establishes availability upstream only.

### Current desktop limits

Delivery requires fresh approval and supports the current desktop chat or paired private Telegram. The adapter limits local attachments to ten files and 10 MiB total. Group sends and remote attachment URLs are unavailable. Web extraction via Jina requires explicit opt-in. Image generation needs a configured provider with a supported credential path. Ambient Codex CLI credentials remain disabled. A new channel, CLI command, WebUI surface or write-capable tool needs a desktop integration decision. Default registry changes never grant authority.

## 1. Establish the adapter contract

Read paths below relative to [collie-core](../../../collie-core/). Product
paths start at `collie_core/`, fork paths at `nanobot/`, test names at
`tests/collie/`. The named test files are starting points. Add the acceptance
cases described here where they are missing. Run the same scenarios on each
engine in separate disposable profiles with fake providers and tool spies.

1. Freeze a synthetic transcript at each entry point in `runtime.py`,
   `ipc/server.py`, `headless.py`, `messengers/bus.py` and
   `automations/scheduler.py`. Capture the visible result, approved effects,
   cancellation, ordering, persisted records and next-turn recall. Normalize
   generated identifiers and timestamps while preserving identity relationships.
2. Compose one engine per profile under `engine/`. Start with the smallest
   supported API that covers the contract. For the
   [0.5.1 loop factory](https://github.com/HKUDS/nanobot/blob/v0.5.1/nanobot/agent/loop.py#L382-L417),
   explicitly construct the required `context_builder` and `tool_registry`.
   Bind workspace, data root, provider, session owner and hooks before accepting
   input. Verify no second gateway, scheduler, updater or implicit personal
   nanobot configuration is active.
3. Translate Collie's request into the
   [upstream turn API](https://github.com/HKUDS/nanobot/blob/v0.5.1/nanobot/agent/loop.py#L2400-L2421).
   The fork's `permission_context`, `workspace_scope`, `message_metadata`
   and `on_superseded_response` are absent from that signature. Keep identity
   and authorization in trusted host state. Map allowed metadata explicitly.
   Exercise interrupted, superseded and queued answers before removing callback
   behavior. Reject an unsupported scope before sending the turn.
4. Record the effective tool inventory after construction, after connector
   reload and for child, shared, temporary and scheduled runs. The upstream
   [default tool loader](https://github.com/HKUDS/nanobot/blob/v0.5.1/nanobot/agent/loop.py#L529-L559)
   runs even with an injected registry. Suppress unapproved defaults, including
   shell, file and plugin tools. Reject name collisions and unknown capabilities.
   Compare the advertised registry with actual execution, including discovered
   MCP tools that are absent from the initial model prompt.
5. Put adapters at the edges. Turn the many `tools/*.py` imports into
   Collie-owned tool definitions mapped once to the upstream tool interface.
   Keep the adapter responsible for translating arguments, callbacks and errors.
   Move remaining engine imports by feature group below. Remove each legacy
   dependency only after its tests pass, then lower the import baseline.

## 2. Eliminate all seven reverse imports

The fork currently calls back into Collie at the sites below. Preserve the
[approval matrix](../security/approval-matrix.md) in every execution path.
The upstream [execution policy](https://github.com/HKUDS/nanobot/blob/v0.5.1/nanobot/agent/execution_policy.py)
controls input and continuation. The
[tool executor](https://github.com/HKUDS/nanobot/blob/v0.5.1/nanobot/agent/tools/execution.py#L161-L202)
can call a prepared tool directly after `before_execute_tool`. Overriding
`ToolRegistry.execute` alone would leave that path uncovered. Require the
same final policy check on each executable wrapper. Verify both direct and
runner-mediated execution with a counter that remains zero after denial.

| Fork file | Host-owned replacement | Release gate |
|---|---|---|
| `agent/runner.py` | Build `permissions/models.py` execution context from the authenticated turn. Carry parent denial, plan version, requester, credential owner, device, workspace grant, audience revision and execution lease through delegation. Check normalized arguments immediately before dispatch. | Extend `test_permission_operations.py` and `test_safe_execution.py`. Deny expired leases, changed arguments, wrong account and cancellation during approval. A child can only narrow its parent's authority. |
| `agent/tools/cron.py` | Route recurring changes to the existing scheduler and permission evaluator. Classify add, remove, edit and list independently. | `test_scheduler_coverage.py` and `test_custom_automations.py`. No recurring grant from a one-time task approval. A retry cannot create a second job. |
| `agent/tools/goal.py` | Keep reversible single-task goal updates distinct from durable scheduling. Bind continuation to the same run and scope. | `test_plan_execution.py`. Plan mode cannot mutate the goal. Stop, budget expiry or permission revocation prevents further work. |
| `agent/tools/image_generation.py` | Preserve the fork's hard approval for transmitting a prompt or reference image to a provider. Separate it from creating a local artifact. | `test_permission_operations.py` and `test_message_attachments.py`. A changed provider or reference needs a fresh decision. No outbound request on refusal. |
| `agent/tools/mcp.py` | Keep `connectors/policy.py`, `connectors/auth.py`, `connectors/remote.py` and `services/credentials.py` in charge of classifications, OAuth, discovery and credentials. Bind approvals to the exact connection and tool revision. | `test_connector_dynamic_policy.py`, `test_remote_mcp_boundaries.py` and `test_connector_auth_lifecycle.py`. Reconnect during approval cannot transfer authorization. Never replay a write with an uncertain outcome. |
| `agent/context_governance.py` | Apply `computer/privacy.py` context compaction before model serialization, summarization and delegated prompts. | `test_computer_acceptance.py`. Only the intended current observation reaches an authorized model. Prior screenshots disappear from subsequent prompts and child contexts. |
| `session/manager.py` | Filter computer history and metadata before any checkpoint, including intermediate tool rounds. Test a supported persistence boundary before enabling computer use. | `test_computer.py` and `test_temporary_chat.py`. Simulate a crash after a tool result. Synthetic image and secret markers must be absent from recovered data, SQLite side files, exports and logs. |

If an interception point cannot preserve a mandatory guarantee, leave the
affected capability disabled in the preview. Record the failing fixture, owner,
proposed upstream extension and removal condition for any temporary patch.
Block general availability if the gap affects ordinary chat, existing data,
authorization, user privacy or account isolation.

## 3. Migrate product features in order

**Adopt** means consume engine behavior through the adapter after testing.
**Keep** means Collie remains the product authority. **Stage** means implement
a capability and its user-facing controls behind an explicit availability check.
**Defer** requires a reason and a future review, with existing data preserved.

| Order and decision | Collie surface and implementation | Proof required |
|---|---|---|
| 1 · Keep account and provider selection, adopt model transports | `settings.py`, `providers/auth.py`, `providers/managed.py`, `tools/model_switch.py`. Map provider IDs, endpoint, preset and per-turn reasoning into one snapshot per run. Never resolve secrets from another account. | `test_provider_configuration.py`, `test_managed_provider.py`, `test_keychain.py`. Model switches affect the next turn. Offline startup, expired authorization and fallback must respect the selected provider. |
| 2 · Adopt streaming and context reuse | `runtime.py`, `ipc/server.py`, `telemetry/hook.py`. Translate incremental output, revised drafts, tool progress, token usage and stop events into the desktop contract. Invalidate cached context on changes to skills, permissions or workspace. | `test_ipc_contract.py`, `test_run_records.py`, `test_usage_dashboard.py`. One final message per turn, no stale text after cancellation, no double-counted usage after retry. |
| 3 · Keep desktop records, adopt engine SQLite | `db.py`, `temporary_chat.py`, `cross_session.py`. Preserve message IDs, attachments, card metadata and branches. Use engine-owned session writes. Prove ephemeral turns retain only the permitted in-memory context. | `test_phase7_session_identity.py`, `test_cross_session_acceptance.py`, `test_temporary_chat.py`. Continue an old thread, fork before a user turn, reopen both, delete and verify absence after restart. |
| 4 · Keep local tools, files and device controls | `tools/`, `things/store.py`, `browser/`, `computer/`. Map product tools to the governed registry, preserve task-specific browser sessions, native file grants, inspectable artifacts and undo. | `test_life_tools.py`, `test_browser_policy.py`, `test_file_access_scope.py`, `test_undo_journal.py`. A queued action cannot reuse a revoked grant. Cross-chat and shared device access stay blocked. |
| 5 · Stage lazy MCP discovery | `connectors/remote.py`, `runtime.py`. Retain Collie connection onboarding and scope checks. Refresh tool definitions on account, server or permission changes and when discovery is cancelled. | `test_remote_mcp_runtime.py`, `test_connector_snapshot_runtime.py`. Discover a previously unloaded allowed tool, reject a withdrawn one and avoid reconnecting on malformed tool output. |
| 6 · Adopt delegated execution, keep specialist controls | `tools/subagent.py`, `ipc/commands/agents.py`, `telemetry/hook.py`. Translate child lifecycle, scoped tool sets, visibility, completion status and costs. | `test_subagent_visibility.py`, `test_subagent_observability.py`. Two parallel children remain distinct. Parent cancellation stops descendants. An incomplete result never appears successful. |
| 7 · Keep reviewable memory, stage wiki and external skill discovery | `memory/dream.py`, `gardener/propose.py`, `skills.py`. Keep profile editing, version history, review and undo. Import optional sources only with clear origin, user enablement and collision handling. | `test_dream_collie.py`, `test_gardener_mvp.py`, `test_skill_management.py`. No duplicate maintenance jobs, accidental activation, ghost content or silent replacement of a saved skill. |
| 8 · Keep scheduler and messenger ownership | `automations/scheduler.py`, `messengers/manager.py`, `messengers/bus.py`. Reconcile channel dependency changes, scopes and credentials individually. Preserve time zone, existing job IDs, pending work and run history. | `test_automations.py`, `test_messengers.py`. Sleep, restart, duplicate delivery and channel disconnect each produce at most one authorized effect. Block activation if pairing needs user action. |
| 9 · Keep shared execution and headless restrictions | `runtime.py`, `headless.py`, `commands.py`. Build explicit allowable sets per origin. Keep user identity, lease checks, structured headless output and desktop approvals separate. | `test_collaboration_storage.py`, `test_headless.py`, `test_commands_and_capabilities.py`. Shared and headless sessions cannot obtain tools by requesting a new child or switching entry points. |
| 10 · Stage desktop feature additions, defer separate gateway clients | Expose supported engine actions through typed IPC. Evaluate edit/resend, per-turn changes, live job details and reasoning controls individually. Keep Electron as the desktop shell and updater. Defer the independent WebUI, native TUI and remote gateway until there is a separate product decision. | `test_ipc_contract.py`, `test_undo_file_changes_ipc.py` plus renderer tests. Editing a prompt preserves the original branch until confirmation and never implies reversal of an external action. Unsupported capabilities stay unavailable. |

## 4. Review every release crossed

These are review checkpoints, not a sequence of installations. Validate any
mandatory intermediate conversion against a copy before selecting the final
target. Prefer the target's actual source and current upgrade guidance where an
older release forecast a different removal date.

| Upstream checkpoint | What to carry into the decision log |
|---|---|
| [0.3.0](https://github.com/HKUDS/nanobot/releases/tag/v0.3.0) | Inline delegation, sustained goals, structured tool failures, broader provider support, restricted attachment handling and WhatsApp transport changes. Compare each channel with the installed Collie implementation before changing pairing. |
| [0.3.5](https://github.com/HKUDS/nanobot/releases/tag/v0.3.5) | Host hooks, per-workspace storage, MCP OAuth, skill and plugin discovery, compaction summaries, context charts and platform-specific wheel assets. Inventory optional packages and any automatic plugin loading. |
| [0.4.0](https://github.com/HKUDS/nanobot/releases/tag/v0.4.0) | SQLite ownership, history paging, job editing, provider overrides, shared proxy settings, remote instances and the upstream updater. Ensure Collie remains the sole desktop update authority. |
| [0.4.1](https://github.com/HKUDS/nanobot/releases/tag/v0.4.1) | Reconnection, compaction preserving provider state, queued workspace grants, file context and previews. Test revocation between enqueue and execution. |
| [0.4.2](https://github.com/HKUDS/nanobot/releases/tag/v0.4.2) | Wiki memory, temporary reasoning overrides, app catalog and queued-message visibility. Scope model changes to one message and preserve existing memory guides. |
| [0.5.0](https://github.com/HKUDS/nanobot/releases/tag/v0.5.0) | Last supported legacy importer per the next release, restricted workspace defaults, dynamic MCP tools, project skills, prompt editing and combined file changes. Verify imports against fork-specific keys and proxy settings. |
| [0.5.1](https://github.com/HKUDS/nanobot/releases/tag/v0.5.1) | Legacy JSONL and individual proxy URLs no longer read. Exercise prompt reuse, checkpoint recovery, offline token counting, reconnect and invalid MCP output in the packaged build. |

## 5. Repeat for each upgrade PR

1. Record the shipped engine version, candidate tag and commit, wheel hashes,
   supported platforms, exact dependency changes and upstream comparison link.
   Check every intervening release for removals, migration requirements,
   changed defaults and newly registered tools.
2. Attach one row per new, changed or removed capability. Use the fields below.
   Assign a product owner and a test owner. A release can ship with a deferred
   UI feature if its rationale, data behavior and review trigger are explicit.

   | Change and upstream link | Host path | Adopt, keep, stage or defer | New grant or data impact | Automated proof and packaged result | Owner and follow-up |
   |---|---|---|---|---|---|
   | Example · per-message reasoning | `settings.py` and composer | Stage | No saved preset mutation | Two consecutive sends, only first overridden | Desktop team, revisit when provider mapping passes |

3. Compare constructor and turn signatures, registered tools, provider schemas,
   events, permission decisions, session formats and wheel contents. Flag any
   added import outside the adapter. Re-run the baseline against both builds
   including interruption and recovery. Never use real tokens in fixtures.
4. Require a clean install and an upgrade from the previous packaged release.
   Record the release-specific restore route, blocked features and desktop
   capability changes. Confirm optional controls appear only when both engine
   and host support them. Retire redundant adapters or patches after the
   replacement passes the same behavior tests.
5. Before promotion, review the feature ledger for missing rows, publish only
   verified user-visible changes in the release notes, and carry unresolved
   rows into the next review. Track how many files outside the adapter changed
   and why. Repeated changes in the same product module identify the next
   boundary to improve.
