export interface Field {
  name: string
  label: string
  low: number
  high: number
  integer: boolean
  options: { value: number; label: string }[]
}
export interface Source {
  id: string
  title: string
  url: string
  text?: string
  source_type?: 'web'
  review_status?: string
  retrieved_at?: string
}
export interface Assessment {
  record_id?: string
  created_at?: string
  prediction: {
    score: number
    features: Record<string, number>
    model_version: string
    schema_version: string
    notice: string
  }
  questionnaire: { name: string; label: string; value: number; meaning: string }[]
  advice: {
    status: 'available' | 'unavailable'
    content: {
      summary: string
      recommendations: string[]
      follow_up: string[]
      citations: string[]
    } | null
    evidence: Source[]
    message: string
  }
  llm_mode: 'demo' | 'live'
}
export interface Answer {
  trace_id?: string
  status: string
  answer: string
  evidence: Source[]
  clarification_options?: { id: string; label: string }[]
  query?: { rewritten_question: string; concepts: string[] }
  retrieval?: {
    rerank?: string
    routes: { name: string; status: string; count: number; message?: string }[]
    warnings: string[]
  }
  context_budget?: { unit: string; limit: number; used: number; trimmed: boolean } | null
}
export interface Status {
  llm_mode: 'demo' | 'live'
  predictor_ready: boolean
}
export interface Counts {
  screenings: number
  marked: number
  followups: number
}
export interface Group extends Counts {
  label: string
}
export interface Dashboard {
  source: string
  period: { start: string | null; end: string | null }
  available_period: { start: string | null; end: string | null }
  totals: Counts & { followup_rate: number | null }
  daily: Group[]
  channels: Group[]
  ages: Group[]
  note: string
}
