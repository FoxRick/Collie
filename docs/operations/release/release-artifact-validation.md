# Windows release artifact validation

Windows uses the Node executable and license from the pinned Playwright wheel
for browser automation and local MCP servers. The probe server remains in
`mcp-runtime/servers`. Leave `COLLIE_NODE_EXE` unset for Windows builds.
The builder preserves the original Playwright Node bytes when signing the app.
When upgrading Playwright, verify the Windows x64 executable and its license
and update the SHA-256 pins in `collie-core/collie_core/services/packaged_probe.py`
and `collie-ui/src/main/python-environment.ts` and the launcher test together.
Run `npm run smoke:packaged-core` in `collie-ui` against the unpacked build.
Check both the packaged MCP probe and browser startup without a system Node.

The Windows stage precompiles only Collie's Python sources using relative
paths and checked-hash invalidation. The original sources stay in the bundle.
The packaged smoke test checks each cache header against its source. The
upstream wheel and its separate integrity check remain unchanged.

Each alpha candidate must be built once from a clean, committed checkout into
an empty version-and-commit-specific directory. `npm run dist` writes the
validated candidate to `collie-ui/dist/release-<version>-<commit>/`. Never use
files from the legacy flat `collie-ui/dist` root or from a `.staging-*`
directory.

The final directory contains exactly the installer, its `.blockmap`,
`alpha.yml`, `collie-build-provenance.json`,
`collie-artifact-provenance.json`, and `SHA256SUMS.txt`. The packaging command
generates and verifies both provenance records and runs the release validator.

For an independent checksum inspection, verify the generated manifest rather
than adding files to the release directory:

```powershell
Get-FileHash -Algorithm SHA256 `
  Collie-Setup-<version>.exe, `
  Collie-Setup-<version>.exe.blockmap, `
  alpha.yml |
  ForEach-Object { "{0}  {1}" -f $_.Hash.ToLowerInvariant(), $_.Path.Split('\')[-1] }
```

Run the standard-library validator before drafting a GitHub Release and again
after downloading the release artifact:

```powershell
python tools/validate_release_artifacts.py <release-directory>
```

The command fails when `alpha.yml` is missing required updater fields, its
installer reference, size, or SHA-512 differs from disk, the corresponding
`.blockmap` is absent, or the SHA-256 manifest is missing or disagrees with
the installer, blockmap, or metadata. Metadata file references must be plain
filenames inside the release directory. It deliberately does not build, sign,
upload, or modify artifacts.

Run its focused regression tests with:

```powershell
python -m unittest tools/test_validate_release_artifacts.py
```
