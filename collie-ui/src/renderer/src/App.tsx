import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { usePendingInvite } from './lib/usePendingInvite'
import { collieClient } from './lib/ipc'
import { initI18n, useT } from './lib/i18n'
import { initTheme } from './lib/theme'
import WelcomeScreen from './screens/WelcomeScreen'
import AccountOnboarding from './screens/AccountOnboarding'
import CollieFace from './components/CollieFace'
import type { AppView } from './lib/navigation'
import { INSTALL_REPAIR_COPY, profileRecoveryMessage } from '../../shared/recovery'
import { BootProbeController, type BootScreen } from './lib/boot-probe'

// The account gate and model setup can render before the chat workspace loads.
const ChatScreen = lazy(() => import('./screens/ChatScreen').catch(() => ({
  default: () => (
    <main className="grid h-full place-content-center gap-3 text-center">
      <p role="alert">Collie couldn’t load chat. Reload to try again.</p>
      <button type="button" className="secondary-button" onClick={() => window.location.reload()}>
        Reload Collie
      </button>
    </main>
  )
})))

export type Screen = BootScreen

export default function App(): React.JSX.Element {
  useEffect(() => {
    initI18n()
    return initTheme()
  }, [])

  return <AccountOnboarding><SignedInApp /></AccountOnboarding>
}

function SignedInApp(): React.JSX.Element {
  const bootProbe = useRef<BootProbeController | null>(null)
  const [screen, setScreen] = useState<Screen>('loading')
  const [view, setView] = useState<AppView>('chat')
  const invitation = usePendingInvite()
  useEffect(() => {
    if (invitation) setView('shared')
  }, [invitation])
  const [replayingOnboarding, setReplayingOnboarding] = useState(false)
  const [autoOpenStarter, setAutoOpenStarter] = useState(false)
  const [offlineMessage, setOfflineMessage] = useState('')
  const [signingOut, setSigningOut] = useState(false)
  const [signOutError, setSignOutError] = useState('')
  const t = useT()

  async function signOut(): Promise<void> {
    setSigningOut(true)
    setSignOutError('')
    try {
      await window.account.signOut()
    } catch {
      setSignOutError('Collie could not sign out. Please try again.')
    } finally {
      setSigningOut(false)
    }
  }

  const signOutAction = (
    <div className="self-center text-center text-sm">
      <button type="button" className="px-2 py-1 underline" disabled={signingOut} onClick={() => void signOut()}>
        {signingOut ? 'Signing out…' : 'Sign out of Collie'}
      </button>
      {signOutError && <p role="alert">{signOutError}</p>}
    </div>
  )

  useEffect(() => {
    let cancelled = false

    const injectSecrets = async (): Promise<number> => {
      // Stored secrets are pushed to the core by the main process over its
      // own connection (core-client.ts). The renderer only learns how many
      // exist for boot decisions — never the values.
      return (await window.collie?.storedSecretCount()) ?? 0
    }

    const probeController = new BootProbeController({
      getStatus: () => collieClient.getStatus(10_000),
      getRecoveryMessage: async () => {
        const core = await window.collie?.coreState()
        return core?.state === 'failed' ? profileRecoveryMessage(core.error) : undefined
      },
      injectSecrets,
      configure: () => collieClient.configure(),
      wakeMessengers: () => collieClient.setMessenger('', {}),
      applyState: (next) => {
        if (next.offlineMessage) setOfflineMessage(next.offlineMessage)
        setScreen(next.screen)
      }
    })

    bootProbe.current = probeController

    // A ready event advances the socket/core generation. Rapid events request
    // a rerun on the one active probe instead of starting concurrent work.
    const offReady = collieClient.on((event) => {
      if (event.type === 'ready' && !cancelled) {
        void probeController.requestProbe(true)
      }
    })

    const boot = async (): Promise<void> => {
      // The core binds its own port; learn it from the main process. The
      // per-boot token is handled entirely in main (core-client.ts broker) —
      // it is never handed to the renderer.
      try {
        const core = await window.collie?.coreState()
        if (core) collieClient.applyEndpoint(core.port)
      } catch {
        // main process unavailable — keep the default endpoint
      }
      if (cancelled) return
      collieClient.connect()
      // The UI-verification preview flag lives in sessionStorage, NOT the URL:
      // renderer security treats any query-string URL as untrusted (see
      // renderer-security.test.ts), so a ?preview=1 URL would break IPC auth.
      // sessionStorage is renderer-side state that survives navigation and
      // keeps the trusted URL untouched.
      if (sessionStorage.getItem('collie.ui-ux-preview') === '1') {
        setScreen('app')
        return
      }
      void probeController.requestProbe()
    }

    void boot()
    return () => {
      cancelled = true
      bootProbe.current = null
      probeController.dispose()
      offReady()
      collieClient.disconnect()
    }
  }, [])

  useEffect(() => {
    // Automations fire in the core; surface them as OS notifications so
    // briefings reach the user even when Collie is in the background.
    const off = collieClient.on((event) => {
      if (event.type !== 'automation') return
      try {
        if (Notification.permission === 'granted' || Notification.permission === 'default') {
          const body = (event.content || '').slice(0, 180)
          new Notification(`🔔 ${event.name}`, { body, silent: false })
        }
      } catch {
        // notifications unavailable — the message still lands in the chat
      }
    })
    return off
  }, [])

  if (screen === 'loading') {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-4">
        <CollieFace size={80} />
        <div className="text-lg font-medium">{t('app.loading')}</div>
        <div className="collie-thinking text-sm" style={{ color: 'var(--collie-text-muted)' }}>
          {t('app.loadingSub')}
        </div>
      </div>
    )
  }

  if (screen === 'recovery') {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-4 p-6">
        <CollieFace size={80} />
        <h1 className="text-lg font-medium">
          {offlineMessage === INSTALL_REPAIR_COPY ? 'Collie needs repair' : "Collie couldn't open this profile"}
        </h1>
        <p className="max-w-sm text-center text-sm" role="alert">{offlineMessage}</p>
        {signOutAction}
      </div>
    )
  }

  if (screen === 'offline') {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-4 p-6">
        <CollieFace size={80} />
        <div className="text-lg font-medium">Collie can't connect</div>
        <div className="max-w-sm text-center text-sm" style={{ color: 'var(--collie-text-muted)' }}>
          {offlineMessage || "Collie's engine didn't start. Restart the app and give it another try."}
        </div>
        <button
          onClick={() => {
            setScreen('loading')
            void bootProbe.current?.requestProbe()
          }}
          className="rounded-lg px-4 py-2 font-medium transition"
          style={{ background: 'var(--collie-btn-primary-bg)', color: 'var(--collie-btn-primary-text)' }}
        >
          Try again
        </button>
        {signOutAction}
      </div>
    )
  }

  if (screen === 'welcome' || replayingOnboarding) {
    return (
      <WelcomeScreen
        onDone={() => {
          setScreen('app')
          setReplayingOnboarding(false)
          // Straight to chat: ChatScreen opens the starter conversation.
          setAutoOpenStarter(true)
        }}
        onCancel={replayingOnboarding ? () => setReplayingOnboarding(false) : undefined}
        accountAction={replayingOnboarding ? undefined : signOutAction}
      />
    )
  }

  return (
    <Suspense fallback={<div className="grid h-full place-items-center" role="status">{t('app.loading')}</div>}>
      <ChatScreen
        activeView={view}
        onNavigate={setView}
        autoOpenStarter={autoOpenStarter}
        onRedoOnboarding={() => {
          setReplayingOnboarding(true)
        }}
      />
    </Suspense>
  )
}
