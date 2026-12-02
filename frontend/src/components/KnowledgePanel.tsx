import { useEffect, useState } from 'react'
import { request } from '../api'
import PDFReview from './PDFReview'
import type { PDFBlock, PDFReport } from './PDFReview'
import {
  canPublish,
  emptyReview,
  indexModeLabel,
  reviewLabels,
  reviewPayload,
  taskNeedsPolling,
} from '../knowledgeImport'

interface Artifact {
  name: string
  key: string
  media_type: string
  sha256: string
  size: number
  url: string
}
interface Version {
  id: string
  title: string
  status: string
  category: string
}
interface Term {
  name: string
  canonical: string
  kind: string
  evidence: string
}
interface ImportReport {
  pdf?: PDFReport
  schema_version: number
  legacy?: boolean
  metadata: { source_org: string; issued_at: string; audience: string; parser_mode: string }
  topics: { method: string; topics: string[]; terms: Term[] }
  index: {
    mode: string
    expected: number
    indexed: number
    lexical_chunks?: number
    model?: string
  }
  quality: { blockers: string[]; warnings: string[]; chunk_count: number; image_count: number }
  artifacts?: Artifact[]
  review?: { reviewer_id: string; note: string; checks?: Record<string, boolean> }
}
interface Details extends Version {
  source_url: string
  source_kind: string
  reviewed_by: string | null
  import_report?: ImportReport | null
  pages: { page: number | null; text: string; notice?: string; blocks?: PDFBlock[] }[]
  assets: {
    key: string
    name: string
    kind: string
    url?: string
    caption?: string
    caption_status?: string
    context?: string
    referenced?: boolean
    media_type?: string
  }[]
  chunks: {
    id: string
    page: number | null
    text: string
    parent_text: string
    section_path?: string[]
    section_title?: string
    topics?: string[]
    terms?: Term[]
    asset_ids?: string[]
  }[]
}
interface TaskNode {
  node: string
  label: string
  status: string
  attempt: number
  started_at: string | null
  finished_at: string | null
  error: string | null
  summary: Record<string, unknown>
  warnings: string[]
  artifacts: Artifact[]
}
interface Task {
  id: string
  status: string
  error: string | null
  version_id: string | null
  nodes?: TaskNode[]
}
interface Preview {
  mode: string
  items: Details['chunks']
  notice: string
}

const categoryLabels: Record<string, string> = {
  health_education: '健康教育',
  questionnaire: '问卷说明',
  screening: '筛查资料',
  followup: '随访资料',
}
const statusLabels: Record<string, string> = {
  queued: '排队中',
  pending: '尚未执行',
  running: '处理中',
  completed: '已完成',
  failed: '失败',
  waiting: '等待远端服务',
  waiting_remote: '等待远端服务',
  interrupted: '已中断，可继续',
  draft: '草稿，待审核',
  published: '已发布',
  retired: '已停用',
  waiting_password: '等待PDF打开密码',
  canceled: '已取消',
}

function Artifacts({ items }: { items: Artifact[] }) {
  if (!items.length) return null
  return (
    <ul className="import-artifacts">
      {items.map((item) => (
        <li key={item.key}>
          <a href={item.url} download>
            下载 {item.name}
          </a>
          <small>
            {' '}
            · {item.media_type} · {item.size} 字节 · SHA-256：{item.sha256}
          </small>
        </li>
      ))}
    </ul>
  )
}

