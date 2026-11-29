import { examTypeLabel } from '../examTypes'
import { CAP_ITEMS } from '../permissions'
import type { AuditLog } from '../types'

export const AUDIT_ACTIONS = {
  'score.create': '录入成绩',
  'score.update': '修改成绩',
  'exam.create': '创建考试',
  'exam.update': '修改考试（含发布）',
  'exam.import': '导入考试',
  'export.download': '导出文件',
  'auth.login.success': '登录成功',
  'auth.login.failed': '登录失败',
  'user.create': '创建用户',
  'user.update': '修改用户',
  'user.disable': '禁用用户',
  'user.password_reset': '重置密码',
  'user.change_password': '修改本人密码',
  'user.admin_create': '创建管理员',
  'user.admin_update': '修改管理员账号',
  'user.admin_bootstrap': '初始化管理员',
  'user.admin_recover': '恢复管理员账号',
  'role.create': '创建角色',
  'role.update': '修改角色',
  'role.admin_update': '修改管理员角色',
  'role.delete': '删除角色',
  'subject.create': '新增科目',
  'subject.update': '修改科目',
  'subject.delete': '删除科目',
  'config.update': '修改系统配置',
}

const FIELD_LABELS = {
  name: '名称', username: '账号', display_name: '姓名', status: '状态', code: '角色代码', key: '配置项',
  score: '成绩', full_score: '满分', sort_order: '排序',
  exam_type: '考试类型', exam_date: '考试日期', subjects: '考试科目',
  students: '学生数', scores: '成绩记录数',
  role_codes: '角色', permissions: '权限', class_ids: '班级范围', subject_ids: '科目范围',
  class_public_ids: '班级范围', subject_public_ids: '科目范围',
  kind: '导出类型', scope: '导出范围', class_public_id: '班级', subject_public_id: '科目',
  ip: '来源 IP', last_seen: '最近失败时间', count: '失败次数', throttled: '其中限流次数', sampled: '采样记录',
  reason: '原因或工单', source: '操作来源', must_change_password: '下次登录须改密', administrator: '管理员操作',
}
const STATUS_LABELS = { active: '启用', disabled: '禁用', draft: '草稿', published: '已发布' }
const ROLE_LABELS = { admin: '管理员', grade_leader: '年级组长', head_teacher: '班主任', teacher: '科任老师', viewer: '只读' }
const EXPORT_LABELS = { full: '完整成绩表', stats: '考试统计表', grade_rank: '年级排名表', class_rank: '班级排名表' }
const CONFIG_LABELS = { 'export.full': '完整成绩表模板', 'export.stats': '统计表模板', 'stats.config': '统计口径' }
const SCOPE_LABELS = { all: '按模板', classes: '年级与各班', grade: '仅年级' }
const CAP_LABELS = Object.fromEntries(CAP_ITEMS.map(({ key, label }) => [key, label]))
const HIDDEN_FIELDS = new Set(['exam_id', 'student_id', 'subject_id', 'public_id'])
const SCORE_RECORD = /^exam=([0-9]+);student=([0-9]+);subject=([0-9]+)$/

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

export function formatAuditTime(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : timeFormat.format(date)
}

