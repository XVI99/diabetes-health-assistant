import type { Answer } from '../types'
import { Sources } from './shared'
import FeedbackBox from './FeedbackBox'

const labels: Record<string, string> = {
  understand_question: '理解健康问题',
  query_enhancement: '准备检索',
  bm25: '关键词检索',
  vector: '语义检索',
  hyde: '假设文档检索',
  mcp_web_search: '联网补充检索',
  rrf_fusion: '融合候选资料',
  rerank: '资料相关性重排',
  select_evidence: '筛选参考资料',
  prepare_context: '整理本轮信息',
  context_budget: '检查输入长度',
  generate_answer: '生成引用式回答',
}
export function progressLabel(node: string, status: string) {
  return `${labels[node] ?? node} · ${status === 'running' ? '处理中' : status === 'failed' ? '不可用，已降级' : status === 'disabled' ? '未启用' : '完成'}`
}

export default function QAStreamView({
  answer,
  draft,
  progress,
  busy,
  onChoose,
}: {
  answer: Answer | null
  draft: string
  progress: string[]
  busy: boolean
  onChoose?: (id: string) => void
}) {
  return (
    <>
      {progress.length > 0 && (
        <details className="qa-progress" open={busy}>
          <summary>本轮处理过程</summary>
          <ol>
            {progress.map((text, index) => (
              <li key={`${index}-${text}`}>{text}</li>
            ))}
          </ol>
        </details>
      )}
      {busy && draft && (
        <article className="answer" aria-live="polite">
          <span className="badge">正在生成 · 引用尚未完成校验</span>
          <p className="answer-text">{draft}</p>
        </article>
      )}
      {answer && (
        <article className="answer" aria-live="polite">
          <span className="badge">
            {answer.status === 'needs_clarification'
              ? '请确认问题对象'
              : answer.status === 'available'
                ? '基于资料生成'
                : answer.status === 'demo_excerpt'
                  ? '离线资料摘录'
                  : answer.status === 'insufficient_evidence'
                    ? '资料依据不足'
                    : '当前服务不可用'}
          </span>
          <p className="answer-text">{answer.answer}</p>
          {answer.clarification_options && onChoose && (
            <div className="examples">
              {answer.clarification_options.map((item) => (
                <button
                  type="button"
                  className="chip"
                  key={item.id}
                  disabled={busy}
                  onClick={() => onChoose(item.id)}
                >
                  {item.label}
                </button>
              ))}
            </div>
          )}
          {answer.query && (
            <details>
              <summary>检索详情</summary>
              <p>{answer.query.rewritten_question}</p>
            </details>
          )}
          {answer.retrieval?.warnings.map((warning, index) => (
            <p className="notice amber" key={index}>
              {warning}
            </p>
          ))}
          <Sources sources={answer.evidence} />
          {answer.context_budget && answer.context_budget.trimmed && (
            <p className="muted">部分上下文已省略，复杂问题可分次提问。</p>
          )}
          {answer.trace_id && <FeedbackBox traceId={answer.trace_id} />}
        </article>
      )}
    </>
  )
}
