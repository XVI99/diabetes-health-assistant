export type PersonalFile = {
  id: string
  owner_id: string
  media_type: string
  size: number
  created_at: number
  state: string
}
export type FileGrant = {
  id: string
  recipient_id: string
  expires_at: number
  revoked_at: number | null
  purpose: 'view'
}
export type FileAccessEvent = {
  id: string
  actor_id: string
  action: string
  outcome: string
  created_at: number
}
