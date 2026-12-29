# Upstream nanobot storage migration

**Status** The local converter, backup, recovery and session owner are implemented.
Use synthetic profiles until the packaged recovery rehearsal passes. Startup
verifies the reviewed pin and schema 7. A new storage line requires explicit
adapter review. Once writers are admitted, a downgrade can lose new chats
and is refused. Keep both generations together for forward recovery.

The host acquires the profile lock and checks ownership before initializing
the desktop databases. It snapshots released history before changing the
desktop schema. Interrupted turns become history and never resume tool calls.
Deletion records the affected session identities before mutation.
Startup finishes interrupted deletions and invalidates obsolete backups.
Clear-all stops writers and checks the desktop transaction on restart. External
credentials and media cleanup are separate operations. Verify their results
before reporting a full erase. Exercise `tools/test_nanobot_profile.py` and
`tests/collie/test_engine_profile_runtime.py` before changing this sequence.

## Ownership and compatibility

Use [collie_home](../../../collie-core/collie_core/db_primitives.py), which
resolves `COLLIE_HOME` or defaults to `~/.collie`. A Git worktree alone does
not isolate data. Give every test build a fresh home, workspace, Electron user
data directory, account context and distinct IPC endpoint. Redirect user-home
fallbacks too. Use fake secrets and disable synchronization, pairing,
network tools, scheduled work and automatic updates in the migration helper.

| Data | Source and destination | Invariant |
|---|---|---|
| Desktop timeline | [collie.db](../../../collie-core/collie_core/db.py) remains Collie-owned | Retain conversation IDs, archive flags, branches, message IDs, cards, settings, usage and review state. Never synthesize another timeline from engine messages. |
| Engine history | [legacy workspace JSONL files](../../../collie-core/collie_core/engine/migration.py) to an isolated SQLite generation | One verified engine history per eligible key. Counts in the two layers can differ after compaction, tool calls or UI-only cards. Compare each layer with its own baseline. |
| Identity | [desktop keys](../../../collie-core/collie_core/session_identity.py) and [messenger mappings](../../../collie-core/collie_core/messengers/manager.py) | Preserve `collie:<conversation_id>` and exact messenger keys including threads. Resolve the full key set before deleting a mirror. Never collapse a many-to-one mapping. |
| Auxiliary state | Workspace memory, skills, profile, uploads, attachment references, job identities and review history | Preserve account ownership and references. [Dream](../../../collie-core/collie_core/memory/dream.py) uses the engine session adapter. Test SQLite-aware pruning and cursor continuity before enabling it. |
| Private state | [Temporary chat](../../product/features/temporary-chat.md) and [shared private runs](shared-sessions.md) | Never import `ghost:` or `shared-private:` sessions. Treat persisted private keys as a privacy failure and halt before backup. Scope shared archives to the owning account. |

The [0.5.1 release](https://github.com/HKUDS/nanobot/releases/tag/v0.5.1)
directs JSONL users through 0.5.0. The [0.5.1 manager](https://github.com/HKUDS/nanobot/blob/v0.5.1/nanobot/session/manager.py#L474)
constructs the store using the resolved sessions directory and
[sessions.sqlite3](https://github.com/HKUDS/nanobot/blob/v0.5.1/nanobot/session/sqlite_store.py#L158).
Assert the actual store location is inside the staged generation before opening it.
Use the offline API only during import. Live mutations must use the session owner
on its event loop. The former `save(..., fsync=True)` convention cannot be forwarded.

## First executable check

From the repository root, run the tests followed by the inventory on a trusted,
stationary fixture directory containing only copied engine sessions.

```powershell
python -B -m unittest discover -s tools -p test_nanobot_sessions.py -v
python -B tools/nanobot_sessions.py ".\offline-sessions-directory"
```

Replace the placeholder with the explicit path. The scanner never opens the
Collie database, loads the runtime, repairs malformed lines, or searches the
legacy global nanobot directory. The old manager may move files when loading,
so avoid invoking it on a source profile. Only aggregate counts go to stdout.
Exit 0 means structural checks passed, 1 requires review and 2 indicates an
input or directory error. Even an empty directory needs identity reconciliation.
File counts include invalid inputs. Message counts include duplicates but exclude
malformed files and private keys. Never use this as a conversion success test.

## Migration PRs and release gates

1. **Freeze and classify.** On verified account startup acquire an exclusive
   profile lock shared with the updater. Drain turns and stop background writers.
   Check free space for source, backup and stage. Scan the frozen directory.
   Match the first metadata row's key to unpadded base64url or the old lossy
   filename. Block duplicate keys, incomplete writes, unexpected paths and
   malformed records. Never infer a key from an underscore. Resolve known
   nonchat namespaces such as Dream separately. Reconcile orphaned IDs against
   deletions and account membership before any import.
2. **Back up.** Use SQLite online backup for each DB so committed WAL changes
   are included. Snapshot required files under a profile-private directory
   outside workspace, exports, sync and agent-visible roots. Exclude credentials,
   logs and volatile data. Validate integrity and restore in a disposable copy.
   Journal source and target version, random generation ID and phase only.
   Fail closed on a failed restore check or changed source generation.
3. **Convert offline.** First exercise pinned 0.5.0 on a disposable staging copy
   with the same workspace layout. Preserve original JSONL outside the target.
   Check its handling of legacy names, Unicode, timestamps, nested metadata,
   role order, tool IDs, attachment references and consolidation cursor. If it
   drops or rewrites required fields, implement a tested explicit converter using
   the target's offline session API. No direct SQL writes into upstream tables.
   Prefer rebuilding a failed stage from a verified snapshot to merging retries.
4. **Verify and activate.** Open the stage under the pinned target in isolation.
   Compare every eligible key and normalized sequence in memory, including
   boundaries around compacted turns. Reject unknown changes. Close stores,
   verify DB integrity, then atomically replace a same-volume active-generation
   pointer under the lock. On restart recover the last verified generation.
   Confirm historical recall with a fake model on a throwaway clone. Re-enable
   writes and jobs once, only after successful boot. Never replay external actions.
5. **Preserve erasure and privacy.** Adapt [IPC deletion and clear-all](../../../collie-core/collie_core/ipc/server.py)
   and [runtime cancellation](../../../collie-core/collie_core/runtime.py).
   Cancel child work and invalidate caches before removing every associated
   history. Replace the JSONL-only cleanup with an owner-mediated store purge.
   Account for WAL, sidecars, interrupted stages, exports, snapshots and rollback
   copies. Invalidate affected backups before confirming erasure. Retain only a
   bounded, disclosed recovery window. Preserve the existing export scope of
   desktop data and workspace Markdown. Keep raw engine DBs out of exports.
   Test pre-checkpoint computer-history redaction, including crash recovery.
6. **Rollback drill.** Before any new write, switch back to the matched previous
   generation and binary. Mark the generation dirty durably *before* admitting
   its first write, including background writes. Once dirty, freeze both stores
   and require tested forward repair or verified reverse conversion preserving
   new turns and deletions. Prevent updater auto-downgrade across incompatible
   schema versions. Authenticate again on account change before any recovery.

Run the same matrix on each subsequent engine bump with the prior released
SQLite snapshot and the oldest supported JSONL fixture. Include missing files,
duplicate identities, Unicode paths, locked files, insufficient disk, a crash
at every journal step, retry, multiple messenger topics, fork, archive, search,
export, deletion and clear-all. Assert synthetic private markers never enter
SQLite, WAL, recovery files, logs, telemetry, backups or memory. Record only
pass/fail counts and versions. Any mismatch blocks activation.
