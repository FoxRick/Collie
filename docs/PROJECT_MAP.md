# Collie project map

**Status:** canonical
**Last structural review:** 2026-08-02

This is the public-source orientation map. It describes stable ownership and
runtime boundaries rather than every file.

## Repository layout

```text
Collie/
|-- AGENTS.md       Workspace-wide contributor instructions
|-- README.md       Public product and development entry point
|-- collie-core/    Python runtime
|-- collie-ui/      Electron and React desktop shell
|-- docs/           Public product, engineering, and release documentation
`-- tools/          Repository validation and asset utilities
```

The website at [heycollie.com](https://heycollie.com) is maintained in a
separate repository. Private business material, user data, runtime output,
recovery artifacts, internal investigations, and local reference repositories
are not part of this public source tree.

## Runtime ownership

### Python core: `collie-core/`

- `collie_core/` owns storage, settings, memory, permissions, plans, tools,
  connectors, agents, routines, messengers, pet control, IPC, provider
  onboarding (catalogue + key validation), telemetry (run records),
  runtime composition, and the internal headless engine
  mode (`collie_core/headless.py` — one task, one JSON result document,
  exit; an engineering-only benchmark entry, not a user-facing CLI).
- Desktop `/parallel` turns use `collie_core/engine/parallel.py` to run and
  join isolated text tasks through the existing specialist runner. The owning
  IPC chat task controls cancellation and emits conversation-scoped progress.
- **Owned browser preview**: `collie-core/collie_core/browser/` owns task/conversation/origin-scoped browser
  sessions and a lazy supervised Playwright worker. The `browser` chat tool and
  `browser_action` IPC command call the same service and central authorizer.
  `collie-ui/src/shared/browser.ts` owns the typed data contract and the chat's
  `BrowserPanel` supplies inspection, capture, takeover and recovery controls.
  `browser/transfers.py` owns bounded native-picker file transfers; `browser/inventory.py`
  inventories the actual staged driver and notices. Contexts never attach to personal
  profiles. Opaque references bind observations to live controls; destination grants,
  explicit final-action approval and reauthorized resume remain task scoped.
  Shared execution is denied.
  See [visible browser interaction](product/features/browser-interaction.md) for
  runtime setup, explicit approvals, network limits and the packaged-app gate.
- **Local Windows computer control**: `collie_core/computer/` owns the private,
  pinned Cua Driver process, native artifact inventory, bounded accessibility
  observations and one task/chat input lease. The `computer` tool and
  `computer_action` IPC share its central broker; `ComputerPanel` supplies
  target selection, explicit capture and owning-chat stop/takeover. See
  [local computer use](product/features/local-computer-use.md) for supported
  operations, text-only agent limits, privacy and release acceptance gates.
- **Storage** (architecture: `docs/engineering/architecture/storage-domains.md`):
  `collie_core/db.py` owns the connection, schema, migrations, shared row
  helpers and the run/plan/telemetry cluster. One storage domain per module
  lives under `collie_core/db_domains/` (settings, conversations, life tools,
  automations, checklists, connectors, approvals, providers, artifacts) and
  those mixins are composed into `CollieDB`, which remains the single public
  interface: call sites keep using `db.<method>`. `collie_core/db_primitives.py`
  holds `collie_home()` / `utc_now()` / `new_id()`, re-exported from `db.py`.
- **Self-improvement stack** (Gardener Foundations, architecture:
  `docs/engineering/architecture/gardener-foundations.md`):
  - `collie_core/versions.py` — `VersionStore`: every user-visible artifact
    edit (subagent files, `VISION.md`/`AGENTS.md`/`MEMORY.md`, dream
    consolidations, Gardener applies) is snapshotted into the
    `artifact_versions` table (schema V14) with a before/after text pair +
    unified diff; one-action rollback that never clobbers newer owner
    edits. Wired into `SubagentLoader`, `ProfileStore`, IPC `write_file`
    (workspace artifacts), Dream, and Gardener applies.
  - `collie_core/memory/dream.py` — `run_dream()`: bounded, read-only
    consolidation of nanobot's long-term `memory/MEMORY.md` through
    `collie_core/engine/memory.py`. Approved changes are versioned as
    `memory_dream` and undoable in Settings → Memory.
  - `collie_core/gardener/` — the self-improvement loop:
    `evidence.py` (read-only telemetry queries: repeated tool failures,
    repeated workflows, stopped turns, memory bloat), `propose.py`
    (bounded subagent turn + deterministic validation: allowlisted
    artifact types only, keyword gate against permissions/settings/
    secrets/connectors, size budgets), `runner.py` (`run_gardener` +
    `apply_suggestion` through the versioned rollback rail).
  - Triggers: built-in automations (`memory_maintenance` Sun 09:00,
    `gardener` Sun 10:00, seeded once, disabled by default) + manual IPC
    (`run_dream`, `run_gardener`) from Settings → Memory → "Collie's
    self-review". Review cards (`gardener_suggestion`) render in chat with
    Approve/Dismiss/Undo.

- `collie_core/engine/` adapts the installed `nanobot-ai` wheel pinned in
  [pyproject.toml](../collie-core/pyproject.toml). `desktop.py` assembles the loop,
  `governance.py` gates tool execution, `turns.py` translates chat turns, and
  `metadata.py` reports capabilities. `profile.py`, `migration.py` and
  `sessions.py` manage startup, legacy history conversion and engine sessions.
  See the [core guide](../collie-core/README.md) and
  [migration plan](engineering/architecture/nanobot-upstream-migration.md).
- **IPC surface** (architecture: `docs/engineering/architecture/ipc-command-modules.md`):
  `collie_core/ipc/server.py` owns the connection, the frame dispatch and the
  shared server state, and `collie_core/ipc/commands/` holds the `_cmd_<kind>`
  handlers grouped one module per command family (collaboration, memory,
  routines, providers, connectors, files, agents, messengers). They are mixed
  into `CollieIPCServer`, so dispatch through `getattr(self, f"_cmd_{kind}")`
  and the renderer's wire contract are unchanged.
- `tests/` contains Python unit, integration, IPC, safety, and end-to-end
  checks.
- `collie_core/skills.py` owns saved-skill editing, enablement, recoverable
  deletion, built-in overrides, instruction versions, and queued activation
  after tracked agent runs finish. UI IPC and approved chat tools share this
  manager; bundled skill files remain read-only. See
  [saved skill management](product/features/saved-skill-management.md).
- `AGENTS.md` contains core-specific contributor instructions.

### Temporary desktop chat

`collie_core/temporary_chat.py` coordinates memory-only turns with
`collie_core/engine/sessions.py` for private session routing;
`collie_core/ipc/commands/temporary_chat.py` owns the connection-scoped
`temporary_*` IPC family. Runtime injects its session manager
into the existing engine. Ghost sessions never become conversation rows or
saved session files; retrieval, export, Dream and Gardener see durable stores
only. See [temporary chat](product/features/temporary-chat.md) for the bounded
text-only scope and provider-retention caveat.

### Desktop shell: `collie-ui/`

- `src/main/` owns Electron lifecycle, Python-core supervision, protected
  secret storage, tray and window behavior, and privileged IPC handlers.
  A verified Collie desktop session gates core startup, restarts, and commands.
- `src/preload/` exposes the narrow renderer bridge.
- Electron main validates optional protocol 1 `ready.engine` metadata before
  forwarding it to the renderer. See the [desktop migration](engineering/architecture/nanobot-desktop.md).
- The composer portrait is a fixed painted head with local facial-expression
  atlases and one Canvas 2D renderer. It has no pointer tracking or exposed
  desktop-pointer IPC. See [composer portrait](product/features/composer-portrait.md).
- `src/renderer/` contains the React application and product UI.
- `scripts/` contains staging, packaging, smoke, and release verification.
- `electron-builder.yml` defines Windows artifact composition.
- Windows MCP and browser automation use the same pinned Playwright Node
  executable under the bundled Python site-packages directory. The separate
  `mcp-runtime` directory carries the probe server. See
  [Windows validation](operations/release/release-artifact-validation.md).

### Feedback intake: `tools/feedback/`

The desktop's guarded feedback IPC sends only the user's message and a random
submission ID to a dedicated Cloudflare Worker. The Worker stores feedback in
the existing Supabase project and notifies the team through Resend; server
credentials remain in Worker secrets. See [in-app feedback](product/feedback.md)
for deployment ownership and the live verification gate.

### Independent personal branches

`collie_core/db_domains/conversations.py` owns schema 19 text copies,
lineage, deletion and request tombstones. The desktop IPC command
`branch_conversation` and the MessageList action require `COLLIE_BRANCHING=1`.
`collie_core/engine/branching.py` supplies quoted local evidence at engine prompt
assembly. Keep it outside saved sessions, automatic recall and broad search.
See [conversation branching](product/features/conversation-branching.md).

### Explicit personal chat context

`collie_core/cross_session.py` owns bounded committed-message recall and durable
handoff reservations. Agent tools under `tools/cross_session.py` and read-only
IPC commands under `ipc/commands/cross_session.py` share that implementation.
Handoffs reuse normal IPC chat execution with fresh scope and central approvals;
shared and nonpersistent temporary chats are excluded. See
[cross-session context](product/features/cross-session-context.md).

### Shared conversations

`collie-core/collie_core/collaboration/` owns durable local shared-event storage
and verified local archives. Electron main owns authenticated collaboration
transport. `collie-ui/src/main/invite-links.ts` handles the `collie://join/`
protocol, encrypted pending invitations and account-bound consent. The
renderer receives product data without account tokens.
`supabase/migrations/` owns membership, canonical event order, requester device
leases, quota reservations, and archive receipts. `supabase/functions/` owns
Slack OAuth, signed event intake, and bounded workers. See
[shared session authority and recovery](engineering/architecture/shared-sessions.md)
for privacy boundaries and release gates. An offline participant blocks cloud
purge until their durable archive is verified.

