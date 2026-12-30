/**
 * Collie account sign-in (account-system-spec.md §6): PKCE + localhost
 * callback, Claude-Desktop style — the user signs in in their system browser
 * and the app picks the session back up from a local redirect.
 *
 * Flow: Settings → "Sign in" → the app generates a PKCE verifier/challenge,
 * starts a single-use HTTP listener on 127.0.0.1:8123 and opens Collie's
 * email sign-in page in the system browser. The email link redirects to
 * `http://127.0.0.1:8123/callback?code=...`, the app exchanges the code for
 * tokens with Supabase's PKCE token endpoint, and the session is stored
 * encrypted at rest with Electron safeStorage (same pattern as secrets.ts).
 *
 * The localhost port is FIXED (8123) because Supabase validates `redirect_to`
 * against a configured allowlist — a wildcard port cannot be guaranteed. If
 * the port is taken, sign-in fails with a clear message instead of silently
 * moving ports.
 */
import { app, safeStorage, shell } from 'electron'
import { createHash, randomBytes } from 'crypto'
import { createServer, type Server } from 'http'
import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'fs'
import { dirname, join } from 'path'
import { SUPABASE_ANON_KEY, SUPABASE_URL } from '../shared/account-config'
import { resetSecureStorageCache, secureStorageAvailable } from './secrets'

/** Fixed callback port — must match the Supabase redirect allowlist. */
export const CALLBACK_PORT = 8123
export const CALLBACK_HOST = '127.0.0.1'
export const SIGN_IN_TIMEOUT_MS = 5 * 60 * 1000

const CALLBACK_SUCCESS_HTML =
  '<!doctype html><html><head><meta charset="utf-8"><title>Collie sign-in</title></head>' +
  '<body style="font-family:system-ui,sans-serif;padding:48px;max-width:520px">' +
  '<h1>You are signed in 🐕</h1>' +
  '<p>You can close this tab and go back to Collie.</p></body></html>'
const CALLBACK_CANCELLED_HTML =
  '<!doctype html><html><head><meta charset="utf-8"><title>Collie sign-in</title></head>' +
  '<body style="font-family:system-ui,sans-serif;padding:48px;max-width:520px">' +
  '<h1>Sign-in cancelled</h1>' +
  '<p>No problem — you can close this tab and go back to Collie.</p></body></html>'
const CALLBACK_FAILED_HTML =
  '<!doctype html><html><head><meta charset="utf-8"><title>Collie sign-in</title></head>' +
  '<body><h1>Sign-in could not be completed</h1>' +
  '<p>Return to Collie and start sign-in again.</p></body></html>'
const CALLBACK_STALE_HTML =
  '<!doctype html><html><head><meta charset="utf-8"><title>Collie sign-in</title></head>' +
  '<body><h1>This sign-in link is out of date</h1>' +
  '<p>Open the latest sign-in email, or return to Collie to start again.</p></body></html>'
const CALLBACK_HEADERS = {
  'Content-Type': 'text/html; charset=utf-8',
  'Cache-Control': 'no-store',
  'Referrer-Policy': 'no-referrer'
}

export interface AccountState {
  signedIn: boolean
  email: string | null
  /** Epoch milliseconds, or null when unknown. */
  expiresAt: number | null
  /**
   * Early-access status from the `early_access` table (spec §4): 'granted'
   * when the row says so, 'waiting' while on the list, 'unknown' when the
   * lookup can't run (offline, unconfigured build, not signed in).
   */
  access: 'granted' | 'waiting' | 'unknown'
}

export interface StoredSession {
  access_token: string
  refresh_token: string
  /** Epoch milliseconds. */
  expires_at: number
  email: string
}

export interface VerifiedAccount {
  id: string
  email: string | null
  accessToken: string
  expiresAt: number
}

/** All fields stored as safeStorage-encrypted base64 blobs (secrets.ts style). */
interface AuthFile {
  access_token: string
  refresh_token: string
  expires_at: string
  email: string
}

