import { http } from './client'
import type {
  AuditLog,
  ClassItem,
  ComparisonRankRow,
  Exam,
  ExamCreateInput,
  ExamDetail,
  ExamInfo,
  ExamOption,
  ExamUpdateInput,
  Overview,
  RankRow,
  RoleItem,
  Stats,
  StatsConfig,
  Student,
  Subject,
  SubjectManage,
  User,
  UserItem,
} from '../types'

export const authApi = {
  login: (username: string, password: string, sharedDevice = false) =>
    http.post<{ role: string | null; must_change_password: boolean }>('/auth/login', {
      username,
      password,
      shared_device: sharedDevice,
    }),
  logout: () => http.post('/auth/logout'),
  me: () => http.get<User>('/auth/me'),
  changePassword: (old_password: string, new_password: string) =>
    http.post('/auth/change-password', { old_password, new_password }),
}

export const metaApi = {
  classes: (signal?: AbortSignal) => http.get<ClassItem[]>('/classes', { signal }),
  subjects: () => http.get<Subject[]>('/subjects'),
}

export const examApi = {
  list: () => http.get<Exam[]>('/exams'),
  create: (body: ExamCreateInput) => http.post<ExamOption>('/exams', body),
  update: (examPid: string, body: ExamUpdateInput) =>
    http.patch<ExamInfo>(`/exams/${examPid}`, body),
  detail: (examPid: string, signal?: AbortSignal) =>
    http.get<ExamDetail>(`/exams/${examPid}`, { signal }),
  students: (examPid: string, classPid?: string, signal?: AbortSignal) =>
    http.get<Student[]>(`/exams/${examPid}/students`, {
      params: classPid ? { class_public_id: classPid } : {},
      signal,
    }),
  saveScores: (
    examPid: string,
    items: { student_public_id: string; subject_public_id: string; score: number | null }[],
  ) => http.post<{ saved: number; changed: number }>(`/exams/${examPid}/scores`, { items }),
  rankings: (
    examPid: string,
    { classPid, subjectPid, signal }: { classPid?: string; subjectPid?: string; signal?: AbortSignal },
  ) => {
    const scope = classPid ? `/classes/${classPid}` : ''
    const item = subjectPid ? `/subjects/${subjectPid}` : '/total'
    return http.get<RankRow[]>(`/exams/${examPid}/rankings${scope}${item}`, { signal })
  },
  comparisonRanks: (examPid: string, referenceExamPid: string, classPid?: string, signal?: AbortSignal) =>
    http.get<{ current: ComparisonRankRow[]; reference: ComparisonRankRow[] }>(
      `/exams/${examPid}/rankings/comparison`,
      { params: { reference_exam_pid: referenceExamPid, class_pid: classPid }, signal },
    ),
  stats: (examPid: string) => http.get<Stats>(`/exams/${examPid}/stats`),
  exportFile: (
    examPid: string,
    params: { kind: string; scope?: string; subject_pid?: string; class_pid?: string },
  ) =>
    http.get<Blob>(`/exams/${examPid}/export.xlsx`, {
      params,
      responseType: 'blob',
      timeout: 120000,
    }),
}

export const auditApi = {
  list: (params: Record<string, unknown>, signal?: AbortSignal) =>
    http.get<{ total: number; items: AuditLog[] }>('/audit-logs', { params, signal }),
}

export const overviewApi = {
  get: (examPid: string, classPid?: string) =>
    http.get<Overview>(`/exams/${examPid}/overview`, {
      params: classPid ? { class_pid: classPid } : {},
    }),
}

export const configApi = {
  getStats: () => http.get<StatsConfig>('/config/stats'),
  saveStats: (body: StatsConfig) => http.put<StatsConfig>('/config/stats', body),
  getExport: (name: 'full' | 'stats') =>
    http.get<Record<string, unknown>>(`/config/export/${name}`),
  saveExport: (name: 'full' | 'stats', body: Record<string, unknown>) =>
    http.put<Record<string, unknown>>(`/config/export/${name}`, body),
}

export const subjectApi = {
  list: () => http.get<SubjectManage[]>('/subjects/manage'),
  create: (body: Record<string, unknown>) =>
    http.post<SubjectManage>('/subjects', body),
  update: (pid: string, body: Record<string, unknown>) =>
    http.patch<SubjectManage>(`/subjects/${pid}`, body),
  remove: (pid: string) => http.delete(`/subjects/${pid}`),
}

export const userApi = {
  list: () => http.get<UserItem[]>('/users'),
  create: (body: Record<string, unknown>) => http.post<UserItem>('/users', body),
  update: (pid: string, body: Record<string, unknown>) =>
    http.patch<UserItem>(`/users/${pid}`, body),
  disable: (pid: string) => http.delete(`/users/${pid}`),
}

export const roleApi = {
  list: () => http.get<RoleItem[]>('/roles'),
  create: (body: Record<string, unknown>) => http.post<RoleItem>('/roles', body),
  update: (code: string, body: Record<string, unknown>) =>
    http.patch<RoleItem>(`/roles/${code}`, body),
  remove: (code: string) => http.delete(`/roles/${code}`),
}

export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}
