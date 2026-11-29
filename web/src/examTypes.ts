import type { ExamCreateInput } from './types'

export const examTypes = [
  { value: 'weekly', label: '周考' },
  { value: 'monthly', label: '月考' },
  { value: 'midterm', label: '期中' },
  { value: 'final', label: '期末' },
] satisfies { value: ExamCreateInput['exam_type']; label: string }[]

export function examTypeLabel(type: string) {
  return examTypes.find((item) => item.value === type)?.label ?? type
}
