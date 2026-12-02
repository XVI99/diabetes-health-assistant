import { useEffect, useState } from 'react'
import { getModelDisclosure } from '../api'
import Icon from './Icon'
import type { ModelConsent, ModelDisclosure } from '../api'

// No localStorage or automatic renewal: each send consumes the checkbox.
export function useModelConsent(
  binding: string,
  assessment: boolean,
  history = false,
  memory = false,
  analysis = false,
) {
  const [notice, setNotice] = useState<ModelDisclosure | null>(null)
  const [failure, setFailure] = useState(false)
  const [approval, setApproval] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)
  const key = JSON.stringify([binding, assessment, history, memory, analysis, notice?.notice_id])
  const checked = approval === key
  useEffect(() => {
    const controller = new AbortController()
    getModelDisclosure(controller.signal)
      .then(setNotice)
      .catch(() => {
        if (!controller.signal.aborted) setFailure(true)
      })
    return () => controller.abort()
  }, [revision])
  const consent: ModelConsent | undefined =
    checked && notice
      ? {
          accepted: true,
          notice_id: notice.notice_id,
          scopes: [
            'question',
            ...(assessment ? ['assessment' as const] : []),
            ...(history ? ['history' as const] : []),
            ...(memory ? ['memory' as const] : []),
            ...(analysis ? ['analysis' as const] : []),
          ],
        }
      : undefined
  function take(required = true) {
    if (required && (!notice || (notice.required && !consent)))
      throw new Error('请先阅读并勾选本次外发授权；若服务配置已变化，请刷新授权说明后重新确认。')
    setApproval(null)
    return consent
  }
  return {
    take,
    control: (
      <div className="model-consent">
        <div className="consent-heading">
          <strong>
            <Icon name="shield" size={15} />
            本次模型服务授权
          </strong>
          <button
            className="consent-refresh"
            type="button"
            onClick={() => {
              setApproval(null)
              setNotice(null)
              setFailure(false)
              setRevision((value) => value + 1)
            }}
          >
            刷新说明
          </button>
        </div>
        {!notice ? (
          <p>{failure ? '授权说明加载失败，请重试。' : '正在读取服务信息…'}</p>
        ) : (
          <>
            {notice.required ? (
              <>
                <p>
                  发送内容：本轮问题{assessment ? '、所选问卷与测评' : ''}
                  {history ? '、必要的对话历史及早期话题索引' : ''}
                  {memory ? '、已确认的偏好与目标' : ''}
                  {analysis ? '、本次记录分析' : ''}，以及检索到的公共资料。
                </p>
                <div>
                  {notice.recipients.map((item, index) => (
                    <span className="consent-recipient" key={index}>
                      {item.model} · {item.host}
                    </span>
                  ))}
                </div>
                <details>
                  <summary>数据使用说明</summary>
                  {notice.recipients.map((item, index) => (
                    <p key={index}>
                      {item.purpose}：{item.model}（{item.host}）
                    </p>
                  ))}
                  <p>{notice.notice}</p>
                  {history && <p>最近历史最多 12 条、6000 字符。</p>}
                  <p>授权仅限本次。取消请求无法收回已发送的内容；未授权仍可进行本地测评。</p>
                </details>
                <label className="checkbox">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(event) => setApproval(event.target.checked ? key : null)}
                  />
                  我同意将以上内容发送给所示服务，仅用于本次问答或建议。
                </label>
              </>
            ) : (
              <p>当前为本地处理，无需外发授权。</p>
            )}
          </>
        )}
      </div>
    ),
  }
}
