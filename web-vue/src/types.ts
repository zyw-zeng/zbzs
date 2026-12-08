export type Role = 'platform_admin' | 'merchant'

export interface AccountUser {
  id: string
  username: string
  role: Role
  workspace_id?: string | null
  workspace_name?: string | null
  valid_until?: string | null
  status?: string
  capabilities?: string[]
}

export interface LoginResult {
  access_token: string
  refresh_token: string
  expires_in: number
  user: AccountUser
}

export interface MetricCard {
  label: string
  value: number | string
  change?: string
  tone?: 'blue' | 'green' | 'amber' | 'violet'
}

export interface DashboardData {
  as_of?: string
  active_users?: number
  active_sessions?: number
  online_devices?: number
  session_count?: number
  reply_count?: number
  incident_count?: number
  incident_session_count?: number
  summary?: Record<string, number | string | null | Record<string, number>>
  sessions?: { items: SessionSummary[]; next_cursor?: string | null }
  items?: SessionSummary[]
  window_start?: string
  window_end?: string
  account_status?: Record<string, number>
  trends?: { items?: Array<Record<string, string | number>> }
  exceptions?: { items?: Array<{ code: string; count: number }> }
  comment_outcomes?: { items?: Array<{ source: string; received: number; played: number }> }
  playback_latency?: { items?: Array<{ source: string; p50_ms: number | null; sample_count: number }> }
  [key: string]: unknown
}

export interface SessionSummary {
  id: string
  room_label?: string
  workspace_name?: string
  source?: string
  status?: string
  started_at?: string | null
  ended_at?: string | null
  reply_count?: number
  incident_count?: number
}

export interface OperationSnapshot {
  as_of?: string
  source_mode?: string
  summary?: Record<string, number | null>
  workers?: Array<Record<string, unknown>>
  sessions?: Array<Record<string, unknown>>
  alerts?: Array<Record<string, unknown>>
}

export interface VoiceProfile {
  id: string
  label: string
  provider: string
  model?: string | null
  provider_voice_id?: string
  enabled?: boolean
  is_default?: boolean
  etag?: string
}

export interface Room {
  id: string
  label: string
  room_key?: string
  platform?: string
  status?: string
  authorized?: boolean
  allow_playback?: boolean | null
  authorization_window?: { effective_valid_until?: string | null; limiting_factor?: string } | null
}

export interface RealtimeEvent {
  event: string
  id?: string
  data: { topics?: string[]; revision?: string; as_of?: string; code?: string }
}