interface TokenResponse {
  access_token?: unknown
  refresh_token?: unknown
  expires_in?: unknown
  user?: { email?: unknown }
}

/* ------------------------------------------------------------------ *
 * PKCE
 * ------------------------------------------------------------------ */

function base64UrlEncode(buffer: Buffer): string {
  return buffer.toString('base64url')
}

/** PKCE pair per RFC 7636: 32 random bytes → S256 challenge. */
export function createPkcePair(): { verifier: string; challenge: string } {
  const verifier = base64UrlEncode(randomBytes(32))
  const challenge = base64UrlEncode(createHash('sha256').update(verifier).digest())
  return { verifier, challenge }
}

/**
 * Decode a JWT payload for display purposes only (email / exp). No signature
 * verification — Supabase tokens are trusted because they came over HTTPS
 * from the real authorize endpoint; this is UI convenience, not auth.
 */
export function decodeJwtPayload(
  token: string
): { email?: unknown; exp?: unknown } | null {
  const parts = token.split('.')
  if (parts.length !== 3) return null
  try {
    const payload = JSON.parse(Buffer.from(parts[1], 'base64url').toString('utf8')) as Record<
      string,
      unknown
    >
    return payload
  } catch {
    return null
  }
}

/* ------------------------------------------------------------------ *
 * Encrypted token store (mirrors the secrets.ts file style)
 * ------------------------------------------------------------------ */

function authFilePath(): string {
  return join(app.getPath('userData'), 'auth.json')
}

function readAuthFile(): AuthFile | null {
  try {
    const path = authFilePath()
    if (!existsSync(path)) return null
    const raw = JSON.parse(readFileSync(path, 'utf-8')) as Record<string, unknown>
    if (typeof raw.access_token !== 'string' || typeof raw.refresh_token !== 'string') {
      return null
    }
    return {
      access_token: raw.access_token,
      refresh_token: raw.refresh_token,
      expires_at: typeof raw.expires_at === 'string' ? raw.expires_at : '',
      email: typeof raw.email === 'string' ? raw.email : ''
    }
  } catch {
    return null
  }
}

/** Staged write: write a temp file, then rename over the target (atomic). */
function writeAuthFile(file: AuthFile): void {
  const path = authFilePath()
  mkdirSync(dirname(path), { recursive: true })
  const tmpPath = `${path}.tmp`
  // Defense-in-depth: fields are safeStorage-encrypted, but keep the session
  // file owner-only anyway (0600). Windows ignores POSIX modes; DPAPI already
  // scopes decryption to the user account there.
  writeFileSync(tmpPath, JSON.stringify(file, null, 2), { encoding: 'utf-8', mode: 0o600 })
  renameSync(tmpPath, path)
  try {
    chmodSync(path, 0o600)
  } catch {
    // best effort: mode enforcement is defense-in-depth, not correctness
  }
}

/** Persist a session, encrypting every field with safeStorage. */
let storedSessionDisabled = false

export function saveAccountSession(session: StoredSession): boolean {
  if (!session.access_token || !secureStorageAvailable()) return false
  try {
    const encrypt = (value: string): string =>
      safeStorage.encryptString(value).toString('base64')
    writeAuthFile({
      access_token: encrypt(session.access_token),
      refresh_token: encrypt(session.refresh_token),
      expires_at: encrypt(String(session.expires_at)),
      email: encrypt(session.email)
    })
    storedSessionDisabled = false
    return true
  } catch {
    return false
  }
}

/** Read the stored session back, decrypting defensively. */
export function getStoredSession(): StoredSession | null {
  if (storedSessionDisabled || !secureStorageAvailable()) return null
  const file = readAuthFile()
  if (!file) return null
  try {
    const decrypt = (blob: string): string =>
      safeStorage.decryptString(Buffer.from(blob, 'base64'))
    return {
      access_token: decrypt(file.access_token),
      refresh_token: decrypt(file.refresh_token),
      expires_at: Number.parseInt(decrypt(file.expires_at), 10) || 0,
      email: decrypt(file.email)
    }
  } catch {
    // Unreadable/corrupt blob → treat as signed out rather than crash.
    return null
  }
}

