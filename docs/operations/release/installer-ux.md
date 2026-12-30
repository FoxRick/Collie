# Windows setup experience

**Status** — Configured for 0.8. Packaged Windows verification is pending.

Opening `Collie-Setup-<version>.exe` starts installation for the current Windows
user. Setup shows progress and opens Collie when it finishes. There are no
location, shortcut or finish pages. Fresh installs use the user's Programs
folder and create Start menu and desktop shortcuts. Users can remove the
desktop shortcut. Setup does not enable launch at Windows sign-in.

Collie checks for an existing session before granting desktop access. New
users sign in through their browser and choose an AI provider in the app.
Existing profile migration and sign-in checks still run in Collie.

## Configuration

[The builder configuration](../../../collie-ui/electron-builder.yml) uses
electron-builder's standard NSIS template with `oneClick: true`,
`perMachine: false` and `runAfterFinish: true`. Keep the app ID stable so
setup can find the previous per-user install location, including a custom
directory chosen in the earlier wizard. The template handles updates and
shortcut preservation. Silent installation only launches Collie when the
caller requests it with `--force-run`.

The builder automatically loads `build/installer.nsh` if present. Keep the old
wizard include out of the build. The app file list excludes source maps.
This filter does not apply to separately staged resources.

## Verification

Run `npm test -- scripts/installer.test.ts` from `collie-ui` for configuration
checks. The [installer build](../../../.github/workflows/installer-build.yml)
tests silent installation on a disposable GitHub-hosted Windows runner. It
reapplies the same build in update mode, checks the custom path, shortcut
choice and synthetic profile files, runs the installed core with developer
tools off PATH, then uninstalls and reinstalls in the default folder.
This runner already has developer tools installed. Before release, also test
on a clean Windows machine with disposable profiles, test accounts and data.

1. Run setup as a standard user. Check for progress without an administrator
   prompt or wizard, both shortcuts and a single automatic launch. Windows
   SmartScreen may show a separate warning.
2. Confirm sign-in opens the browser, cancellation allows retry and a verified
   session leads to provider setup. Connect a provider and open chat.
3. Upgrade from the assisted installer with a custom location and no desktop
   shortcut. Check that setup reuses the folder, leaves the shortcut absent
   and preserves the profile, chats, settings and valid session.
4. Verify a silent install with `/S` leaves Collie closed. Test an updater
   restart separately and confirm Collie opens once.
5. Inspect the packaged app archive for unwanted `.map` files.

## Authenticode update signing

Windows update signing + publisher verification is wired (issue #59) in
`collie-ui/electron-builder.yml`:

- `win.verifyUpdateCodeSignature: true` — verify an available update's
  Authenticode signature against the publisher (the electron-builder default is
  `true`; declared explicitly here). It only takes effect when the build is
  actually signed.
- `win.publisherName` is intentionally **not** set as a config key — the `win`
  schema is strict (`additionalProperties: false`) and would reject it and fail
  the build. Instead, electron-builder derives the publisher name from the
  code-signing certificate's subject and writes it into the installed app's
  `app-update.yml`; electron-updater verifies the update's signature against
  that publisher. The certificate's Subject common name should be the trusted
  identity (e.g. the org/product name).

electron-builder signs the NSIS installer automatically when a code-signing
certificate is present on the build (`CSC_LINK` / `WIN_CSC_LINK` +
`CSC_KEY_PASSWORD` / `WIN_CSC_KEY_PASSWORD`). `.github/workflows/release.yml`
promotes the `WIN_CSC_LINK` / `WIN_CSC_KEY_PASSWORD` repo secrets to the
Windows build job's env so signing activates **only when a maintainer
provisions the certificate** (Settings → Secrets and variables → Actions).
When no certificate is present those env values are empty, which
electron-builder treats as "no certificate", so:

- the installer ships **unsigned** (SmartScreen may warn), and
- no `publisherName` is written to the installed app's `app-update.yml`, so
  electron-updater **skips** signature verification and updates are delivered
  over HTTPS with SHA256 feed hashes (the same as before).

Once the certificate is provisioned, the installed app carries a
`publisherName`, electron-updater verifies an available update's signature
against it, and signed alpha builds remain installable and publisher-verified.

The certificate itself is an ops secret — it is never committed to the repo.
