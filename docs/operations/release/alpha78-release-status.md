# Collie 0.1.0-alpha.7.8

**Published as an alpha prerelease on 2026-12-15.** The
[GitHub release](https://github.com/FoxRick/Collie/releases/tag/v0.1.0-alpha.7.8)
uses commit `f4e553e238fbc3a5bb7c0815ee246296b91d0175`.

This release requires a verified account. It improves temporary chat input,
keyring guidance, Windows shutdown and the experience when sharing is
unavailable. Shared conversations remain subject to a separate pilot.

## Verification

The [release workflow](https://github.com/FoxRick/Collie/actions/runs/49554029248)
passed qualification and the packaged core smoke test on each platform.
The macOS job succeeded on retry after a hosted runner capacity cancellation.
All 13 files matched GitHub's SHA-256 digests. The combined checksum list,
three updater feeds, Windows blockmap and clean build provenance passed
validation. All 91 source asset hashes matched the tagged Git blobs.

| Installer | Bytes | SHA-256 |
| --- | ---: | --- |
| Windows x64 EXE | 367995605 | `978606226ae109fc1f1231b3c24d4608b1f212df85f04b301a415d1a49c263e7` |
| macOS Apple silicon DMG | 438132236 | `2242a78d888a4ac69765f245fdb856e8f3a8751f064e41fff1fc8cbad576bd8b` |
| Linux x64 AppImage | 479266355 | `559c29a00dde3c984c31d352d6e02c4a7299f5de3044da5a7dd69fc37d66f1f6` |

Windows is unsigned. The macOS build is not notarized. The release checks
did not exercise a full interactive installation on all three systems.

## Distribution

[Website PR #14](https://github.com/FoxRick/collie-webiste/pull/14) updated
the direct URLs, file sizes and release notes link. The tested Worker was
deployed directly through Wrangler. The homepage and download page served
all three links before JavaScript. Each public installer returned HTTP 200
with the expected length, and the download API matched all three files.