/** Remove the stored session (no-op when nothing is stored). */
let revision = 0
let verified: VerifiedAccount | null = null
let verification: Promise<VerifiedAccount | null> | null = null

export function clearAccountSession(): boolean {
  storedSessionDisabled = true
  revision += 1
  verified = null
  verification = null
  try {
    rmSync(authFilePath(), { force: true })
    return true
  } catch {
    return false
  }
}

const SIGNED_OUT: AccountState = {
  signedIn: false, email: null, expiresAt: null, access: 'unknown'
}

function sessionExpiry(session: StoredSession): number {
  const exp = decodeJwtPayload(session.access_token)?.exp
  const jwtExpiry = typeof exp === 'number' && Number.isFinite(exp) ? exp * 1000 : 0
  if (jwtExpiry && session.expires_at) return Math.min(jwtExpiry, session.expires_at)
  return jwtExpiry || session.expires_at
}

/**
 * Look up the signed-in user's early-access status (spec §4: `early_access`
 * row keyed by auth email; RLS limits SELECT to the owner's own row).
 * Returns 'unknown' on anything unexpected — the UI treats that as neutral.
 */
export async function fetchAccessStatus(accessToken: string): Promise<AccountState['access']> {
  const baseUrl = SUPABASE_URL.replace(/\/+$/, '')
  if (!baseUrl || !SUPABASE_ANON_KEY || !accessToken) return 'unknown'
  const payload = decodeJwtPayload(accessToken)
  const email = typeof payload?.email === 'string' ? payload.email : ''
  if (!email) return 'unknown'
  try {
    const url =
      `${baseUrl}/rest/v1/early_access?select=status&email=eq.${encodeURIComponent(email)}`
    const response = await fetch(url, {
      headers: {
        apikey: SUPABASE_ANON_KEY,
        Authorization: `Bearer ${accessToken}`
      },
      signal: AbortSignal.timeout(8_000)
    })
    if (!response.ok) return 'unknown'
    const rows = (await response.json().catch(() => null)) as
      | { status?: unknown }[]
      | null
    const status = rows?.[0]?.status
    return status === 'granted' || status === 'waiting' ? status : 'unknown'
  } catch {
    return 'unknown'
  }
}

async function refreshSession(session: StoredSession): Promise<StoredSession | null> {
  const baseUrl = SUPABASE_URL.replace(/\/+$/, '')
  const anonKey = SUPABASE_ANON_KEY
  if (!baseUrl || !anonKey || !session.refresh_token) return null
  try {
    const response = await fetch(`${baseUrl}/auth/v1/token?grant_type=refresh_token`, {
      method: 'POST',
      headers: {
        apikey: anonKey,
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ refresh_token: session.refresh_token }),
      redirect: 'error',
      signal: AbortSignal.timeout(10_000)
    })
    if (!response.ok) return null
    const data = (await response.json().catch(() => null)) as TokenResponse | null
    if (!data || typeof data.access_token !== 'string' || !data.access_token) return null
    const refreshed: StoredSession = {
      access_token: data.access_token,
      refresh_token:
        typeof data.refresh_token === 'string' && data.refresh_token
          ? data.refresh_token
          : session.refresh_token,
      expires_at:
        typeof data.expires_in === 'number' && Number.isFinite(data.expires_in)
          ? Date.now() + data.expires_in * 1000
          : 0,
      email: typeof data.user?.email === 'string' ? data.user.email : session.email
    }
    return refreshed
  } catch {
    return null
  }
}

