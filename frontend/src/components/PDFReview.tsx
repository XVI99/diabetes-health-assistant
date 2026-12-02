import { useState } from 'react'

export interface PDFBlock {
  id: string
  type: string
  text: string
  bbox?: number[]
  level?: number
  caption?: string
  footnotes?: string
}
export interface PDFReport {
  inspection?: {
    page_count: number
    pdf_version?: string
    sha256?: string
    pages: { page: number; classification: string; character_count: number; rendered: boolean }[]
    warnings: { code: string; page?: number }[]
  }
  tables?: {
    id: string
    page: number
    caption?: string
    footnotes?: string
    rows?: (string | null)[][]
    cells?: unknown[]
    review_status: string
  }[]
  provenance?: Record<string, unknown>
}

export default function PDFReview({
  versionId,
  pdf,
  pages,
}: {
  versionId: string
  pdf?: PDFReport
  pages: { page: number | null; blocks?: PDFBlock[] }[]
}) {
  const [preview, setPreview] = useState<number | null>(null)
  if (!pdf?.inspection?.page_count) return null
  const report = pdf.inspection
  return (
    <section aria-label="PDF解析核对">
      <h4>PDF预检与页级结构</h4>
      <p>
        {report.pdf_version} · 共{report.page_count}页 · 原件哈希：{report.sha256}
      </p>
      <p>预览、原始结构与识别文本需人工对照。表格数值、单位、注释和双栏顺序尤其需要核对。</p>
      <table>
        <thead>
          <tr>
            <th>页码</th>
            <th>页面类型</th>
            <th>原生文字数</th>
            <th>渲染</th>
            <th>核对</th>
          </tr>
        </thead>
        <tbody>
          {report.pages.map((row) => (
            <tr key={row.page}>
              <td>{row.page}</td>
              <td>{row.classification}</td>
              <td>{row.character_count}</td>
              <td>{row.rendered ? '通过' : '异常'}</td>
              <td>
                <button type="button" onClick={() => setPreview(row.page)}>
                  预览原页
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {preview && (
        <div>
          <button onClick={() => setPreview(null)}>关闭预览</button>
          <img
            style={{ maxWidth: '100%', maxHeight: 900 }}
            alt={`原始PDF第${preview}页`}
            src={`/api/knowledge/admin/versions/${encodeURIComponent(versionId)}/pdf/pages/${preview}/preview`}
          />
        </div>
      )}
      {pages.map((row) => (
        <details key={row.page ?? 'unknown'}>
          <summary>第{row.page ?? '未知'}页内容块与坐标</summary>
          {row.blocks?.map((block) => (
            <div key={block.id}>
              <strong>
                {block.id} · {block.type} · 标题层级{block.level ?? '—'}
              </strong>
              <p>坐标：{block.bbox?.join(', ') ?? '未知'}</p>
              <pre>{block.text}</pre>
              {block.caption && <p>图表标题：{block.caption}</p>}
              {block.footnotes && <p>注释：{block.footnotes}</p>}
            </div>
          ))}
        </details>
      ))}
      {pdf.tables?.map((table) => (
        <details key={table.id}>
          <summary>
            表格 {table.id} · 第{table.page}页 · {table.review_status}
          </summary>
          <p>{table.caption}</p>
          <div style={{ overflowX: 'auto' }}>
            <table>
              <tbody>
                {table.rows?.map((row, i) => (
                  <tr key={i}>
                    {row.map((cell, j) => (
                      <td key={j}>{cell === null ? '（合并单元格延续）' : cell}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>注释：{table.footnotes || '未提取，需对照原图'}</p>
          <details>
            <summary>单元格跨度及原始元数据</summary>
            <pre>{JSON.stringify(table.cells, null, 2)}</pre>
          </details>
        </details>
      ))}
      <details>
        <summary>解析器版本、跨页表格候选与处理记录</summary>
        <pre>{JSON.stringify(pdf.provenance, null, 2)}</pre>
      </details>
    </section>
  )
}