## Primary data flow

```text
React renderer
  -> narrow Electron preload bridge
  -> Electron main process
  -> authenticated localhost WebSocket
  -> collie_core.ipc.server
  -> agent loop, tools, and connectors
  -> local SQLite and workspace state
  -> streamed events back to the renderer
```

Connection recipes remain in `collie_core/connectors/catalog.py`. Installed
configuration snapshots and account/tool inventory live in SQLite through the
storage layer (`collie_core/db.py` plus the `ConnectorsDomain` module in
`collie_core/db_domains/`); `ConnectorManager` resolves existing accounts
snapshots while retaining catalogue availability controls for curated accounts.
`connectors/remote.py` owns shared remote discovery and endpoint checks, while
`connectors/auth.py` owns the MCP OAuth adapter and
`connectors/import_config.py` owns secret-safe import parsing. Both feed the
authoritative manager and existing protected credential path; they do not create
a second token store or connection lifecycle. The desktop add/import surface is
implemented in `collie-ui/src/renderer/src/components/connectors/`, with typed
shared models in `collie-ui/src/shared/connectors.ts` and secret submission
handled by Electron main. The connection specification in
`docs/product/features/connectors.md` separates this foundation from later
provider, local-package, and packaged acceptance work.

Electron owns OS integration and protected secret storage. Python owns agent
behavior, durable product state, tool execution, and central permission
evaluation. The renderer must not receive decrypted long-lived secrets.