async function verifySession(session: StoredSession): Promise<VerifiedAccount> {
  const expiresAt = sessionExpiry(session)
  if (expiresAt <= Date.now()) throw new Error('Your session expired. Sign in again.')
  const baseUrl = SUPABASE_URL.replace(/\/+$/, '')
  const response = await fetch(baseUrl + '/auth/v1/user', {
    headers: { apikey: SUPABASE_ANON_KEY, Authorization: 'Bearer ' + session.access_token },
    redirect: 'error',
    signal: AbortSignal.timeout(10_000)
  })
  const user = await response.json().catch(() => null) as {
    id?: unknown; email?: unknown; email_confirmed_at?: unknown; is_anonymous?: unknown
  } | null
  if (!response.ok || typeof user?.id !== 'string' || !user.id ||
      typeof user.email !== 'string' || !user.email ||
      typeof user.email_confirmed_at !== 'string' || !user.email_confirmed_at ||
      user.is_anonymous || expiresAt <= Date.now()) {
    throw new Error('Collie could not verify your sign-in. Check your email and try again.')
  }
  return { id: user.id, email: user.email, accessToken: session.access_token, expiresAt }
}

/** Share refresh and verification across startup, settings and cloud features. */
export function verifyStoredAccount(refreshBeforeMs = 0): Promise<VerifiedAccount | null> {
  if (verification) return verification
  const stored = getStoredSession()
  if (!stored || !SUPABASE_URL || !SUPABASE_ANON_KEY) return Promise.resolve(null)
  const startedAt = revision
  verification = (async () => {
    let session = stored
    if (sessionExpiry(session) <= Date.now() + refreshBeforeMs && session.refresh_token) {
      const refreshed = await refreshSession(session)
      if (startedAt !== revision) return null
      if (refreshed) {
        if (!saveAccountSession(refreshed)) return null
        session = refreshed
      }
    }
    if (verified?.accessToken === session.access_token &&
        verified.expiresAt === sessionExpiry(session) &&
        verified.expiresAt > Date.now()) return verified
    const account = await verifySession(session).catch(() => null)
    if (startedAt !== revision) return null
    verified = account
    return account
  })().finally(() => {
    if (startedAt === revision) verification = null
  })
  return verification
}

export async function getAccountState(): Promise<AccountState> {
  const startedAt = revision
  const account = await verifyStoredAccount()
  if (!account) return SIGNED_OUT
  const access = await fetchAccessStatus(account.accessToken)
  if (startedAt !== revision || account.expiresAt <= Date.now()) return SIGNED_OUT
  return { signedIn: true, email: account.email, expiresAt: account.expiresAt, access }
}

export async function getVerifiedAccount(): Promise<VerifiedAccount> {
  const account = await verifyStoredAccount()
  if (!account) throw new Error('Sign in to use shared conversations.')
  return account
}

/* ------------------------------------------------------------------ *
 * Sign-in / sign-out
 * ------------------------------------------------------------------ */

/**
 * Accept one state-bound callback and show success only after the session
 * has been exchanged and saved.
 */
