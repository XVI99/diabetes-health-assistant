import type { Assessment, Answer } from './types'

export interface User {
  id: string
  username: string
  display_name: string
  role: 'user' | 'admin'
  csrf: string
}
export interface SavedAssessment extends Assessment {
  record_id: string
  created_at: string
}
export interface AssessmentRecord {
  id: string
  user_id: string
  created_at: string
  result: Assessment
}
export interface Comparison {
  comparable: boolean
  score_delta: number | null
  changes: { field: string; before: number; after: number }[]
  notice: string
}
export interface Conversation {
  id: string
  title: string
  assessment_id: string | null
  revision: number
}
export interface ChatMessage {
  id: string
  sequence: number
  role: 'user' | 'assistant'
  content: Partial<Answer> & { text?: string }
}
export type Candidate =
  | {
      status: 'complete' | 'needs_clarification'
      features: Record<string, number | null>
      missing_fields: string[]
      conflicts: string[]
      notice: string
    }
  | { status: 'unavailable'; message: string }