The [Settings usage dashboard](product/features/usage-dashboard.md) reads
local chat counters through `get_usage_dashboard` from `ProvidersDomain`.
It is separate from install reporting.

Packaged desktop product metrics use content-free daily counters in local
SQLite, read through `get_product_metrics` by Electron and uploaded alongside
install presence. Owner reporting lives in `tools/weekly_product_metrics.py`;
definitions, privacy boundaries, and rollout are documented in
[install heartbeat](engineering/architecture/install-heartbeat.md#weekly-product-metrics).

### Local-file access boundary

The chat's `file_access_scope` travels through the renderer bridge and Electron
main process into the core runtime for that turn. Core canonicalizes and
validates the allowed roots, and the `local_files` tool revalidates them while
executing; the `open_file` tool (default-app open of harmless file types and
folders) shares that same canonical resolution. Subagents inherit the same
immutable scope and cannot broaden it.
A composer change also reaches the core immediately via the
`set_file_access_scope` IPC command; local file tools consult that live
per-conversation override before the turn-bound scope, so a folder granted
mid-task applies to the running turn (the override is cleared when the turn
ends).
Full local-file access remains session-only and does not grant connector,
network, or external-write authority.

### Managed inference pilot

`tools/inference/` owns the disabled-by-default hosted Collie AI worker,
separate backend allowance schema, and offline verification. Electron's
`src/main/managed-inference.ts` forwards core requests through the authenticated
keychain bridge using a Collie account session; supplier credentials remain
server-only. The core's `providers/managed.py` adds a fixed hosted provider
alongside saved BYOK records. See
[managed inference](product/features/managed-inference.md) for the zero-cost
deployment gate and current context/capacity limits.

Experimental native editor interaction is off by default. Its implementation lives in `collie_core/native_control.py`, with the
`tools/native_control.py` agent entry and `ipc/commands/native_control.py`
desktop command family. `NativeControlPanel.tsx` selects a chat-scoped unsaved
classic Notepad target. Both paths use the central approval broker and one
process-wide input lease; the engine remains unchanged. See
[native control](product/features/native-control.md) for the experimental scope
and real-OS verification limits.

## Documentation ownership

- `docs/VISION.md`: durable product intent.
- `docs/PROJECT_MAP.md`: component ownership, paths, interfaces, and invariants.
- `docs/WORKFLOW.md`: delivery and documentation maintenance.
- `docs/product/`: active product decisions and feature specifications.
- `docs/engineering/`: architecture, security, and durable technical decisions.
- `docs/operations/`: public release policy and validation procedures.
- `docs/generated/`: deterministic repository inventory.

Implemented behavior is defined by code and tests. When documentation and
behavior disagree, verify the implementation and update the smallest canonical
document whose truth changed.
