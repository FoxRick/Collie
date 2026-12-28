/** Content-free counters from this device, ordered oldest first. */
export interface UsageBucket {
  start: string
  messages: number
  tokens: number
  incomplete: boolean
  legacy: boolean
}

export interface UsageDashboard {
  hourly: UsageBucket[]
  daily: UsageBucket[]
  weekly: UsageBucket[]
  monthly: UsageBucket[]
  has_legacy: boolean
}
