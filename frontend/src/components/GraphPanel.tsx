import { useCallback, useEffect, useMemo, useState } from 'react'
import type * as echarts from 'echarts'
import { request } from '../api'
import Chart from './Chart'

interface Entity {
  name: string
  kind: string
}
interface Source {
  claim_id: string
  subject_id: string
  object_id: string
  subject: Entity
  object: Entity
  predicate: string
  quote: string
  url: string
  title: string
  version: string
  source_chunk: string
  page: number | null
}
interface Claim {
  id: string
  status: string
  version_id: string
  reviewer_id?: string
  payload: {
    subject: Entity
    object: Entity
    predicate: string
    quote: string
    chunk_id: string
  }
}
interface Version {
  id: string
  title: string
  status: string
}
interface Chunk {
  id: string
  text: string
  page: number | null
}
const kinds: Record<string, string> = {
  concept: '学习概念',
  disease: '疾病',
  symptom: '症状',
  risk_factor: '危险因素',
  test: '检查',
  complication: '并发症',
  medication: '药物知识',
}
const predicates: Record<string, string> = {
  related_information: '信息关联',
  associated_with: '相关（不表示因果）',
  has_symptom: '症状资料',
  assessed_by: '检查资料',
  complication_information: '并发症资料',
  medication_information: '用药知识（不生成处方）',
}

