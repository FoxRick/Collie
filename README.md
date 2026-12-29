<p align="center">
  <img src="collie-ui/src/renderer/src/assets/portrait/happy.webp" alt="Collie, the Border Collie companion" width="190">
</p>

# Collie — your personal AI. With a dog. 🐾

**Collie is the first AI harness for non-coders**: a friendly, local-first
personal AI for Windows, macOS, and Linux that turns plain-English requests
into real, reviewable work — and keeps you in control the whole way. No
terminal. No prompt engineering. No forced subscription.

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow" alt="License: MIT"></a>
  <a href="https://github.com/FoxRick/Collie/releases"><img src="https://img.shields.io/badge/Platform-Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-0078d6" alt="Platform: Windows, macOS, Linux"></a>
  <a href="https://github.com/FoxRick/Collie/releases"><img src="https://img.shields.io/badge/Releases-alpha-purple" alt="Alpha releases"></a>
  <a href="https://github.com/FoxRick/Collie/actions/workflows/ci.yml"><img src="https://github.com/FoxRick/Collie/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="https://heycollie.com"><img src="https://img.shields.io/badge/Website-heycollie.com-2ea44f" alt="heycollie.com"></a>
  <a href="https://github.com/FoxRick/Collie"><img src="https://img.shields.io/github/stars/FoxRick/Collie" alt="GitHub stars"></a>
</p>

