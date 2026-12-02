export interface Scope {
  start: string
  end: string
  channel: string | null
  age_band: string | null
}
export interface Source {
  source: 'synthetic_demo' | 'reviewed_aggregate_import'
  data_as_of: string
  sha256: string
  provenance: string
  rows: number
}
export interface CountRow {
  label: string
  screenings: number
  marked: number
  followups: number
}
export interface Overview {
  status: 'completed' | 'no_data'
  source: Source['source']
  source_details: Source
  generated_at: string
  period: { start: string; end: string }
  filters: { channel: string | null; age_band: string | null }
  available_period: { start: string | null; end: string | null }
  totals: {
    screenings: number | null
    marked: number | null
    followups: number | null
    followup_rate: number | null
  }
  daily: CountRow[]
  channels: CountRow[]
  ages: CountRow[]
  note: string
}
interface AttributionCommon {
  scope: {
    baseline: { metric: string; start: string; end: string }
    report: { start: string; end: string }
  }
  method: string
  source: Source
  notice: string
  trace: unknown
}
export type Attribution = AttributionCommon &
  (
    | { status: 'not_applicable'; reason: string }
    | {
        status: 'completed'
        baseline: number
        report: number
        delta: number
        contributions: { label: string; value: number }[]
        all_contributions: { label: string; value: number }[]
        reconciliation: {
          exact_rational: boolean
          total_contribution: number
          display_residual: number
        }
        pruning: { top_k: number; combined_items: number; zero_items: number }
        pruned_factors: string[]
        factors?: { label: string; baseline: number; report: number }[]
      }
  )