export default function GraphPanel({ canReview }: { canReview: boolean }) {
  const [enabled, setEnabled] = useState(false),
    [question, setQuestion] = useState('糖尿病相关知识')
  const [sources, setSources] = useState<Source[]>([]),
    [selectedId, setSelectedId] = useState('')
  const [versions, setVersions] = useState<Version[]>([]),
    [version, setVersion] = useState(''),
    [chunks, setChunks] = useState<Chunk[]>([]),
    [chunk, setChunk] = useState('')
  const [subject, setSubject] = useState(''),
    [object, setObject] = useState(''),
    [subjectKind, setSubjectKind] = useState('concept'),
    [objectKind, setObjectKind] = useState('concept'),
    [predicate, setPredicate] = useState('related_information'),
    [quote, setQuote] = useState('')
  const [claims, setClaims] = useState<Claim[]>([]),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [notice, setNotice] = useState('')
  async function run(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await action()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }
  async function refresh() {
    const [list, v] = await Promise.all([
      request<{ items: Claim[] }>('/api/graph/admin/candidates'),
      request<{ items: Version[] }>('/api/knowledge/admin/versions'),
    ])
    setClaims(list.items)
    setVersions(v.items)
  }
  useEffect(() => {
    void run(async () => {
      setEnabled(
        (await request<{ enabled_by_configuration: boolean }>('/api/graph/status'))
          .enabled_by_configuration,
      )
      if (canReview) await refresh()
    })
  }, [canReview])
  async function loadVersion(id: string) {
    setVersion(id)
    setChunks([])
    setChunk('')
    setQuote('')
    if (id) setChunks((await request<{ chunks: Chunk[] }>(`/api/knowledge/versions/${id}`)).chunks)
  }
  async function create() {
    await request('/api/graph/admin/candidates', {
      version_id: version,
      chunk_id: chunk,
      subject: { name: subject, kind: subjectKind },
      object: { name: object, kind: objectKind },
      predicate,
      quote,
    })
    await refresh()
    setNotice('已保存待审核候选，未自动发布。')
  }
  async function change(id: string, operation: 'publish' | 'retire') {
    if (
      !window.confirm(
        operation === 'publish'
          ? '已核对原文明示支持实体、关系方向与适用范围，并确认发布？'
          : '确认停用此关系？',
      )
    )
      return
    const result = await request<{ graph_sync?: string }>(
      `/api/graph/admin/candidates/${id}/${operation}`,
      {},
    )
    await refresh()
    setNotice(
      result.graph_sync === 'pending'
        ? '有效关系已停用，远端同步待运维核对。'
        : '操作完成，请重新查询公开结果。',
    )
  }
  const click = useCallback((event: unknown) => {
    if (event && typeof event === 'object' && 'data' in event) {
      const value = event.data
      if (
        value &&
        typeof value === 'object' &&
        'claim_id' in value &&
        typeof value.claim_id === 'string'
      )
        setSelectedId(value.claim_id)
    }
  }, [])
  const option = useMemo<echarts.EChartsOption>(() => {
    const nodes = new Map<string, { id: string; name: string; category: number }>()
    const categories = Object.entries(kinds).map(([name, label]) => ({
      name: label,
      key: name,
    }))
    for (const source of sources) {
      for (const [id, entity] of [
        [source.subject_id, source.subject],
        [source.object_id, source.object],
      ] as const)
        nodes.set(id, {
          id,
          name: entity.name,
          category: Math.max(
            0,
            categories.findIndex((item) => item.key === entity.kind),
          ),
        })
    }
    return {
      tooltip: { renderMode: 'richText' },
      legend: [{ data: categories.map((item) => item.name) }],
      series: [
        {
          type: 'graph',
          layout: 'force',
          roam: true,
          draggable: true,
          force: { repulsion: 230, edgeLength: 160 },
          symbolSize: 42,
          label: { show: true },
          edgeLabel: {
            show: true,
            formatter: (params) => {
              const data = params.data as { predicate?: string }
              return predicates[data.predicate ?? ''] ?? data.predicate ?? ''
            },
          },
          edgeSymbol: ['none', 'arrow'],
          categories: categories.map((item) => ({ name: item.name })),
          data: [...nodes.values()],
          links: sources.map((source) => ({
            source: source.subject_id,
            target: source.object_id,
            predicate: source.predicate,
            claim_id: source.claim_id,
            lineStyle: { width: 2 },
          })),
        },
      ],
    }
  }, [sources])
  const selected = sources.find((source) => source.claim_id === selectedId)
  return (
    <section>
      <h2>关系查询</h2>
      <p>只展示已审核关系；原文共现、统计贡献与模型猜测都不能自动成为医学关系。</p>
      {!enabled && <p>知识关系库尚未启用。审核员可先准备候选；启用后才能发布到图数据库并查询。</p>}
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void run(async () => {
            setSources([])
            setSelectedId('')
            setSources(
              (
                await request<{ items: Source[] }>('/api/graph/search', {
                  question,
                })
              ).items,
            )
          })
        }}
      >
        <label>
          主题
          <input
            required
            minLength={2}
            maxLength={200}
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
          />
        </label>
        <button disabled={busy || !enabled}>查询已审核关系</button>
      </form>
      {sources.length > 0 ? (
        <>
          <Chart option={option} label="有来源的实体关系图，点击边可查看证据" onClick={click} />
          <p>点击连线查看证据，也可从下表选择。</p>
          <table>
            <thead>
              <tr>
                <th>关系</th>
                <th>出处</th>
              </tr>
            </thead>
            <tbody>
              {sources.map((source) => (
                <tr key={source.claim_id}>
                  <td>
                    <button onClick={() => setSelectedId(source.claim_id)}>
                      {source.subject.name} — {predicates[source.predicate] ?? source.predicate} —{' '}
                      {source.object.name}
                    </button>
                  </td>
                  <td>
                    <a href={source.url} target="_blank" rel="noreferrer">
                      来源
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ) : (
        <p>当前没有可展示的关系，未补造内容。</p>
      )}
      {selected && (
        <article className="card">
          <h3>关系证据</h3>
          <blockquote>{selected.quote}</blockquote>
          <p>
            页码：{selected.page ?? '未知'}；来源版本：{selected.version}
            ；切片：{selected.source_chunk}
          </p>
          <a href={selected.url} target="_blank" rel="noreferrer">
            查看原始来源
          </a>
        </article>
      )}
      {canReview && (
        <details>
          <summary>候选管理与审核（最近50条）</summary>
          <button disabled={busy} onClick={() => void run(refresh)}>
            刷新候选与资料
          </button>
          <label>
            来源版本
            <select
              disabled={busy}
              value={version}
              onChange={(e) => void run(() => loadVersion(e.target.value))}
            >
              <option value="">请选择</option>
              {versions.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title} · {item.status}
                </option>
              ))}
            </select>
          </label>
          <label>
            来源切片
            <select
              disabled={busy}
              value={chunk}
              onChange={(e) => {
                setChunk(e.target.value)
                setQuote(
                  chunks.find((item) => item.id === e.target.value)?.text.slice(0, 500) ?? '',
                )
              }}
            >
              <option value="">请选择并核对原文</option>
              {chunks.map((item) => (
                <option key={item.id} value={item.id}>
                  页{item.page ?? '未知'} · {item.text.slice(0, 50)}
                </option>
              ))}
            </select>
          </label>
          <form
            onSubmit={(e) => {
              e.preventDefault()
              void run(create)
            }}
          >
            <label>
              主语实体
              <input
                required
                maxLength={80}
                value={subject}
                onChange={(e) => setSubject(e.target.value)}
              />
            </label>
            <label>
              主语类别
              <select value={subjectKind} onChange={(e) => setSubjectKind(e.target.value)}>
                {Object.entries(kinds).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              关系
              <select value={predicate} onChange={(e) => setPredicate(e.target.value)}>
                {Object.entries(predicates).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              宾语实体
              <input
                required
                maxLength={80}
                value={object}
                onChange={(e) => setObject(e.target.value)}
              />
            </label>
            <label>
              宾语类别
              <select value={objectKind} onChange={(e) => setObjectKind(e.target.value)}>
                {Object.entries(kinds).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              逐字证据（请缩小到真正支持该关系的句子）
              <textarea
                required
                minLength={8}
                maxLength={500}
                value={quote}
                onChange={(e) => setQuote(e.target.value)}
              />
            </label>
            <button disabled={busy || !version || !chunk}>保存待审核候选</button>
          </form>
          <button
            disabled={busy || !version}
            onClick={() =>
              void run(async () => {
                if (!window.confirm('确认有权把所选资料片段发送给已配置的模型，仅生成待审核候选？'))
                  return
                await request('/api/graph/admin/extract', {
                  version_id: version,
                  consent_to_send: true,
                })
                await refresh()
                setNotice('模型候选已返回待审核列表，不会自动发布。')
              })
            }
          >
            模型辅助抽取候选（live）
          </button>
          {claims.map((item) => (
            <article className="card" key={item.id}>
              <p>
                {item.payload.subject.name} —{' '}
                {predicates[item.payload.predicate] ?? item.payload.predicate} —{' '}
                {item.payload.object.name}；状态：{item.status}
              </p>
              <blockquote>{item.payload.quote}</blockquote>
              <p>
                来源版本：{item.version_id}；审核记录：
                {item.reviewer_id ?? '未审核'}
              </p>
              {item.status === 'draft' && (
                <button
                  disabled={busy || !enabled}
                  onClick={() => void run(() => change(item.id, 'publish'))}
                >
                  审核并发布关系
                </button>
              )}
              {item.status !== 'retired' && (
                <button disabled={busy} onClick={() => void run(() => change(item.id, 'retire'))}>
                  停用关系
                </button>
              )}
            </article>
          ))}
        </details>
      )}
      {notice && <p role="status">{notice}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  )
}
