import Icon from './Icon'
import type { Field, Source } from '../types'
export const errorText = (cause: unknown) =>
  cause instanceof Error ? cause.message : '请求失败，请稍后再试。'
export const timeText = (text: string) => new Date(text).toLocaleString('zh-CN', { hour12: false })
export const fieldMeaning = (field: Field | undefined, value: number) =>
  field?.options.find((option) => option.value === value)?.label ?? String(value)
export function Sources({ sources }: { sources: Source[] }) {
  if (!sources.length) return null
  return (
    <div className="sources">
      <h3>参考资料</h3>
      {sources.map((source, index) => (
        <article key={source.id}>
          <span className="source-number">{index + 1}</span>
          <div>
            {/^https?:\/\//i.test(source.url) ? (
              <a href={source.url} target="_blank" rel="noreferrer">
                {source.title} ↗
              </a>
            ) : (
              <strong>{source.title}</strong>
            )}
            {source.text && (
              <details className="source-excerpt">
                <summary>查看引用片段</summary>
                <p>{source.text}</p>
              </details>
            )}
            {source.source_type === 'web' && (
              <p className="muted">
                联网补充摘要 · 未经本系统资料审核
                {source.retrieved_at ? ` · 检索于 ${timeText(source.retrieved_at)}` : ''}
              </p>
            )}
          </div>
        </article>
      ))}
    </div>
  )
}

export function EmptyState({
  title,
  description,
  icon = 'records',
}: {
  title: string
  description?: string
  icon?: string
}) {
  return (
    <div className="empty empty-state">
      <Icon name={icon} size={32} />
      <h3>{title}</h3>
      {description && <p>{description}</p>}
    </div>
  )
}