function payload(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function label(labels: Record<string, string>, code: string) {
  return Object.hasOwn(labels, code) ? labels[code]! : code
}

function text(value: unknown): string | undefined {
  if (typeof value === 'number') return String(value)
  return typeof value === 'string' && value !== '' ? value : undefined
}

function withId(name: string, value: unknown) {
  const id = text(value)
  return id ? `${name} #${id}` : undefined
}

function scoreValue(value: unknown) {
  if (value == null) return '缺考'
  const score = text(value)
  return score === undefined ? '—' : `${score} 分`
}

function hasScoreChange(entry: AuditLog) {
  return (entry.action === 'score.create' || entry.action === 'score.update') &&
    (Object.hasOwn(payload(entry.old_value), 'score') || Object.hasOwn(payload(entry.new_value), 'score'))
}

export function auditAction(entry: AuditLog) {
  if (entry.action === 'exam.update') {
    const before = payload(entry.old_value).status
    const after = payload(entry.new_value).status
    if (before === 'draft' && after === 'published') return '发布考试'
    if (before === 'published' && after === 'draft') return '撤回考试发布'
    return '修改考试'
  }
  return label(AUDIT_ACTIONS, entry.action)
}

export function auditActor(entry: AuditLog) {
  if (entry.action === 'auth.login.failed' && entry.actor === 'auth' && text(payload(entry.new_value).count)) {
    return '系统（登录保护）'
  }
  return entry.actor ?? '—'
}

export function auditSummary(entry: AuditLog) {
  const before = payload(entry.old_value)
  const after = payload(entry.new_value)
  const data = { ...before, ...after }
  const context = entry.context
  const parts: (string | undefined)[] = []

  if (entry.table_name === 'scores') {
    const record = entry.record_id?.match(SCORE_RECORD)
    parts.push(context?.exam ?? withId('考试', data.exam_id ?? record?.[1]), context?.class,
      context?.student ?? withId('学生', data.student_id ?? record?.[2]),
      context?.subject ?? withId('科目', data.subject_id ?? record?.[3]))
    if (hasScoreChange(entry)) {
      const score = scoreValue(after.score)
      parts.push(entry.action === 'score.create' ? score : `${scoreValue(before.score)} → ${score}`)
    }
  } else if (entry.action === 'auth.login.failed') {
    const count = text(after.count)
    const throttled = text(after.throttled)
    const target = context?.username ?? withId('账号', entry.record_id)
    parts.push(target ?? (count ? '未知账号（合计）' : undefined))
    if (count) {
      const limited = throttled ? `（其中 ${throttled} 次限流）` : ''
      parts.push(`${count} 次失败${limited}`)
    } else if (after.sampled === true) {
      parts.push('采样记录')
    }
    if (text(after.ip)) parts.push(`${count ? '最近 IP' : '来源 IP'} ${text(after.ip)}`)
  } else if (entry.action === 'auth.login.success') {
    if (text(after.ip)) parts.push(`来源 IP ${text(after.ip)}`)
  } else if (entry.table_name === 'users') {
    parts.push(text(data.username) ?? context?.username ?? withId('账号', entry.record_id))
    if (text(data.status)) parts.push(label(STATUS_LABELS, String(data.status)))
    if (entry.action === 'user.password_reset' || after.must_change_password === true) parts.push('下次登录须改密')
  } else if (entry.table_name === 'exports') {
    const kind = text(data.kind)
    parts.push(context?.exam ?? withId('考试', entry.record_id), kind && label(EXPORT_LABELS, kind))
    if (kind === 'grade_rank' || kind === 'class_rank') {
      parts.push(context?.class ?? withId('班级', data.class_public_id))
      parts.push(context?.subject ?? (data.subject_public_id == null ? '总分' : withId('科目', data.subject_public_id)))
    }
  } else if (entry.table_name === 'app_config' && entry.record_id) {
    parts.push(label(CONFIG_LABELS, entry.record_id))
  } else {
    const nameBefore = text(before.name)
    const nameAfter = text(after.name)
    if (nameBefore && nameAfter && nameBefore !== nameAfter) parts.push(`${nameBefore} → ${nameAfter}`)
    else parts.push(nameAfter ?? nameBefore ?? context?.exam ?? text(data.code))
    if (entry.table_name === 'exams' && text(data.exam_type)) parts.push(examTypeLabel(String(data.exam_type)))
  }

  return parts.filter(Boolean).join(' · ') || withId('记录', entry.record_id) || '—'
}

function displayValue(key: string, value: unknown, entry: AuditLog): string {
  if (value === undefined) return '—'
  if (key === 'subject_public_id' && value === null && entry.action === 'export.download') return '总分'
  if (value === null) return '未设置'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (key === 'status' && typeof value === 'string') return label(STATUS_LABELS, value)
  if (key === 'exam_type' && typeof value === 'string') return examTypeLabel(value)
  if (key === 'kind' && typeof value === 'string') return label(EXPORT_LABELS, value)
  if (key === 'key' && typeof value === 'string') return label(CONFIG_LABELS, value)
  if (key === 'scope' && typeof value === 'string') return label(SCOPE_LABELS, value)
  if (key === 'source' && value === 'bulk_publish') return '批量发布工具'
  if (key === 'last_seen' && typeof value === 'string') return formatAuditTime(value)
  if (key === 'full_score' || key === 'score') return scoreValue(value)
  if (key === 'class_public_id' && entry.context?.class) return entry.context.class
  if (key === 'subject_public_id' && entry.context?.subject) return entry.context.subject
  if (key === 'permissions') {
    const values = Object.entries(payload(value)).map(([code, enabled]) =>
      `${label(CAP_LABELS, code)}：${enabled === true ? '允许' : enabled === false ? '禁止' : JSON.stringify(enabled)}`,
    )
    return values.join('\n') || '未单独配置'
  }
  if (Array.isArray(value)) {
    return value.map((item) => key === 'role_codes' && typeof item === 'string'
      ? label(ROLE_LABELS, item) : text(item) ?? JSON.stringify(item)).join('、') || '无'
  }
  return text(value) ?? JSON.stringify(value)
}

export function auditDetails(entry: AuditLog) {
  const before = payload(entry.old_value)
  const after = payload(entry.new_value)
  if (hasScoreChange(entry)) {
    return {
      compares: true,
      fields: [{ label: '成绩', before: scoreValue(before.score), after: scoreValue(after.score) }],
    }
  }
  const compares = entry.old_value != null && entry.new_value != null
  const hidden = new Set(HIDDEN_FIELDS)
  if (entry.action === 'export.download') {
    const rankExport = after.kind === 'grade_rank' || after.kind === 'class_rank'
    if (after.kind !== 'full') hidden.add('scope')
    if (!rankExport) hidden.add('subject_public_id')
    if (!rankExport || !after.class_public_id) hidden.add('class_public_id')
  }
  const fields = []
  for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) {
    if (hidden.has(key)) continue
    const old = Object.hasOwn(before, key) ? before[key] : undefined
    const next = Object.hasOwn(after, key) ? after[key] : undefined
    if (compares && JSON.stringify(old) === JSON.stringify(next)) continue
    fields.push({
      label: label(FIELD_LABELS, key),
      before: displayValue(key, old, entry),
      after: displayValue(key, entry.new_value == null ? old : next, entry),
    })
  }
  return { compares, fields }
}