> **Alpha release** — this repo ships a published **alpha**
> with installers for **Windows (x64), macOS (ARM64), and Linux (x64)**, plus
> the full source. It's a real product you can install and talk to — but it's
> early, so expect rough edges. The `main` branch is slightly ahead of the
> published release with the newest daily features. Grab an installer from
> [heycollie.com/download](https://heycollie.com/download) (recommended) or
> [GitHub Releases](https://github.com/FoxRick/Collie/releases), and star the
> repo to follow along. Join the waitlist at
> [heycollie.com](https://heycollie.com) to hear about every new release first.

## Screenshots

<table>
<tr>
  <td align="center"><img src="docs/screenshots/chat-and-approval.webp" alt="Chat with reviewable plans, live thinking, and a clear action approval" width="500"><br><b>Plans, thinking, and approvals</b><br>Broad requests become reviewable plans; risky actions ask first.</td>
  <td align="center"><img src="docs/screenshots/your-things.webp" alt="Deliverables are saved to a reviewable Your things panel" width="500"><br><b>Every deliverable, in one place</b><br>Files, summaries, and results land in a "Your things" panel.</td>
</tr>
<tr>
  <td align="center"><img src="docs/screenshots/companion.webp" alt="A Border Collie companion sits at the corner of the window" width="500"><br><b>A friendly companion</b><br>A Border Collie lives in your corner — friendly, never in charge.</td>
  <td align="center"><img src="docs/screenshots/sidebar-collapsed.webp" alt="Collapsible sidebar collapses to a slim icon rail" width="500"><br><b>Collapsible sidebar</b><br>Collapse to a slim icon rail to give the chat more room.</td>
</tr>
<tr>
  <td align="center"><img src="docs/screenshots/connections.webp" alt="Connections screen to connect popular services" width="500"><br><b>Connect the services you use</b><br>Pick an app, sign in, and use it in chat. Unverified ones say so.</td>
  <td align="center"><em>More screenshots as the app grows.</em></td>
</tr>
</table>

## What is Collie?

Collie is a chat-first personal AI that lives on your computer. You talk to it
the way you'd talk to a smart friend, and it quietly handles the technical
parts underneath:

- **It plans before it acts.** Big or broad requests become short, reviewable
  plans you can read and approve before anything happens.
- **It asks before risky things.** Deleting, sending, paying, publishing, or
  touching your data always goes through a central approval gate — no matter
  how friendly the chat gets.
- **It uses *your* AI — not a subscription.** Sign in with your existing
  ChatGPT account, paste an API key (Claude, DeepSeek, OpenRouter, Groq,
  and any OpenAI-compatible provider), or use a local model.
- **It remembers — on your machine.** Collie keeps its notes, settings, and
  history locally. Nothing is silently shipped off your device.
- **It has a dog.** A Border Collie lives in the corner of your screen, with
  moods and reactions of its own. (Friendly, but never in charge — the
  permissions always are.)

Collie is built for people who want the leverage of agentic AI *without* the
terminals, API keys, MCP servers, or prompt-engineering vocabulary. Experts
are welcome too — but the normal path never requires them.

## Complete feature list

**💬 Chat & conversation**

- Chat-first by design — streamed conversations with history and
  attachments; no prompt syntax, no templates to learn
- **Skeleton streaming** — you see Collie thinking as it writes, instead of a
  frozen spinner
- **Quick-recap cards** — long answers end with a short summary card of what
  just happened, so you always know where you are
- **"Remember" pill** — Collie visibly shows you when it stores something new
  about you
- **Starter conversation** — on first run Collie greets you, learns your
  name, and you're talking; `/get-started` if you want a tour
- **Chat-stream polish** — smoother, calmer streaming as replies build.

**🧠 Real work, reviewed**

- Plain-English requests become **multi-step plans** you read and approve
  before anything runs
- Central **approval gate** for every consequential action — destructive,
  financial, external writes, sends, and publishing are never silent
- **Per-folder file consent** — grant Collie access to exactly the folders it
  needs; in-scope work runs smoothly, everything else asks first
- **One-tap undo** for every local file change — writes are journaled and
  reversible
- **"Your things" panel** — every deliverable (documents, spreadsheets,
  files, summaries) lands in one reviewable place, named in plain language
- **Subagent observability** — watch live agents working, then get a friendly
  pet popup when they settle
- **Gardener mode** — Collie proposes improvements to its own instructions
  and memory, always as a reviewable, reversible change

**🔌 Bring your own AI**

- Sign in with your existing **ChatGPT** account
- Paste an **API key** — Claude, DeepSeek, OpenRouter, Groq, and any
  OpenAI-compatible provider
- Use a **local model** via Ollama
- **Free Collie account** — sign in from the desktop app using an email link.
  Private chats and model credentials stay on your machine.
- Bundled **models.dev catalogue** — every provider and model at your
  fingertips, auto-refreshed weekly
- Switch models anytime, right from the chat; connections are validated
  before you start

**🧩 Connectors & services**

- **Five official connectors are available to connect in alpha**: Notion,
  Linear, Todoist, Atlassian, and Airtable
- A curated connector catalogue — every other entry honestly labeled
  *Coming soon* until it passes real-account verification
- A flexible connection model (recipes → definitions → connections) that can
  add compatible MCP servers without a Collie release
- Google and Microsoft service bundles in progress

**📱 Collie wherever you are**

- **Telegram messenger** with sender pairing — talk to Collie from your phone
- WhatsApp, Slack, and Discord companions designed and on the way

**⚡ Everyday tools, built in**

- Files, weather, reminders, and memory — local capabilities that need no
  extra accounts
- **Routines & automations** — scheduled tasks that always ask before acting
- **Skills & specialist agents as plain-text files** — read, edit, and share
  them; no programming required

**🎨 Made for humans**

- A **Border Collie companion** for your desktop — moods and reactions;
  friendly, never in charge
- **Collapsible sidebar** — an icon rail that gives chat more room
- Fast, calm desktop app — Electron + React
- **Voice input/output** on the way

**🛡️ Safety & reliability**

- **Local-first everything** — memory, settings, and history in local SQLite;
  private chats and files stay on your machine. Collie uses Supabase to
  verify the account session required to use the desktop app.
- Permissions engine with a broker → classifier → evaluator → store pipeline
- **Rollback-safe updates** — a new version must boot healthy, or Collie
  rolls back to the last good one
- Automatic **recovery from out-of-memory and renderer crashes**
- **CI-qualified releases** — tagged releases pass documented clean-machine
  and immutable-artifact checks
- **Feedback built in** — report a problem or a suggestion from inside the
  app, and it's routed and tracked.

## What you can do with it

| | |
|---|---|
| **💬 Chat about anything** | Streamed conversations with history and attachments. Ask for help, delegate a task, or just talk. |
| **🧠 Real work, reviewed** | Collie turns plain-English requests into multi-step work with visible progress and reviewable plans. |
| **🛡️ Approval where it matters** | Consequential actions — destructive, financial, external writes, sends, publishing — stay centrally gated and approved by you. |
| **↩️ Undo anything** | Local file changes are journaled — one tap reverts them. |
| **📦 Your things, in one place** | Every deliverable lands in a reviewable "Your things" panel, named in plain language. |
| **✨ Sees you thinking** | Skeleton streaming, quick-recap cards, and the "remember" pill keep you oriented. |
| **📝 Agents, skills & routines as files** | Specialist agents, skills, and routines are plain-text files you can read, edit, and share — no programming required. |
| **🧩 Connect the services you use** | Five official connectors are available to connect in alpha (Notion, Linear, Todoist, Atlassian, Airtable); every other catalogue entry stays labeled **Coming soon** until it passes verification. |
| **📱 Collie on your phone** | Talk to Collie from Telegram, wherever you are. WhatsApp, Slack, and Discord companions are designed and on the way. |
| **📁 Everyday tools built in** | Files, weather, reminders, memory, and more — local capabilities that work without extra accounts. |
| **🔁 Stays current** | Rollback-safe built-in updates arrive in the app, no reinstalls. |

## Built on nanobot 🧬

This development branch uses a pinned release of
[HKUDS/nanobot](https://github.com/HKUDS/nanobot) (MIT). Collie's
[Python adapters](collie-core/collie_core/engine/) connect the upstream
agent loop to desktop chat, approved tools, sessions, and providers.
See the [core guide](collie-core/README.md) for upgrade checks.
Attribution and third-party notices live in
[collie-core/THIRD_PARTY_NOTICES.md](collie-core/THIRD_PARTY_NOTICES.md).

## Getting started

### 1. Get Collie

Collie ships installers for **Windows (x64)**, **macOS (ARM64)**, and
**Linux (x64)** on the alpha channel. Download the one for your machine from
[heycollie.com/download](https://heycollie.com/download) (recommended) or from
[GitHub Releases](https://github.com/FoxRick/Collie/releases) — the Release
also carries `SHA256SUMS.txt` and provenance records. Restore from a checksum
if you like to verify before installing. The full source is here too (see
[From source](#from-source-for-developers)).

> The macOS build is **unsigned** during alpha (notarization needs an Apple
> Developer certificate), so you'll approve it on first run. Collie's
> built-in updater rolls new versions back automatically if they don't boot
> healthy.

### 2. Sign in

Downloads are public. Open Collie and choose **Sign in or create an account**.
Follow the email link on the same computer and return to Collie. You can
[create an account on the website](https://heycollie.com/account?mode=signup)
before installing.

### 3. Connect your AI if needed

Connect a model when Collie prompts you.

- **Sign in** with your existing ChatGPT account, or
- **Paste an API key** — Claude, DeepSeek, OpenRouter, Groq, and other
  OpenAI-compatible providers, or
- **Use a local model** such as Ollama.

Collie validates the connection and tells you what it found — *"DeepSeek
connected and selected."* — and you can change models anytime from the chat.

### 4. Just talk

That's it. Collie greets you, asks your name, and remembers it. You don't
write prompts, learn syntax, or configure anything technical first — you just
start talking, and Collie figures out the rest.

## From source (for developers)

The alpha installers are built on **Windows (x64)**, **macOS (ARM64)**, and
**Linux (x64)**; the app also builds and runs from source on Linux for
development. You need Python 3.12, Node.js, and npm:

> Release tags track the desktop version in `collie-ui/package.json`.
> `collie-core/pyproject.toml` records the Python package version and the
> separate `nanobot-ai` dependency pin.

Start at the repository root with a fresh virtual environment. The preview
root below keeps Electron and core data separate from installed profiles.

```powershell
py -3.12 -m venv .venv-next
.\.venv-next\Scripts\python.exe -I tools\build_upstream.py --install --build
cd collie-core
..\.venv-next\Scripts\python.exe -m pytest tests -q
..\.venv-next\Scripts\python.exe -m ruff check collie_core tests

cd ..\collie-ui
npm ci
npm test
npm run typecheck
npm run build
$env:COLLIE_PREVIEW_ROOT = Join-Path $env:TEMP "collie-preview-$([guid]::NewGuid())"
npm run dev
```

Set the public account client configuration before building or running the Electron
shell. Use the project's Supabase URL and publishable key for
COLLIE_SUPABASE_URL and COLLIE_SUPABASE_ANON_KEY. The [account system
specification](docs/engineering/architecture/account-system-spec.md) describes
the browser callback setup.

Do not publish an installer from a local `dist` directory: release candidates
must pass the documented clean-machine and immutable-artifact checks in
[docs/operations/release/](docs/operations/release/).

### Quick feedback during development

From `collie-ui` after `npm ci` and [core setup](collie-core/README.md), run
the following commands with Node 22+ and Python 3.11+. The runner looks for
`collie-core/.venv` first and then `.venv-next`. Budgets are targets for a
prepared Windows checkout. Dependency installation and packaging are separate.

| Command | Target | Coverage |
| --- | --- | --- |
| `npm run test:quick` (also `test:fast`) | ~10 s | Authenticated core chat, streamed output and SQLite persistence in parallel with focused account, startup and packaging tests |
| `npm run test:pr` | 1–3 min | Quick coverage, React chat, focused IPC, provider, permission and recovery tests, engine import boundary, both TypeScript projects and feedback worker |
| `npm run test:full` | 5–15 min | PR checks with all desktop Vitest and backend pytest tests instead of file selections |
| `npm run test:soak` | Weekly on Windows | 30 independent React chat runs with fresh profiles and ports |

`npm run test:renderer` runs one soak iteration. The React app in jsdom sends
through the renderer client and main broker to the real Python core. A loopback
provider responds, then the test checks deltas, the visible reply and saved
messages. The account, native shell and preload bridge are simulated. These
checks use temporary homes and require no account or live provider key. Keep
the existing platform, coverage, build and packaged-app gates for releases.

Every tier prints JSON with overall and per-step wall times in milliseconds.
Use `npm run test:pr -- ../pr-times.json` to save a new report. Concurrent
steps overlap, so compare total `ms` across runs under similar machine load.
For a shorter soak, `npm run test:soak -- ../soak-times.json 3` runs three
iterations and reports nearest-rank p50, p95 and worst wall time.

### Packaged core benchmark

`npm run dist` removes its staging directory after validation. To retain a
local Windows x64 build, use the [installer workflow](.github/workflows/installer-build.yml)
production environment setup, then run these commands from `collie-ui` with Node 22+.

```powershell
npm run build
npm run stage:core
npx electron-builder --win --x64 --dir --publish never
npm run benchmark:core
```

The benchmark defaults to `collie-ui/dist/win-unpacked/resources`. Set
`COLLIE_PACKAGED_RESOURCES` to benchmark another retained resources directory.
Check `provenance.gitSha` in the report against the intended commit.
Use `-- --package-version 0.8.0-alpha.1`
when measuring that earlier build. Cold means a fresh profile with Windows
caches untouched. Warm runs reuse it. The JSON report covers the Python
process through authenticated ping, plus idle CPU and working set. It excludes
Electron and model response time. Set budgets with `--max-cold-ms`,
`--max-warm-ms`, `--max-cpu-percent` and `--max-working-set-mib` after the
npm argument separator. The slowest warm run must meet its budget.

## Architecture

```text
collie-core/   Python 3.11+ runtime
  ├─ collie_core/engine/ adapters for the installed nanobot-ai wheel
  ├─ permissions engine — broker → classifier → evaluator → store
  ├─ SQLite settings & memory
  ├─ services + OAuth, connectors catalogue, routines & automations
  ├─ subagents, plans, Gardener, voice, desktop Border Collie pet
  └─ IPC server (localhost WebSocket) + Telegram messenger

collie-ui/     Electron + React 19 + Tailwind 4 (electron-vite)
  ├─ electron-builder + electron-updater (rollback-safe)
  └─ scripts/stage-core.cjs bundles the Python runtime into the app
```

## Documentation

The public docs live in this repository — start at
[docs/README.md](docs/README.md):

- [Vision](docs/VISION.md) — what Collie is for, and the principles behind it
- [Project map](docs/PROJECT_MAP.md) — repository layout and data flow
- [Security & approval matrix](docs/engineering/security/approval-matrix.md)
  — what needs approval, and why
- [Security policy](SECURITY.md) — how to report a vulnerability
- [Release information](docs/operations/release/README.md) — release status
  and artifact validation
- [Contribution guide](CONTRIBUTING.md)

## Roadmap

Public releases and announcements go through [heycollie.com](https://heycollie.com)
first; the active product decisions live in [docs/product/](docs/product/).
Honest status of what's next:

- **Shipped (alpha):** installers for Windows/macOS/Linux with rollback-safe
  updates and crash recovery; Gardener self-improvement mode; "Your things"
  panel; one-tap undo for file changes; per-folder file consent; collapsible
  sidebar; subagent observability; skeleton streaming, quick-recap cards, and
  the remember pill; the Border Collie companion; onboarding (paste-key connect
  + models.dev catalogue + starter conversation); five connectors (Notion,
  Linear, Todoist, Atlassian, Airtable); Telegram messenger; optional Collie
  account sign-in (identity only, browser magic-link); in-app feedback.
- **In progress (gated / not yet available to users):** a hosted "Collie AI"
  managed model route (implemented, disabled by default, pilot only — no
  public endpoint yet); requester-owned shared sessions across computers
  (implemented behind release flags, needs sign-in + hosted acceptance);
  Google and Microsoft service bundles (pending Collie-owned OAuth app
  registrations); voice.
- **Planned / not started:** notarized macOS builds; subscription billing.

## Contributing

Thanks for helping build Collie! For bugs and feature ideas, open an
[issue](https://github.com/FoxRick/Collie/issues) — search first, and never
report vulnerabilities in public issues (use [SECURITY.md](SECURITY.md)).
For changes, read [CONTRIBUTING.md](CONTRIBUTING.md) and the workspace
instructions in [AGENTS.md](AGENTS.md) before you start. Keep claims honest:
a provider, connector, installer, or release is only "available" after its
verified acceptance checks pass.

## Repository layout

```text
collie-core/           Python runtime: agent loop, tools, approvals, memory, tests
collie-ui/             Electron/React desktop app and packaging
docs/                  Product, engineering, and release documentation
```

The public website is maintained separately (its source is intentionally not
part of this repository).

## License

MIT — see [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md) for the full terms and
the separate treatment of Collie branding, artwork, and third-party marks.
The Python engine includes adapted code from
[HKUDS/nanobot](https://github.com/HKUDS/nanobot) (MIT); attribution and
third-party notices are in
[collie-core/THIRD_PARTY_NOTICES.md](collie-core/THIRD_PARTY_NOTICES.md).
