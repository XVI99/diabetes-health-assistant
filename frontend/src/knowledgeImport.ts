// 导入页和测试共同使用审核规则，避免页面把“已导入”当成“已审核”。
export const reviewLabels = {
  source_checked: '已核对资料原始来源、机构、日期与适用范围',
  content_checked: '已核对正文、标题层级、表格及关键术语',
  assets_checked: '已逐项核对图片原文、图像描述与所属切片',
  retrieval_checked: '已用样例问题核对检索片段与来源',
  warnings_acknowledged: '已阅读全部质量警告，并在审核说明中记录处理结论',
} as const

export type ReviewChecks = Record<keyof typeof reviewLabels, boolean>

export function emptyReview(): ReviewChecks {
  return {
    source_checked: false,
    content_checked: false,
    assets_checked: false,
    retrieval_checked: false,
    warnings_acknowledged: false,
  }
}

export function canPublish(status: string, blockers: string[], checks: ReviewChecks, note: string) {
  return (
    status === 'draft' &&
    blockers.length === 0 &&
    (Object.keys(reviewLabels) as (keyof ReviewChecks)[]).every((key) => checks[key] === true) &&
    note.trim().length > 0
  )
}

export function reviewPayload(
  status: string,
  blockers: string[],
  checks: ReviewChecks,
  note: string,
) {
  if (!canPublish(status, blockers, checks, note)) {
    throw new Error('请先处理发布阻断项，完成全部人工核对并填写审核说明')
  }
  return { ...checks, note: note.trim() }
}

export function taskNeedsPolling(status: string) {
  return ['queued', 'running'].includes(status)
}

export function indexModeLabel(mode?: string) {
  if (mode === 'lexical') return '词法检索模式（未生成语义向量）'
  if (mode === 'dense') return '稠密向量与词法检索'
  if (mode === 'bge_m3_hybrid') return 'BGE-M3 稠密、稀疏双向量'
  return '当前版本未记录索引模式'
}
