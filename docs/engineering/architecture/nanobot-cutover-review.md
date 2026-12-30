# Nanobot cutover review

**Status** Blocked pending packaged evidence. This is the local promotion
check for the [migration plan](nanobot-upstream-migration.md). Existing
desktop releases continue on their current path.

From the worktree root, use the isolated candidate from step 2 of the plan.

```powershell
collie-core/.venv/Scripts/python.exe -B -m unittest discover -s tools -p test_audit_nanobot_cutover.py
.venv-upstream/Scripts/python.exe -I -B tools/audit_nanobot_cutover.py
```

The default resources directory is `collie-ui/.electron-bundle` after
`npm run stage:core` in collie-ui. For the final Windows
check use the unpacked installer resources explicitly. Allow time for a
full file hash pass over the bundled runtime.

The [audit](../../../tools/audit_nanobot_cutover.py) reads local files and
Python metadata without starting Collie, importing the engine or contacting
a service. Treat any nonzero exit, missing report or missing `ready: true`
as a stop. Review both `blockers` and `unverified`. Run again on a stable
tree after concurrent edits and after a clean stage for each release target.

## Interpreting failures

- **Origin** requires a clean isolated venv, one pinned distribution and
  the expected module path. Installed and staged package files are checked
  against local RECORD hashes, excluding bytecode. This detects local drift.
  Verify the original archive separately with the reviewed hash pin and
  retain build provenance. RECORD itself can change.
- **Source and boundary** catch a local package shadowing the wheel,
  vendored exports and legacy imports. Use `python tools/check_engine_boundary.py --inventory`
  for file and symbol pairs. Multiple symbols can belong to one reverse
  dependency site. Both actual imports and the baseline must reach zero.
  Manually inspect computed imports, startup paths and engine selection.
- **Packaging** checks the default Hatch wheel and dependency, fork copying
  in the stage script and static search paths under
  the selected resources directory. Separate candidate builds do
  not change default release selection. Verify actual loaded module origins,
  version, dependencies, assets and notices in the packaged interpreter too.
- **Workflow** checks placement of the blocking Windows command after
  packaged smoke and before unpacked resources are removed. This text check
  still needs review of conditions, job dependencies and artifact promotion.

## Record acceptance evidence

Run the audit on the final frozen package after smoke. The first run exits
1 with `identity` and `unverified`. An empty identity means the Windows
core could not be validated. Fix the package before collecting evidence.
Keep evidence outside the bundle and source control, in a trusted release
artifact directory. Use the same directory for the final run.

For every key in `unverified`, supply a nonempty UTF-8 report named
`<key>.txt` and a UTF-8 record named `<key>.json`. Copy all three identity
fields verbatim. This example uses placeholders that must be replaced.

```json
{
  "target": "windows",
  "version": "0.5.1",
  "core_sha256": "<core_sha256 from identity>",
  "hold": "storage",
  "status": "passed",
  "run": "<protected run ID>",
  "reviewer": "<reviewer ID>",
  "report_sha256": "<lowercase SHA-256 of storage.txt bytes>"
}
```

IDs start with an ASCII letter or digit and allow letters, digits, dots,
underscores and hyphens up to 100 characters. Extra or duplicate fields,
failed status, changed reports and mismatched identities leave holds open.
The core digest covers all files under `resources/collie-core`, including
the interpreter and caches. Keep the tree still during hashing. Archive
the report, records and audit JSON together. The audit returns accepted
report hashes. It cannot authenticate reviewers or judge test assertions.
Only ingest records from protected jobs with verified reviewer identity,
run links, source revision and full installer digest. Require a new review
if the UI or installer changes even when the core digest stays unchanged.

The first ten keys map in order to the
[feature checklist](nanobot-coverage.md). Include comparative fixture
results, denial and cancellation with zero effects, the seven reverse
dependency replacements, [desktop replay](nanobot-desktop.md) and
[storage recovery](nanobot-data.md). The last two keys cover platform locks,
native assets, provenance and install, upgrade and recovery rehearsals.
Keep secrets and real profiles out of reports.

## Release integration

Verify the actual packaged interpreter against the reviewed local wheel
using `<resources>/collie-core/python/python.exe -I -B tools/build_upstream.py --stage <resources>/collie-core`
in a disposable environment. Run packaged smoke against the same resources.
For candidate smoke set `COLLIE_PACKAGED_RESOURCES` to the absolute unpacked
resources path and use `npm run smoke:packaged-core`.
Preserve the other platform checks. The audit covers Windows only.

The tag workflow checks --draft-package before creating a draft. It can succeed while ready remains false. Never publish on that result alone. Archive the exact unpacked resources for the review. From repository root with the isolated candidate venv active, use the
following step after smoke and evidence collection, before finalization.
Provision the protected evidence directory separately.

```yaml
      - name: Audit nanobot cutover
        if: runner.os == 'Windows'
        working-directory: .
        run: python -I -B tools/audit_nanobot_cutover.py --resources collie-ui/dist/win-unpacked/resources --evidence .cutover-evidence
```

Require zero exit and `ready` set to true. Evidence cannot override
structural failures.
