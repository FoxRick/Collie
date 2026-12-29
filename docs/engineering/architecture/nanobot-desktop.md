# Desktop integration for interchangeable nanobot releases

**Status** The local desktop consumes authenticated capability metadata and
resets it across core lifetimes. Interactive sign-in and packaged upgrade
testing are required before promotion.

## Preview and pilot

Packaged 0.8 builds normally open the installed profile after account
verification. Development uses a separate signed-out preview by default.
To exercise the packaged app without opening an installed profile, always set
`COLLIE_PREVIEW_ROOT` to a fresh absolute directory before launching.
This preview cannot sign in, contact production services or install an update.

Only use the following **after approving an online test** with a test account.
From `collie-ui`, in a fresh PowerShell session, choose a new directory for
each pilot launch. The app refuses to reuse an existing pilot root.

```powershell
$env:COLLIE_PREVIEW_ROOT = Join-Path $env:TEMP "collie-pilot-$([guid]::NewGuid())"
$env:COLLIE_AUTHENTICATED_PILOT = "1"
& ".\dist\win-unpacked\Collie.exe"
```

The pilot requires normal account verification. It enables network activity
for sign-in and requested services. Use disposable credentials. Keep updates,
metrics and background collaboration disabled. A new pilot tests first use.
Use the synthetic restart fixtures to test recovery with the same identity.
Do not install an unverified draft over the current app.

## 1. Keep the desktop contract stable

Python still sends a protocol 1 `ready` frame over the authenticated WebSocket.
This example shows the optional extension.

```json
{
  "type": "ready",
  "protocol": 1,
  "phrase": "Ready",
  "engine": {
    "source": "upstream",
    "version": "0.5.1",
    "capabilities": ["temporary_chat", "skills", "subagents", "routines"]
  }
}
```

[Electron main](../../../collie-ui/src/main/core-client.ts) applies the
[shared parser](../../../collie-ui/src/shared/engine.ts) before forwarding an
event through the existing preload subscription. The
[renderer event type](../../../collie-ui/src/renderer/src/lib/ipc.ts) reflects
the optional object. Old frames pass through. Unknown fields and capability
names inside the extension are dropped. An invalid extension or a different
protocol omits the metadata. Source identifies the vendored fork or upstream
distribution. Version is a numeric three-part release label for diagnostics.

Capabilities describe operations implemented by the **Collie backend adapter**.
The engine version alone says nothing about provider sign-in, account state,
workspace scope, connector health or approval. Never use an advertised capability
as authorization. Never send tool schemas, credentials or session paths here.

## 2. Introduce capability consumers before enabling the new engine

Paths below are relative to `collie-ui/src/`. Run each change with a legacy
backend fixture, an upstream fixture and an upstream fixture missing a feature.

| Order | Files | Change | Acceptance check |
|---|---|---|---|
| 1 | `main/core-client.ts`, `main/index.ts`, `preload/index.ts`, `renderer/src/lib/ipc.ts` | Cache the latest sanitized descriptor for the active verified connection. Provide a narrow read method for late subscribers after page reload. Clear on lock, sign-out, socket replacement and core shutdown. | A renderer joining after startup gets the current descriptor. A stale socket cannot replace it. A locked account cannot read it. |
| 2 | `main/python.ts`, `main/core-supervision.ts`, `renderer/src/App.tsx` | Separate transport connectivity, migration in progress, core readiness and provider availability. Require a compatible descriptor in upstream builds before allowing sends. Legacy builds retain existing behavior. | A long import does not trigger a restart loop. A bad protocol offers recovery. Commands stay blocked during migration. |
| 3 | `renderer/src/screens/ChatScreen.tsx`, `renderer/src/components/TemporaryChat.tsx` | Show temporary chat only with verified memory-only support in the upstream build. Keep sessions isolated. Clear drafts and partial events on close. | Opening, continuing and closing a temporary chat leaves no normal chat row. Losing capability never redirects temporary content to saved chat. |
| 4 | `renderer/src/screens/SkillsScreen.tsx`, `AgentsScreen.tsx`, `RoutinesScreen.tsx` | Use named features for creation, edits and execution. Separate read access from execution if support diverges. Preserve saved definitions. Explain disabled schedules. | An unsupported operation sends no command. Existing settings survive disabling and re-enabling a feature. |
| 5 | `renderer/src/screens/ConnectorsScreen.tsx`, `SettingsScreen.tsx`, `main/secrets.ts` | Keep provider availability, connected state and engine support separate. Continue protected OAuth and credential flows. Surface engine source and version in diagnostics. | An advertised integration with expired credentials remains disconnected. Only public diagnostic fields cross the bridge. |
| 6 | `renderer/src/screens/ChatScreen.tsx`, `renderer/src/components/approvals/`, `renderer/src/components/tasks/` | Consume normalized Collie events. Match account, conversation, turn and tool IDs. Reconcile replaced drafts, terminal messages, usage and approval cards. | Switching chats, cancellation and reconnect never duplicate a final message, bill usage twice, replay a write or transfer an approval to another run. |

Use a build-owned expectation for the legacy or upstream engine during cutover.
An absent or malformed descriptor must never select permissive legacy defaults
in a build that requires the upstream contract. Keep backend enforcement active
when a renderer is old, offline or modified.

## 3. Adopt upstream features deliberately

For every release, annotate the upstream changelog in the dependency PR.

1. **Internal improvements** such as tool retry handling should require no UI
   edits. Run existing event fixtures and an equivalent real adapter turn.
2. **Changed behavior behind an existing feature** requires an adapter test.
   For example, changed subagent completion semantics must still emit accurate
   success, failure and cancellation cards. Preserve stable command names.
3. **A new user control** such as edit-and-resend needs a named capability,
   validated input, a core command, approval and history rules, and a renderer
   test. Explain that replaying a prompt cannot undo external effects. Add the
   capability to the shared parser only when the feature is ready to ship.
4. **A web or terminal feature** needs a separate desktop adoption decision.
   Use Collie's existing screens and bridge. Avoid embedding an extra server
   or assuming the upstream interface is present in the desktop installer.
5. **Removed functionality** needs a replacement or an explicit unavailable
   state before switching engines. Test both the downgrade and a later return
   of the feature against the same saved user data.

## 4. Verify and release

From `collie-ui/`, run these checks for the current slice.

```powershell
npm.cmd test -- src/main/core-client.test.ts src/renderer/src/lib/ipc.test.ts
npm.cmd run typecheck
```

Before switching the default, extend `ChatScreen.ordering.test.tsx`,
`TemporaryChat.test.tsx` and the supervision tests with both adapter fixtures.
Run the full desktop suite and build. On a clean Windows test profile verify
account lock, startup, reconnect, upgrade from a prior installer, restart after
failed migration and restore. Verify the packaged core emits the same descriptor
as the staged distribution. Block promotion on mismatched source, unintended
privileged access, lost history or temporary data persistence. Retain an
independent preview feed until release approval.