function waitForAccountCallback(
  server: Server,
  timeoutMs: number,
  expectedState: string,
  finishSignIn: (code: string) => Promise<VerifiedAccount>
): Promise<VerifiedAccount> {
  return new Promise((resolve, reject) => {
    let consumed = false
    const timer = setTimeout(() => {
      reject(new Error("Sign-in didn't finish. Please try again."))
    }, timeoutMs)
    server.once('close', () => {
      clearTimeout(timer)
      reject(new Error('Sign-in was closed.'))
    })
    server.on('request', async (req, res) => {
      if (req.method !== 'GET') {
        res.writeHead(405).end('Method not allowed')
        return
      }
      // Login-CSRF defense in depth (issue #106): the listener sits on a
      // fixed, well-known port while the browser flow is in flight. Requiring
      // the exact Host blocks common DNS-rebinding delivery, and rejecting an
      // Origin blocks common cross-site fetch/XHR delivery (a top-level
      // browser redirect normally sends no Origin). The per-attempt OAuth
      // `state` nonce additionally binds the callback to this sign-in flow, so
      // a code minted for a different (or none) attempt is rejected before it
      // is exchanged — closing the login-CSRF / account-hijack surface.
      const host = (req.headers.host ?? '').toLowerCase()
      if (host !== `${CALLBACK_HOST}:${CALLBACK_PORT}`) {
        res.writeHead(404).end('Not found')
        return
      }
      if (req.headers.origin !== undefined) {
        res.writeHead(400).end('Bad request')
        return
      }
      let url: URL
      try {
        url = new URL(req.url ?? '/', `http://${CALLBACK_HOST}`)
      } catch {
        res.writeHead(400).end('Bad request')
        return
      }
      if (url.pathname !== '/callback') {
        res.writeHead(404).end('Not found')
        return
      }
      if (url.searchParams.get('state') !== expectedState) {
        res.writeHead(400, CALLBACK_HEADERS).end(CALLBACK_STALE_HTML)
        return
      }
      if (consumed) {
        res.writeHead(409).end('Sign-in callback already received')
        return
      }
      const authError = url.searchParams.get('error')
      const code = url.searchParams.get('code') ?? ''
      if (!authError && !code) {
        res.writeHead(400).end('Missing code')
        return
      }
      consumed = true
      clearTimeout(timer)
      if (authError) {
        const cancelled = authError === 'access_denied' && !url.searchParams.has('error_code')
        res.writeHead(cancelled ? 200 : 400, CALLBACK_HEADERS)
        res.end(cancelled ? CALLBACK_CANCELLED_HTML : CALLBACK_FAILED_HTML)
        reject(new Error(cancelled ? 'Sign-in was cancelled.' : 'The sign-in link did not work. Please try again.'))
        return
      }
      try {
        const account = await finishSignIn(code)
        res.writeHead(200, CALLBACK_HEADERS).end(CALLBACK_SUCCESS_HTML)
        resolve(account)
      } catch (error) {
        res.writeHead(500, CALLBACK_HEADERS).end(CALLBACK_FAILED_HTML)
        reject(error)
      }
    })
    server.on('error', (error) => {
      clearTimeout(timer)
      reject(error)
    })
  })
}

function closeServer(server: Server): void {
  try {
    server.close()
    server.closeAllConnections()
  } catch {
    // already closed
  }
}

function storageRecovery(): string {
  switch (process.platform) {
    case 'linux':
      return 'Unlock GNOME Keyring or KWallet and try again. If this continues, quit Collie and reopen it from your desktop session.'
    case 'darwin':
      return 'Unlock your Mac’s Keychain and try again.'
    default:
      return 'Sign back in to Windows and try again.'
  }
}

/**
 * Start the browser sign-in flow and return the resulting account state.
 * Throws a user-facing error when the app is not configured or the fixed
 * callback port is already in use.
 */
