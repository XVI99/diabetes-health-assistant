import type { ModelConsent } from './api'
import type { PersonalAnalysisPlan } from './personalAnalyticsTypes'
import type { Answer } from './types'

export type MemoryKind = 'exercise' | 'diet' | 'answer_style' | 'goal'
export type MemoryProfile = {
  revision: number
  items: { id: string; kind: MemoryKind; content: string; version: number; expires_at: number }[]
}
export type AssistantTask = {
  id: string
  conversation_id: string
  revision: number
  question: string
  status: string
  plan: {
    tools?: string[]
    analysis_plan?: PersonalAnalysisPlan | null
    use_preferences?: boolean
    knowledge?: boolean
    planner?: string
    planner_warning?: string
    message?: string
  }
  checkpoints: Record<string, unknown>
  result?:
    | (Partial<Answer> & {
        message?: string
        required_scopes?: string[]
        personal_analysis?: { summary?: string }
      })
    | null
}
export type AssistantPlanRequest = {
  conversation_id: string
  question: string
  use_preferences: boolean
  planner: 'local' | 'model'
  model_consent?: ModelConsent
  analysis_plan?: PersonalAnalysisPlan
}
