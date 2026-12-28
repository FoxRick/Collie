import { useEffect, useState } from 'react'
import { ChartNoAxesColumn, ChevronDown } from 'lucide-react'
import type { UsageDashboard } from '../../../../shared/usage'
import { resolveLocale, ui } from '../../lib/i18n'
import { collieClient } from '../../lib/ipc'

const periods = {
  hourly: { label: 'Hourly', span: '{n} hours' },
  daily: { label: 'Daily', span: '{n} days' },
  weekly: { label: 'Weekly', span: '{n} weeks' },
  monthly: { label: 'Monthly', span: '{n} months' }
} as const
type Period = keyof typeof periods

export default function UsagePanel({ providerIds }: { providerIds?: string }): React.JSX.Element {
  const [open, setOpen] = useState(false)
  return (
    <section className="settings-card min-w-0">
      <button
        type="button"
        className="flex w-full items-center gap-2 text-sm font-semibold"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <ChartNoAxesColumn aria-hidden size={17} />
        {ui('Usage on this device')}
        <ChevronDown aria-hidden size={16} className={open ? 'ml-auto rotate-180' : 'ml-auto'} />
      </button>
      {open && <UsageReport key={providerIds} />}
    </section>
  )
}

function UsageReport(): React.JSX.Element {
  const [period, setPeriod] = useState<Period>('daily')
  const [data, setData] = useState<UsageDashboard | 'failed' | null>(null)
  const [request, setRequest] = useState(0)

  useEffect(() => {
    let active = true
    setData(null)
    collieClient.getUsageDashboard().then(
      (result) => { if (active) setData(result) },
      () => { if (active) setData('failed') }
    )
    return () => { active = false }
  }, [request])

  if (data === 'failed') {
    return (
      <div className="mt-4 flex flex-wrap items-center gap-3 text-sm" role="alert">
        {ui('I couldn’t load your usage.')}
        <button type="button" className="settings-button" onClick={() => setRequest(request + 1)}>
          {ui('Try again')}
        </button>
      </div>
    )
  }
  if (!data) return <p className="mt-4 text-sm" role="status">{ui('Loading usage…')}</p>

  const rows = data[period].slice().reverse()
  const hourly = period === 'hourly'
  const legacy = rows.some((row) => row.legacy)
  const partial = rows.some((row) => row.incomplete)
  const messages = rows.reduce((sum, row) => sum + row.messages, 0)
  const tokens = rows.reduce((sum, row) => sum + row.tokens, 0)
  const maxMessages = Math.max(1, ...rows.map((row) => row.messages))
  const maxTokens = Math.max(1, ...rows.map((row) => row.tokens))
  const number = new Intl.NumberFormat(resolveLocale())
  const count = (value: number, incomplete: boolean): string =>
    incomplete ? (value ? number.format(value) + '*' : '—') : number.format(value)

  // Keep core's local calendar labels intact, even if the device changes zones.
  const date = new Intl.DateTimeFormat(resolveLocale(), {
    timeZone: 'UTC', month: 'short',
    ...(period === 'monthly' ? { year: 'numeric' } : { day: 'numeric' }),
    ...(hourly ? { hour: 'numeric', minute: '2-digit' } : {})
  })
  const showOffset = hourly && new Set(rows.map((row) => row.start.slice(-6))).size > 1
  const label = (start: string): string => date.format(new Date(start.slice(0, 16) + 'Z'))

  return (
    <div className="mt-4 grid min-w-0 gap-3 text-xs">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label={ui('Group by')}>
        {(Object.keys(periods) as Period[]).map((key) => (
          <button
            type="button"
            key={key}
            className={period === key ? 'settings-button is-selected' : 'settings-button'}
            aria-pressed={period === key}
            onClick={() => setPeriod(key)}
          >
            {ui(periods[key].label)}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 text-[var(--muted)]">
        <span>{ui('Personal chats with saved providers · Local time')}</span>
        <button type="button" className="underline underline-offset-2" onClick={() => setRequest(request + 1)}>
          {ui('Refresh')}
        </button>
      </div>
      {period === 'weekly' && <p>{ui('Weeks start on Monday.')}</p>}
      {(legacy || (hourly && data.has_legacy)) && (
        <p>{hourly
          ? ui('Older daily counts have no hourly breakdown. Only recorded hours are included.')
          : ui('Rows marked UTC include older daily counts kept on their UTC dates. Older token counts may be estimates.')}</p>
      )}
      {(partial || (hourly && legacy)) && (
        <p>{ui('* Partial counts. A dash means no count is available.')}</p>
      )}
      {!messages && !tokens && !legacy ? (
        <p role="status">{ui('No usage recorded for this period.')}</p>
      ) : (
        <div className="max-h-96 overflow-auto" tabIndex={0}>
          <table className="w-full text-right tabular-nums" aria-label={ui(periods[period].label)}>
            <thead className="sticky top-0 bg-[var(--card)]">
              <tr>
                <th className="pb-2 text-left align-bottom" scope="col">
                  {ui('Total')} · {ui(periods[period].span, { n: rows.length })}
                </th>
                <th className="pb-2 pl-3" scope="col">
                  {ui('Messages')}
                  <div className="text-lg">{count(messages, hourly && legacy)}</div>
                </th>
                <th className="pb-2 pl-3" scope="col">
                  {ui('Tokens')}
                  <div className="text-lg">{count(tokens, partial || (hourly && legacy))}</div>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.start} className="border-t border-[var(--line)]">
                  <th scope="row" className="py-2 text-left font-medium">
                    <time dateTime={row.start}>{label(row.start)}</time>
                    {showOffset && ' UTC' + row.start.slice(-6)}
                    {!hourly && row.legacy && <span className="ml-1 text-[var(--muted)]">UTC</span>}
                  </th>
                  <td className="py-2 pl-3">
                    {count(row.messages, hourly && row.legacy)}
                    <div className="ml-auto h-0.5 rounded-full bg-[var(--grass)]" style={{ width: row.messages / maxMessages * 100 + '%' }} />
                  </td>
                  <td className="py-2 pl-3">
                    {count(row.tokens, row.incomplete || (hourly && row.legacy))}
                    <div className="ml-auto h-0.5 rounded-full bg-[var(--collie-sky)]" style={{ width: row.tokens / maxTokens * 100 + '%' }} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
