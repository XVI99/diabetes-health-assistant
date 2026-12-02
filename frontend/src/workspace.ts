import type { User } from './personalTypes'

export type Page =
  | 'assessment'
  | 'qa'
  | 'dashboard'
  | 'status'
  | 'account'
  | 'history'
  | 'conversations'
  | 'extraction'
  | 'knowledge'
  | 'analytics'
  | 'business'
  | 'graph'
  | 'tasks'
  | 'operations'
  | 'evaluations'
  | 'files'
  | 'memory'
  | 'assistant'
export const pages: { id: Page; label: string; icon: string; subtitle: string }[] = [
  {
    id: 'assistant',
    label: '健康助手',
    icon: '◇',
    subtitle: '结合你的记录，获得有依据的健康建议。',
  },
  { id: 'memory', label: '我的记忆', icon: '◈', subtitle: '管理你希望助手记住的偏好与目标。' },
  {
    id: 'files',
    label: '个人资料',
    icon: '▧',
    subtitle: '安全保存报告，自主决定谁可以访问。',
  },
  {
    id: 'assessment',
    label: '健康测评',
    icon: '♡',
    subtitle: '用一份问卷，了解自己的健康状况。',
  },
  { id: 'qa', label: '智慧问答', icon: '▤', subtitle: '关于健康的问题，从可靠资料中寻找答案。' },
  {
    id: 'history',
    label: '健康记录',
    icon: '◷',
    subtitle: '查看测评记录，发现一段时间里的变化。',
  },
  {
    id: 'conversations',
    label: '个人会话',
    icon: '☷',
    subtitle: '延续之前的交流，随时回顾。',
  },
  {
    id: 'extraction',
    label: '文字辅助填表',
    icon: '✎',
    subtitle: '描述健康情况，辅助填写问卷。',
  },
  { id: 'account', label: '我的账号', icon: '♙', subtitle: '登录、维护显示名称和管理个人数据' },
  { id: 'dashboard', label: '演示大屏', icon: '▥', subtitle: '在统一日期范围内核对筛查与随访统计' },
  {
    id: 'knowledge',
    label: '资料管理',
    icon: '▧',
    subtitle: '导入资料，审核内容，发布可用知识。',
  },
  {
    id: 'analytics',
    label: '数据问数',
    icon: '⌕',
    subtitle: '查询与分析筛查、随访汇总数据。',
  },
  {
    id: 'business',
    label: '数据总览',
    icon: '▦',
    subtitle: '筛查与随访数据总览。',
  },
  {
    id: 'graph',
    label: '知识关系',
    icon: '♧',
    subtitle: '管理有来源依据的知识关系。',
  },
  {
    id: 'tasks',
    label: '分析任务',
    icon: '⇄',
    subtitle: '跟踪分析进度，管理执行中的任务。',
  },
  {
    id: 'operations',
    label: '服务监测',
    icon: '⚙',
    subtitle: '查看服务状态与请求统计。',
  },
  { id: 'evaluations', label: '问答评测', icon: '✓', subtitle: '对照原始证据，复核模型回答。' },
  { id: 'status', label: '运行状态', icon: '○', subtitle: '查看当前服务配置与就绪状态。' },
]

export interface WorkspaceGroup {
  id: string
  label: string
  icon: string
  pages: Page[]
}

const personalGroups: WorkspaceGroup[] = [
  { id: 'assessment', label: '健康测评', icon: '♡', pages: ['assessment', 'extraction'] },
  { id: 'assistant', label: '健康助手', icon: '◇', pages: ['assistant', 'qa', 'conversations'] },
  { id: 'history', label: '健康记录', icon: '◷', pages: ['history'] },
  { id: 'account', label: '我的', icon: '♙', pages: ['account', 'files', 'memory'] },
]
const adminGroups: WorkspaceGroup[] = [
  { id: 'knowledge', label: '公共知识', icon: '▧', pages: ['knowledge', 'graph'] },
  {
    id: 'analytics',
    label: '汇总分析',
    icon: '▦',
    pages: ['business', 'analytics', 'tasks', 'dashboard'],
  },
  {
    id: 'operations',
    label: '系统管理',
    icon: '⚙',
    pages: ['operations', 'evaluations', 'status'],
  },
  { id: 'account', label: '管理账号', icon: '♙', pages: ['account'] },
]

export function workspaceGroups(role: User['role']): WorkspaceGroup[] {
  return role === 'admin' ? adminGroups : role === 'user' ? personalGroups : []
}

export function workspacePage(role: User['role'], requested: Page): Page {
  const groups = workspaceGroups(role)
  const allowed = groups.flatMap((group) => group.pages)
  if (allowed.length === 0) throw new Error('账号角色无效，请重新登录')
  return allowed.includes(requested) ? requested : allowed[0]
}
