import { desktopCapabilities, supports } from '../../../../shared/engine'
import { useEngine } from '../../lib/engine'

const labels = {
  skills: 'Skills',
  subagents: 'Agents',
  temporary_chat: 'Temporary chat',
  routines: 'Routines',
  native_control: 'Notepad control (experimental)'
}

export default function EngineDiagnostics(): React.JSX.Element {
  const engine = useEngine()
  return (
    <div className="mt-3 text-sm" role="status">
      <h4>Local engine</h4>
      {engine === 'waiting' ? (
        <p>Waiting for Collie to reconnect. If this continues, restart the app.</p>
      ) : engine === 'incompatible' ? (
        <p>Collie could not verify this engine. Restart the app or check for an update.</p>
      ) : engine === 'legacy' ? (
        <p>This older engine does not report its version or supported features.</p>
      ) : (
        <>
          <p>{engine.source === 'vendored' ? 'Built-in (vendored)' : 'Upstream'} {engine.version}</p>
          <ul>
            {desktopCapabilities.filter(name => name !== 'native_control' || supports(engine, name)).map((name) => (
              <li key={name}>{labels[name]} · {supports(engine, name) ? 'Supported' : 'Unavailable'}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}