export default function KnowledgePanel() {
  const [versions, setVersions] = useState<Version[]>([])
  const [detail, setDetail] = useState<Details | null>(null)
  const [title, setTitle] = useState('')
  const [source, setSource] = useState('')
  const [sourceOrg, setSourceOrg] = useState('')
  const [issuedAt, setIssuedAt] = useState('')
  const [audience, setAudience] = useState('')
  const [category, setCategory] = useState('health_education')
  const [parserMode, setParserMode] = useState('structured')
  const [strategy, setStrategy] = useState('structured')
  const [file, setFile] = useState<File | null>(null)
  const [task, setTask] = useState<Task | null>(null)
  const [taskId, setTaskId] = useState('')
  const [checks, setChecks] = useState(emptyReview)
  const [reviewNote, setReviewNote] = useState('')
  const [previewQuestion, setPreviewQuestion] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [pdfPassword, setPDFPassword] = useState('')
  const [ocrMode, setOCRMode] = useState('auto')
  const [ocrPages, setOCRPages] = useState('')
  const [blockId, setBlockId] = useState('')
  const [correction, setCorrection] = useState('')
  const [reprocessNote, setReprocessNote] = useState('')
  const [cancellation, setCancellation] = useState<{ id: string; result: unknown } | null>(null)
  async function run(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (cause) {
      if (!(cause instanceof DOMException && cause.name === 'AbortError')) {
        setError(cause instanceof Error ? cause.message : '操作失败')
      }
    } finally {
      setBusy(false)
    }
  }
  async function refresh() {
    setVersions((await request<{ items: Version[] }>('/api/knowledge/admin/versions')).items)
  }
  useEffect(() => {
    const controller = new AbortController()
    void request<{ items: Version[] }>(
      '/api/knowledge/admin/versions',
      undefined,
      controller.signal,
    )
      .then((value) => setVersions(value.items))
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          setError(cause instanceof Error ? cause.message : '读取版本失败')
      })
    return () => controller.abort()
  }, [])
  const pollingId = task && taskNeedsPolling(task.status) ? task.id : null
  useEffect(() => {
    if (!pollingId) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    async function poll() {
      try {
        const value = await request<Task>(
          `/api/knowledge/admin/tasks/${encodeURIComponent(pollingId!)}`,
          undefined,
          controller.signal,
        )
        if (controller.signal.aborted) return
        setTask(value)
        if (taskNeedsPolling(value.status)) timer = setTimeout(() => void poll(), 2000)
        else {
          const next = await request<{ items: Version[] }>(
            '/api/knowledge/admin/versions',
            undefined,
            controller.signal,
          )
          if (!controller.signal.aborted) setVersions(next.items)
        }
      } catch (cause) {
        if (!controller.signal.aborted)
          setError(cause instanceof Error ? cause.message : '任务轮询失败，请手动刷新')
      }
    }
    timer = setTimeout(() => void poll(), 2000)
    return () => {
      controller.abort()
      if (timer) clearTimeout(timer)
    }
  }, [pollingId])
  async function loadTask(id = taskId) {
    const value = await request<Task>(`/api/knowledge/admin/tasks/${encodeURIComponent(id)}`)
    setTask(value)
    setTaskId(id)
    await refresh()
  }
  async function upload() {
    if (!file) throw new Error('请选择文件')
    const form = new FormData()
    for (const [key, value] of Object.entries({
      title,
      source_url: source,
      source_org: sourceOrg,
      issued_at: issuedAt,
      audience,
      category,
      parser_mode: parserMode,
      strategy,
    }))
      form.append(key, value)
    form.append('file', file)
    if (pdfPassword) form.append('pdf_password', pdfPassword)
    form.append('parse_options', JSON.stringify({ ocr_mode: ocrMode }))
    let value: Task
    try {
      value = await request<Task>('/api/knowledge/admin/import', form)
    } finally {
      setPDFPassword('')
    }
    setTask(value)
    setTaskId(value.id)
  }
  async function inspect(id: string) {
    setDetail(await request<Details>(`/api/knowledge/versions/${encodeURIComponent(id)}`))
    setChecks(emptyReview())
    setReviewNote('')
    setPreviewQuestion('')
    setPreview(null)
  }
  async function change(id: string, operation: 'publish' | 'retire') {
    const body =
      operation === 'publish'
        ? reviewPayload(
            detail?.status ?? '',
            detail?.import_report?.quality.blockers ?? [],
            checks,
            reviewNote,
          )
        : {}
    if (
      !window.confirm(
        operation === 'publish' ? '确认提交上述人工审核记录并发布此版本？' : '确认停用此版本？',
      )
    )
      return
    await request(`/api/knowledge/admin/versions/${encodeURIComponent(id)}/${operation}`, body)
    await refresh()
    await inspect(id)
  }
  // 旧草稿可以补记人工审核；它没有现行九节点的完整产物，不能按新报告渲染。
  const report = detail?.import_report?.legacy ? null : detail?.import_report
  const blockers = report?.quality.blockers ?? []
  return (
    <section className="knowledge-import">
      <h2>导入资料</h2>
      <p className="muted">导入后生成草稿，审核通过后发布。内置学习摘要未经临床专家审核。</p>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void run(upload)
        }}
      >
        <label>
          资料标题
          <input
            required
            maxLength={200}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <label>
          来源链接
          <input type="url" value={source} onChange={(e) => setSource(e.target.value)} />
        </label>
        <label>
          发布机构
          <input value={sourceOrg} maxLength={200} onChange={(e) => setSourceOrg(e.target.value)} />
        </label>
        <label>
          发布日期
          <input type="date" value={issuedAt} onChange={(e) => setIssuedAt(e.target.value)} />
        </label>
        <label>
          适用人群
          <input value={audience} maxLength={500} onChange={(e) => setAudience(e.target.value)} />
        </label>
        <label>
          分类
          <select value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="health_education">健康教育</option>
            <option value="questionnaire">问卷说明</option>
            <option value="screening">筛查资料</option>
            <option value="followup">随访资料</option>
          </select>
        </label>
        <details className="import-settings">
          <summary>解析与切片设置</summary>
          <div className="field-grid">
            {' '}
            <label>
              PDF解析方式
              <select value={parserMode} onChange={(e) => setParserMode(e.target.value)}>
                <option value="structured">结构解析</option>
                <option value="auto">快速抽取（可能丢失表格结构）</option>
              </select>
            </label>
            <label>
              PDF 密码（如有）
              <input
                type="password"
                autoComplete="off"
                value={pdfPassword}
                onChange={(e) => setPDFPassword(e.target.value)}
              />
            </label>
            <label>
              文字识别策略
              <select value={ocrMode} onChange={(e) => setOCRMode(e.target.value)}>
                <option value="auto">自动判断</option>
                <option value="txt">优先原生文字</option>
                <option value="ocr">强制OCR</option>
              </select>
            </label>
            <label>
              切片方式
              <select value={strategy} onChange={(e) => setStrategy(e.target.value)}>
                <option value="structured">按章节切分</option>
                <option value="small_to_big">小切片 + 上下文扩展</option>
                <option value="sliding">滑动窗口</option>
                <option value="semantic">语义切分</option>
              </select>
            </label>
          </div>
        </details>
        <label className="file-field">
          选择文件（最大 8 MB）
          <input
            required
            type="file"
            accept=".txt,.md,.pdf,.png,.jpg,.jpeg,.zip"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
          <small>Markdown 带图片时，请将正文和图片打包为 ZIP。</small>
        </label>
        <button disabled={busy}>提交导入</button>
      </form>
      <details className="task-lookup">
        <summary>查询已有导入任务</summary>{' '}
        <div className="filter-bar">
          <label>
            任务编号
            <input value={taskId} onChange={(e) => setTaskId(e.target.value)} />
          </label>
          <button disabled={busy || !taskId} onClick={() => void run(() => loadTask())}>
            刷新任务
          </button>
        </div>
      </details>
      {task && (
        <article className="card" aria-label="导入任务进度">
          <h3>导入任务：{statusLabels[task.status] ?? task.status}</h3>
          <p className="muted">任务编号：{task.id}</p>
          {pollingId && <p role="status">每2秒自动刷新，导入完成后仍须审核发布。</p>}
          {task.error && <p className="error">{task.error}</p>}
          {!['completed', 'failed', 'canceled'].includes(task.status) && (
            <button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  const result = await request(
                    `/api/knowledge/admin/tasks/${encodeURIComponent(task.id)}/cancel`,
                    {},
                    'POST',
                  )
                  setCancellation({ id: task.id, result })
                  await loadTask(task.id)
                })
              }
            >
              取消任务
            </button>
          )}
          {cancellation?.id === task.id && (
            <details>
              <summary>本地与远端取消确认</summary>
              <pre>{JSON.stringify(cancellation.result, null, 2)}</pre>
            </details>
          )}
          {task.status === 'waiting_password' && (
            <div>
              <label>
                提供PDF打开密码
                <input
                  type="password"
                  autoComplete="off"
                  value={pdfPassword}
                  onChange={(e) => setPDFPassword(e.target.value)}
                />
              </label>
              <button
                disabled={busy || !pdfPassword}
                onClick={() =>
                  void run(async () => {
                    try {
                      await request(
                        `/api/knowledge/admin/tasks/${encodeURIComponent(task.id)}/resume`,
                        { pdf_password: pdfPassword },
                      )
                    } finally {
                      setPDFPassword('')
                    }
                    await loadTask(task.id)
                  })
                }
              >
                解锁并继续
              </button>
            </div>
          )}
          {!task.nodes?.length && <p>此任务未记录逐节点产物，完成后请检查版本详情。</p>}
          <ol className="import-nodes">
            {(task.nodes ?? []).map((node) => (
              <li key={node.node} data-node={node.node}>
                <details
                  open={['running', 'failed', 'waiting', 'interrupted'].includes(node.status)}
                >
                  <summary>
                    {node.label} · {statusLabels[node.status] ?? node.status} · 第{node.attempt}次
                  </summary>
                  <p className="muted">
                    开始：{node.started_at ?? '—'}；完成：{node.finished_at ?? '—'}
                  </p>
                  {node.error && <p className="error">{node.error}</p>}
                  {node.warnings.map((warning, i) => (
                    <p className="notice amber" key={i}>
                      {warning}
                    </p>
                  ))}
                  <pre>{JSON.stringify(node.summary, null, 2)}</pre>
                  <Artifacts items={node.artifacts} />
                </details>
              </li>
            ))}
          </ol>
          {task.version_id && (
            <button onClick={() => void run(() => inspect(task.version_id!))}>检查解析结果</button>
          )}
          {['completed', 'failed', 'canceled'].includes(task.status) && (
            <details>
              <summary>重新识别或人工修正（创建新草稿）</summary>
              <p>
                OCR页码使用原PDF物理页码，例如
                2,5。人工修正与指定页OCR分两次提交。修正表格时填写完整HTML表格。
              </p>
              <label>
                指定OCR页码
                <input
                  value={ocrPages}
                  onChange={(e) => setOCRPages(e.target.value)}
                  placeholder="2,5"
                />
              </label>
              <label>
                修正的内容块ID
                <input
                  value={blockId}
                  onChange={(e) => setBlockId(e.target.value)}
                  placeholder="p1-b2"
                />
              </label>
              <label>
                修正后的文本
                <textarea value={correction} onChange={(e) => setCorrection(e.target.value)} />
              </label>
              <label>
                重新处理说明
                <textarea
                  value={reprocessNote}
                  onChange={(e) => setReprocessNote(e.target.value)}
                />
              </label>
              <button
                disabled={busy || !reprocessNote.trim()}
                onClick={() =>
                  void run(async () => {
                    const selected = ocrPages.trim() ? ocrPages.split(/[,，\s]+/).map(Number) : []
                    if (selected.some((n) => !Number.isInteger(n) || n < 1))
                      throw new Error('页码须为正整数')
                    if (selected.length && blockId.trim())
                      throw new Error('OCR与人工修正请分两次提交')
                    const value = await request<Task>(
                      `/api/knowledge/admin/tasks/${encodeURIComponent(task.id)}/reprocess`,
                      {
                        note: reprocessNote.trim(),
                        ocr_mode: ocrMode,
                        ocr_pages: selected,
                        corrections: blockId.trim()
                          ? [{ block_id: blockId.trim(), text: correction }]
                          : [],
                      },
                    )
                    setTask(value)
                    setTaskId(value.id)
                    setDetail(null)
                  })
                }
              >
                生成新解析版本
              </button>
            </details>
          )}
          {['waiting_remote', 'interrupted'].includes(task.status) && (
            <>
              <p>远端解析尚未完成或服务曾中断。继续操作沿用已有句柄，不重复上传文件。</p>
              <button
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await request(
                      `/api/knowledge/admin/tasks/${encodeURIComponent(task.id)}/resume`,
                      undefined,
                      'POST',
                    )
                    await loadTask(task.id)
                  })
                }
              >
                按已有句柄继续（不重复上传）
              </button>
            </>
          )}
        </article>
      )}
      <div className="section-heading">
        <h3>资料版本</h3>
        <button disabled={busy} onClick={() => void run(refresh)}>
          刷新版本
        </button>
      </div>
      <table>
        <thead>
          <tr>
            <th>标题</th>
            <th>分类</th>
            <th>状态</th>
            <th>查看</th>
          </tr>
        </thead>
        <tbody>
          {versions.map((item) => (
            <tr key={item.id}>
              <td>{item.title}</td>
              <td>{categoryLabels[item.category] ?? item.category}</td>
              <td>{statusLabels[item.status] ?? item.status}</td>
              <td>
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() => void run(() => inspect(item.id))}
                >
                  检查版本
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {detail && (
        <article className="card" aria-label="资料版本核对">
          <h3>{detail.title}</h3>
          <p>
            版本：{detail.id}；状态：{statusLabels[detail.status] ?? detail.status}
          </p>
          <p>
            来源类别：{detail.source_kind}；审核记录：{detail.reviewed_by ?? '尚未审核'}
          </p>
          {detail.source_url ? (
            <a href={detail.source_url} target="_blank" rel="noreferrer">
              原始来源
            </a>
          ) : (
            <p>未填写原始资料地址，请在发布前核对来源。</p>
          )}
          {report ? (
            <>
              <h4>导入报告</h4>
              <div className="review-grid">
                <div>
                  <span>来源机构</span>
                  <strong>{report.metadata.source_org || '未填写'}</strong>
                </div>
                <div>
                  <span>资料日期</span>
                  <strong>{report.metadata.issued_at || '未填写'}</strong>
                </div>
                <div>
                  <span>适用人群</span>
                  <strong>{report.metadata.audience || '未填写'}</strong>
                </div>
                <div>
                  <span>解析方式</span>
                  <strong>
                    {report.metadata.parser_mode === 'auto' ? '快速文字抽取' : '结构解析'}
                  </strong>
                </div>
                <div>
                  <span>切片与图片</span>
                  <strong>
                    {report.quality.chunk_count}块 / {report.quality.image_count}张
                  </strong>
                </div>
                <div>
                  <span>{report.index.mode === 'lexical' ? '词法片段' : '向量入库确认'}</span>
                  <strong>
                    {report.index.mode === 'lexical'
                      ? (report.index.lexical_chunks ?? report.quality.chunk_count)
                      : report.index.indexed}{' '}
                    / {report.index.expected}
                  </strong>
                </div>
              </div>
              <p>
                {indexModeLabel(report.index.mode)}；模型：{report.index.model || '未配置'}
              </p>
              <p>
                领域主题：{report.topics.topics.join('、') || '未识别'}；识别方法：
                {report.topics.method}（不构成诊断或医学关系推断）
              </p>
              {blockers.length > 0 && (
                <div className="error">
                  <strong>以下问题阻止发布：</strong>
                  <ul>
                    {blockers.map((value, i) => (
                      <li key={i}>{value}</li>
                    ))}
                  </ul>
                </div>
              )}
              {report.quality.warnings.length > 0 && (
                <div className="notice amber">
                  <strong>需要人工核对的警告</strong>
                  <ul>
                    {report.quality.warnings.map((value, i) => (
                      <li key={i}>{value}</li>
                    ))}
                  </ul>
                </div>
              )}
              {report.topics.terms.length > 0 && (
                <details>
                  <summary>领域术语及原文证据（{report.topics.terms.length}）</summary>
                  <pre>{JSON.stringify(report.topics.terms, null, 2)}</pre>
                </details>
              )}
              <Artifacts items={report.artifacts ?? []} />
              {report.review && <p>审核说明：{report.review.note}</p>}
            </>
          ) : (
            <>
              <p className="notice amber">
                旧流程产物，需要按现有资料人工复核。当前页面不补造导入或医学审核记录。
              </p>
              {detail.import_report?.review && <p>审核说明：{detail.import_report.review.note}</p>}
            </>
          )}
          <h4>正文与切片核对</h4>
          <PDFReview key={detail.id} versionId={detail.id} pdf={report?.pdf} pages={detail.pages} />
          {detail.pages.map((page, i) => (
            <details key={i}>
              <summary>解析正文：页码{page.page ?? '未知'}</summary>
              <p>{page.notice}</p>
              <pre>{page.text}</pre>
            </details>
          ))}
          {detail.chunks.map((chunk) => (
            <details key={chunk.id}>
              <summary>
                切片：{chunk.id.slice(0, 8)} · {chunk.section_title || '未记录章节'} · 页码
                {chunk.page ?? '未知'}
              </summary>
              <p>
                章节路径：{chunk.section_path?.join(' → ') || '未记录'}；主题：
                {chunk.topics?.join('、') || '未识别'}
              </p>
              <p>关联图片：{chunk.asset_ids?.join('、') || '无'}</p>
              <pre>{chunk.text}</pre>
              {chunk.parent_text && (
                <details>
                  <summary>父章节原文</summary>
                  <pre>{chunk.parent_text}</pre>
                </details>
              )}
              {Boolean(chunk.terms?.length) && (
                <details>
                  <summary>此切片的术语及证据</summary>
                  <pre>{JSON.stringify(chunk.terms, null, 2)}</pre>
                </details>
              )}
            </details>
          ))}
          <h4>图片与附件核对</h4>
          {!detail.assets.length && <p>此版本没有图片附件。</p>}
          {detail.assets.map((asset) => (
            <details key={asset.key}>
              <summary>
                {asset.kind === 'image' ? '文档图片' : '原始文件'}：{asset.name}
                {asset.kind === 'image' && (
                  <> · 描述状态：{asset.caption_status ?? '旧产物未记录'}</>
                )}
              </summary>
              <a
                href={
                  asset.url ??
                  `/api/knowledge/versions/${encodeURIComponent(detail.id)}/assets/${encodeURIComponent(asset.key)}`
                }
                target="_blank"
                rel="noreferrer"
              >
                查看原始附件
              </a>
              {asset.kind === 'image' && (
                <>
                  <p>正文引用：{asset.referenced ? '已关联' : '未关联或旧产物未记录'}</p>
                  <p>
                    图像描述：
                    {asset.caption || '未生成图像描述；请直接核对原图，不能视为图像理解成功。'}
                  </p>
                </>
              )}
              {asset.context && <pre>附近上下文：{asset.context}</pre>}
            </details>
          ))}
          {detail.status === 'draft' && (
            <section aria-label="发布审核清单">
              <h4>草稿试检索</h4>
              <p>
                使用样例问题检查此草稿的召回片段。试检索只返回原文，不向公众发布，也不生成医学答案。
              </p>
              <label>
                样例问题
                <input
                  maxLength={1000}
                  value={previewQuestion}
                  onChange={(e) => {
                    setPreviewQuestion(e.target.value)
                    setPreview(null)
                  }}
                />
              </label>
              <button
                disabled={busy || !previewQuestion.trim()}
                onClick={() =>
                  void run(async () => {
                    setPreview(
                      await request<Preview>(
                        `/api/knowledge/admin/versions/${encodeURIComponent(detail.id)}/preview`,
                        { question: previewQuestion.trim() },
                      ),
                    )
                  })
                }
              >
                试检索此草稿
              </button>
              {preview && (
                <div aria-label="草稿试检索结果">
                  <p>{preview.notice}</p>
                  <p>
                    检索方式：{indexModeLabel(preview.mode)}；召回{preview.items.length}个片段
                  </p>
                  {preview.items.map((chunk) => (
                    <details key={chunk.id}>
                      <summary>
                        {chunk.section_title || chunk.id.slice(0, 8)} · 页码{chunk.page ?? '未知'}
                      </summary>
                      <pre>{chunk.text}</pre>
                    </details>
                  ))}
                  {!preview.items.length && (
                    <p className="notice amber">没有召回片段，请检查样例问题、切片与领域术语。</p>
                  )}
                </div>
              )}
              <h4>人工发布审核</h4>
              <p>
                技术检查通过不代表医学内容经过专家审核。逐条检查后勾选，切换版本会清空勾选和说明。
              </p>
              {(Object.keys(reviewLabels) as (keyof typeof reviewLabels)[]).map((key) => (
                <label className="checkbox" key={key}>
                  <input
                    type="checkbox"
                    checked={checks[key]}
                    onChange={(e) =>
                      setChecks((previous) => ({ ...previous, [key]: e.target.checked }))
                    }
                  />
                  {reviewLabels[key]}
                </label>
              ))}
              <label>
                审核说明（必填，记录核对结论与警告处理）
                <textarea
                  required
                  maxLength={2000}
                  value={reviewNote}
                  onChange={(e) => setReviewNote(e.target.value)}
                />
              </label>
              <button
                disabled={busy || !canPublish(detail.status, blockers, checks, reviewNote)}
                onClick={() => void run(() => change(detail.id, 'publish'))}
              >
                审核通过并发布
              </button>
            </section>
          )}
          {detail.status !== 'retired' && (
            <button
              disabled={busy}
              className="secondary"
              onClick={() => void run(() => change(detail.id, 'retire'))}
            >
              停用版本
            </button>
          )}
        </article>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  )
}