export async function startAccountSignIn(
  options: { timeoutMs?: number; signal?: AbortSignal } = {}
): Promise<VerifiedAccount> {
  const baseUrl = SUPABASE_URL.replace(/\/+$/, '')
  const anonKey = SUPABASE_ANON_KEY
  if (!baseUrl || !anonKey) {
    throw new Error('Collie account sign-in is not configured for this build yet.')
  }
  // Check before requesting a one-time email. A previous failed probe may
  // predate the user unlocking their keyring.
  resetSecureStorageCache()
  if (!secureStorageAvailable()) {
    throw new Error(`Collie needs secure storage to sign you in. ${storageRecovery()}`)
  }
  const startedAt = revision
  const timeoutMs = options.timeoutMs ?? SIGN_IN_TIMEOUT_MS
  const { verifier, challenge } = createPkcePair()
  // Per-attempt OAuth `state` nonce (issue #106): binds the callback to THIS
  // sign-in flow so a code minted for a different attempt is never exchanged.
  const state = base64UrlEncode(randomBytes(32))

  const server = createServer()
  await new Promise<void>((resolve, reject) => {
    server.once('error', (error: NodeJS.ErrnoException) => {
      if (error.code === 'EADDRINUSE') {
        reject(
          new Error(
            `Another app is using the port Collie needs for sign-in ` +
              `(${CALLBACK_HOST}:${CALLBACK_PORT}). Close that app and try again.`
          )
        )
        return
      }
      reject(error)
    })
    server.listen(CALLBACK_PORT, CALLBACK_HOST, resolve)
  })

  // The fragment keeps the state and challenge out of Worker request logs.
  const browserUrl = new URL('https://heycollie.com/account/desktop')
  browserUrl.hash = new URLSearchParams({ state, code_challenge: challenge }).toString()
  const cancel = (): void => closeServer(server)
  try {
    options.signal?.throwIfAborted()
    options.signal?.addEventListener('abort', cancel, { once: true })
    const [account] = await Promise.all([
      waitForAccountCallback(server, timeoutMs, state, (code) =>
        exchangeAccountCode(baseUrl, anonKey, code, verifier, startedAt, options.signal)
      ),
      shell.openExternal(browserUrl.toString())
    ])
    return account
  } finally {
    options.signal?.removeEventListener('abort', cancel)
    closeServer(server)
  }
}

async function exchangeAccountCode(
  baseUrl: string,
  anonKey: string,
  code: string,
  verifier: string,
  startedAt: number,
  signal?: AbortSignal
): Promise<VerifiedAccount> {
  const response = await fetch(`${baseUrl}/auth/v1/token?grant_type=pkce`, {
    method: 'POST',
    headers: {
      apikey: anonKey,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ auth_code: code, code_verifier: verifier }),
    redirect: 'error',
    signal: AbortSignal.timeout(10_000)
  })
  if (!response.ok) {
    throw new Error(
      `Sign-in could not be completed (${response.status}). Please try again.`
    )
  }
  const data = (await response.json().catch(() => null)) as TokenResponse | null
  if (!data || typeof data.access_token !== 'string' || !data.access_token) {
    throw new Error('Sign-in came back without a session token. Please try again.')
  }
  const expiresAt =
    typeof data.expires_in === 'number' && Number.isFinite(data.expires_in)
      ? Date.now() + data.expires_in * 1000
      : 0
  const session: StoredSession = {
    access_token: data.access_token,
    refresh_token: typeof data.refresh_token === 'string' ? data.refresh_token : '',
    expires_at: expiresAt,
    email: typeof data.user?.email === 'string' ? data.user.email : ''
  }
  const account = await verifySession(session)
  signal?.throwIfAborted()
  if (startedAt !== revision) throw new Error('Sign-in was closed.')
  resetSecureStorageCache()
  if (!saveAccountSession(session)) {
    throw new Error(`Collie could not save your sign-in securely. ${storageRecovery()}`)
  }
  revision += 1
  verification = null
  verified = account
  return account
}

/** Clear local credentials first, then revoke this Supabase session. */
export async function signOut(): Promise<AccountState> {
  const session = getStoredSession()
  const cleared = clearAccountSession()
  const baseUrl = SUPABASE_URL.replace(/\/+$/, '')
  if (session?.access_token && baseUrl && SUPABASE_ANON_KEY) {
    try {
      await fetch(`${baseUrl}/auth/v1/logout?scope=local`, {
        method: 'POST',
        headers: {
          apikey: SUPABASE_ANON_KEY,
          Authorization: `Bearer ${session.access_token}`,
          'Content-Type': 'application/json'
        },
        redirect: 'error',
        signal: AbortSignal.timeout(8_000)
      })
    } catch {
      // Best-effort: local sign-out proceeds even if the server call fails.
    }
  }
  if (!cleared) throw new Error('Collie could not remove the saved sign-in from this computer.')
  return SIGNED_OUT
}
