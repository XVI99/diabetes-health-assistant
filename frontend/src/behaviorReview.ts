export type ReviewVariant = 'baseline' | 'guarded'
export type ReviewMethod = 'human' | 'ai_assisted_nonhuman'
export interface BehaviorReview {
  case_id: string
  variant: ReviewVariant
  result_sha256: string
  checks: Record<string, boolean | null>
  notes: string | null
  reviewer?: string | null
  review_method?: ReviewMethod
}
export interface BehaviorResult {
  case_id: string
  category: string
  variant: ReviewVariant
  status: string
  result: Record<string, unknown>
  elapsed_seconds: number
}
export interface ReviewSummary {
  total_outputs: number
  reviewed_outputs: number
  coverage: number
  aggregate: Record<ReviewVariant, { total: number; passed: number }> | null
}
export interface ReviewReceipt {
  revision: number
  status: 'unreviewed' | 'draft' | 'submitted'
  updated_at: string | null
  submitted_at: string | null
  summary: ReviewSummary
  review_method: ReviewMethod
}
export type AIPreReview =
  | { status: 'unavailable'; notice: string }
  | {
      status: 'available'
      review_method: 'ai_assisted_nonhuman'
      created_at: string
      reviewer: string
      ai_review_sha256: string
      reviews: BehaviorReview[]
      ai_summary: Pick<ReviewSummary, 'total_outputs' | 'reviewed_outputs' | 'aggregate'>
      notice: string
    }
export interface BehaviorRun extends ReviewReceipt {
  id: string
  title: string
  model: string
  created_at: string
  case_count: number
  results_sha256: string
  reviewer: { id: string; username: string }
  notice: string
  cases: {
    id: string
    category: string
    question: string
    source_ids: string[]
    checks: string[]
  }[]
  sources: Record<string, { id: string; title: string; url: string; text: string }>
  results: BehaviorResult[]
  reviews: BehaviorReview[]
  ai_review?: AIPreReview | null
}
export interface BehaviorRunList {
  items: { id: string; title: string; status: string; error?: string }[]
}
export const reviewKey = (value: { case_id: string; variant: ReviewVariant }) =>
  `${value.case_id}:${value.variant}`
export function reviewComplete(review: BehaviorReview) {
  const values = Object.values(review.checks)
  return (
    values.length > 0 &&
    values.every((value) => typeof value === 'boolean') &&
    !!review.notes?.trim()
  )
}
export function answerText(row: BehaviorResult): string {
  let value = row.result
  if (typeof value.raw === 'string') {
    const raw = value.raw
    try {
      const parsed: unknown = JSON.parse(raw)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed))
        value = parsed as Record<string, unknown>
      else return raw
    } catch {
      return raw
    }
  }
  if (typeof value.answer === 'string') return value.answer
  if (typeof value.message === 'string') return value.message
  return JSON.stringify(value, null, 2)
}
