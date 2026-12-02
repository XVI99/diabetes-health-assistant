export interface PersonalAnalysisPlan {
  action: 'records' | 'trend' | 'summary' | 'compare'
  metric: string
  start: string
  end: string
  group_by: 'day' | 'week' | 'month'
  baseline_start?: string | null
  baseline_end?: string | null
  record_ids?: string[]
  explain?: boolean
  limit?: number
  offset?: number
}
export interface PersonalAnalysisRecord {
  id: string
  created_at: string
  day: string
  score: number
  features: Record<string, number>
  model_version: string
  schema_version: string
}
export interface CategoryStatistic {
  value: number
  label: string
  count: number
  ratio: number
}
export interface PersonalStatistic {
  version: string
  period?: string
  count: number
  value?: number
  mean?: number
  min?: number
  max?: number
  first?: number
  last?: number
  change?: number
  distribution?: CategoryStatistic[]
}
export interface PersonalAnalyticsCatalog {
  metrics: { name: string; label: string; kind: 'numeric' | 'count' | 'category' }[]
  max_days: number
  max_records: number
  notice: string
}
export interface PersonalClarification {
  status: 'needs_clarification'
  message: string
  examples: string[]
}
export interface PersonalPlanned {
  status: 'planned'
  plan: PersonalAnalysisPlan
  message?: string
}
export interface PersonalAnalysisResult {
  status: 'completed' | 'empty'
  plan: PersonalAnalysisPlan
  metric: string
  label: string
  record_count: number
  scanned_count: number
  excluded_count: number
  baseline_excluded_count: number
  groups: PersonalStatistic[]
  trend: PersonalStatistic[]
  records: PersonalAnalysisRecord[]
  pagination: { limit: number; offset: number; total: number }
  warnings: string[]
  summary: string
  nodes: string[]
  comparison: {
    status: string
    kind?: 'records' | 'periods'
    message?: string
    notice?: string
    comparable?: boolean
    score_delta?: number | null
    before?: PersonalAnalysisRecord
    after?: PersonalAnalysisRecord
    changes?: { field: string; label: string; before_label: string; after_label: string }[]
    items?: {
      version: string
      baseline?: number
      report?: number
      delta?: number
      distribution?: {
        label: string
        baseline_ratio: number
        report_ratio: number
        delta: number
      }[]
    }[]
    unmatched_versions?: string[]
  } | null
  explanation: {
    status: 'available' | 'unavailable'
    message?: string
    notice?: string
    method?: string
    permutations?: number
    evaluated_samples?: number
    score_delta?: number
    contribution_sum?: number
    residual?: number
    items?: { field: string; label: string; before: number; after: number; contribution: number }[]
  } | null
  processing: { mode: 'local'; external_calls: false; timezone: string; aggregation_unit: string }
}
