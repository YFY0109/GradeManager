<template>
  <div>
    <div class="toolbar">
      <el-input
        v-model="keyword"
        placeholder="搜索姓名或考号"
        aria-label="搜索姓名或考号"
        clearable
        style="width: 220px; max-width: 100%"
      />
      <el-select
        v-if="compareExams.length && (canViewTotalForExam || subjects.length)"
        v-model="comparePid"
        placeholder="对比考试（可选）"
        clearable
        style="width: 200px"
      >
        <el-option
          v-for="exam in compareExams"
          :key="exam.public_id"
          :label="exam.name"
          :value="exam.public_id"
        />
      </el-select>
      <el-button v-if="compareExam" link @click="comparePid = ''">退出对比</el-button>
      <el-select
        v-if="subjects.length && !compareExam"
        v-model="visibleSubjects"
        multiple
        collapse-tags
        placeholder="显示科目"
        style="width: 220px"
      >
        <el-option
          v-for="subject in subjects"
          :key="subject.public_id"
          :label="subject.name"
          :value="subject.public_id"
        />
      </el-select>
      <el-button v-if="!compareExam" @click="openFilters">
        筛选{{ enabledFilterCount ? `（${enabledFilterCount}）` : '' }}
      </el-button>
      <el-button v-if="canExportFull" :loading="exporting" @click="exportExcel()">
        导出成绩表
      </el-button>
      <el-dropdown v-if="canExportRank" @command="exportExcel">
        <el-button :loading="exporting" :disabled="loading || !rows.length">
          导出排名
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item v-if="canViewTotalForExam" :command="TOTAL">总分</el-dropdown-item>
            <el-dropdown-item
              v-for="subject in subjects"
              :key="subject.public_id"
              :command="subject.public_id"
            >
              {{ subject.name }}
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <span class="muted">{{ searchTerm ? '匹配' : '共' }} {{ matchedRows.length }} 人</span>
      <span v-if="loadError" class="muted" role="status">
        {{ loadError }}
        <el-button link type="primary" @click="reload += 1">重试</el-button>
      </span>
    </div>

    <ScoreComparisonPanel
      v-if="compareExam"
      :key="compareExam.public_id"
      v-model:page-size="pageSize"
      :exam-pid="examPid"
      :current-name="currentExam?.name || '本次考试'"
      :reference-exam="compareExam"
      :class-pid="reportClassPid"
      :current-subjects="examSubjects"
      :visible-subjects="subjects"
      :can-view-total="canViewTotalForExam"
      :rank-fields="rankFields"
      :rows="matchedRows"
      :loading-current="loading"
      :searching="!!searchTerm"
    />
    <el-table
      v-else
      :key="`${examPid}:${scopeType}`"
      v-loading="loading"
      :data="pagedRows"
      row-key="public_id"
      border
      stripe
      :height="isMobile ? 'calc(100dvh - 320px)' : 'calc(100vh - 370px)'"
      :empty-text="searchTerm || hasActiveFilters ? '未找到符合条件的学生' : '暂无学生数据'"
      @sort-change="changeSort"
    >
      <el-table-column
        prop="student_no"
        label="考号"
        :width="isMobile ? 90 : 110"
        :fixed="!isMobile"
      />
      <el-table-column prop="name" label="姓名" :width="isMobile ? 80 : 100" fixed />
      <el-table-column
        v-if="scopeType === 'grade'"
        prop="class"
        label="班级"
        :width="isMobile ? 70 : 80"
        :fixed="!isMobile"
      />
      <el-table-column v-if="canViewTotalForExam" label="总分" width="90">
        <template #default="{ row }">{{ row.totalText }}</template>
      </el-table-column>
      <el-table-column
        v-for="rank in canViewTotalForExam ? rankFields : []"
        :key="rank.key"
        :label="`总分${rank.label}`"
        :prop="`${TOTAL}:${rank.key}`"
        sortable="custom"
        width="110"
      >
        <template #default="{ row }">
          <span :title="rankTitle(row, `${TOTAL}:${rank.key}`)">
            {{ row.ranks[`${TOTAL}:${rank.key}`] ?? '—' }}
          </span>
        </template>
      </el-table-column>
      <el-table-column
        v-if="showFilteredRank"
        label="筛选排名"
        prop="filtered_rank"
        sortable="custom"
        width="120"
      >
        <template #default="{ row }">
          {{ filteredRankMap.get(row.public_id) ?? '—' }}
        </template>
      </el-table-column>
      <template v-for="subject in shownSubjects" :key="subject.public_id">
        <el-table-column :label="subject.name" width="80">
          <template #default="{ row }">{{ row.scores[subject.name] ?? '—' }}</template>
        </el-table-column>
        <el-table-column
          v-for="rank in rankFields"
          :key="rank.key"
          :label="`${subject.name}${rank.label}`"
          :prop="`${subject.public_id}:${rank.key}`"
          sortable="custom"
          width="110"
        >
          <template #default="{ row }">
            <span :title="rankTitle(row, `${subject.public_id}:${rank.key}`)">
              {{ row.ranks[`${subject.public_id}:${rank.key}`] ?? '—' }}
            </span>
          </template>
        </el-table-column>
      </template>
    </el-table>

    <TablePager
      v-if="!compareExam"
      :page="page"
      :page-size="pageSize"
      :total="matchedRows.length"
      @update:page="page = $event"
      @update:page-size="pageSize = $event"
    />

    <el-dialog
      v-model="filterDialogVisible"
      title="成绩筛选"
      width="min(760px, 94vw)"
      append-to-body
    >
      <div class="filter-list">
        <div v-if="canFilterClass" class="filter-block">
          <el-checkbox v-model="draftFilters.class.enabled">班级</el-checkbox>
          <div v-if="draftFilters.class.enabled" class="filter-config">
            <el-select
              v-model="draftFilters.class.names"
              multiple
              collapse-tags
              placeholder="选择班级"
              style="width: 100%"
            >
              <el-option
                v-for="name in classFilterOptions"
                :key="name"
                :label="name"
                :value="name"
              />
            </el-select>
          </div>
        </div>

        <div v-if="canViewTotalForExam" class="filter-block">
          <el-checkbox v-model="draftFilters.total.enabled">总分区间</el-checkbox>
          <div v-if="draftFilters.total.enabled" class="filter-config">
            <el-input-number
              v-model="draftFilters.total.min"
              :min="0"
              :max="totalFullScore"
              :precision="1"
              placeholder="最低分"
              style="width: 150px"
            />
            <span class="muted">至</span>
            <el-input-number
              v-model="draftFilters.total.max"
              :min="0"
              :max="totalFullScore"
              :precision="1"
              placeholder="最高分"
              style="width: 150px"
            />
          </div>
        </div>

        <div v-if="rankFields.length" class="filter-block">
          <el-checkbox v-model="draftFilters.rank.enabled">总分排名区间</el-checkbox>
          <div v-if="draftFilters.rank.enabled" class="filter-config">
            <el-select
              v-if="rankFields.length > 1"
              v-model="draftFilters.rank.field"
              style="width: 120px"
            >
              <el-option
                v-for="field in rankFields"
                :key="field.key"
                :label="field.label"
                :value="field.key"
              />
            </el-select>
            <el-input-number
              v-model="draftFilters.rank.min"
              :min="1"
              :max="9999"
              placeholder="最低名次"
              style="width: 150px"
            />
            <span class="muted">至</span>
            <el-input-number
              v-model="draftFilters.rank.max"
              :min="1"
              :max="9999"
              placeholder="最高名次"
              style="width: 150px"
            />
          </div>
        </div>

        <div v-if="subjects.length" class="filter-block">
          <el-checkbox v-model="draftFilters.absent.enabled">缺考情况</el-checkbox>
          <div v-if="draftFilters.absent.enabled" class="filter-config">
            <el-radio-group v-model="draftFilters.absent.mode">
              <el-radio value="none">全部齐全</el-radio>
              <el-radio value="any">有缺考</el-radio>
              <el-radio value="subject">指定科目缺考</el-radio>
            </el-radio-group>
            <el-select
              v-if="draftFilters.absent.mode === 'subject'"
              v-model="draftFilters.absent.subjectPid"
              placeholder="选择科目"
              style="width: 150px"
            >
              <el-option
                v-for="subject in subjects"
                :key="subject.public_id"
                :label="subject.name"
                :value="subject.public_id"
              />
            </el-select>
          </div>
        </div>

        <div v-if="subjects.length" class="filter-block">
          <el-checkbox v-model="draftFilters.subjectScore.enabled">
            单科成绩区间
          </el-checkbox>
          <div v-if="draftFilters.subjectScore.enabled" class="filter-config subject-range-config">
            <el-select
              v-model="subjectScoreSelection"
              multiple
              collapse-tags
              placeholder="选择科目（可多选）"
              style="width: 100%"
            >
              <el-option
                v-for="subject in subjects"
                :key="subject.public_id"
                :label="subject.name"
                :value="subject.public_id"
              />
            </el-select>
            <div
              v-for="item in draftFilters.subjectScore.items"
              :key="item.subjectPid"
              class="subject-range-row"
            >
              <span class="subject-range-name">{{ subjectName(item.subjectPid) }}</span>
              <el-input-number
                v-model="item.min"
                :min="0"
                :max="subjectFullScore(item.subjectPid)"
                :precision="1"
                placeholder="最低分"
                style="width: 130px"
              />
              <span class="muted">至</span>
              <el-input-number
                v-model="item.max"
                :min="0"
                :max="subjectFullScore(item.subjectPid)"
                :precision="1"
                placeholder="最高分"
                style="width: 130px"
              />
              <el-button
                link
                type="danger"
                @click="removeSubjectRange(item.subjectPid)"
              >
                移除
              </el-button>
            </div>
            <p v-if="!draftFilters.subjectScore.items.length" class="muted subject-range-tip">
              选择科目后，可为每科分别设置分数区间。
            </p>
          </div>
        </div>
      </div>

      <template #footer>
        <el-button @click="clearDraftFilters">清空筛选</el-button>
        <el-button @click="filterDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="applyFilters">应用筛选</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { downloadBlob, examApi } from '../../api'
import TablePager from '../../components/TablePager.vue'
import { useAuthStore } from '../../stores/auth'
import type { Exam, ExamSubject, Student } from '../../types'
import ScoreComparisonPanel from './ScoreComparisonPanel.vue'
import { TOTAL_RANK_ITEM as TOTAL } from './scoreComparison'
import type { RankedStudent, RankField } from './scoreComparison'

interface ScoreRow extends RankedStudent {
  total: number | null
  totalText: string
}

interface SubjectScoreRange {
  subjectPid: string
  min?: number
  max?: number
}

interface ScoreFilters {
  class: { enabled: boolean; names: string[] }
  total: { enabled: boolean; min?: number; max?: number }
  rank: {
    enabled: boolean
    field: 'grade_rank' | 'class_rank'
    min?: number
    max?: number
  }
  absent: {
    enabled: boolean
    mode: 'none' | 'any' | 'subject'
    subjectPid: string
  }
  subjectScore: {
    enabled: boolean
    items: SubjectScoreRange[]
  }
}

function makeFilters(): ScoreFilters {
  return {
    class: { enabled: false, names: [] },
    total: { enabled: false },
    rank: { enabled: false, field: 'grade_rank' },
    absent: { enabled: false, mode: 'none', subjectPid: '' },
    subjectScore: { enabled: false, items: [] },
  }
}

function cloneFilters(filters: ScoreFilters): ScoreFilters {
  return JSON.parse(JSON.stringify(filters)) as ScoreFilters
}

type SortOrder = 'ascending' | 'descending'
const RANK_BATCH_SIZE = 3

const props = defineProps<{
  examPid: string
  scopeType: 'grade' | 'class'
  classPid: string
  exams: Exam[]
}>()
const auth = useAuthStore()
const FILTERED_RANK = 'filtered_rank'
const isMobile = ref(window.innerWidth < 768)

function handleResize() {
  isMobile.value = window.innerWidth < 768
}

onMounted(() => window.addEventListener('resize', handleResize))
onBeforeUnmount(() => window.removeEventListener('resize', handleResize))

const rows = shallowRef<ScoreRow[]>([])
const examSubjects = ref<ExamSubject[]>([])
const subjectsComplete = ref(false)
const visibleSubjects = ref<string[]>([])
const comparePid = ref('')
const loading = ref(false)
const loadError = ref('')
const reload = ref(0)
const exporting = ref(false)
const keyword = ref('')
const page = ref(1)
const pageSize = ref(50)
const sort = ref<{ prop: string; order: SortOrder } | null>(null)
const filters = ref<ScoreFilters>(makeFilters())
const draftFilters = ref<ScoreFilters>(makeFilters())
const filterDialogVisible = ref(false)

const reportClassPid = computed(() => props.scopeType === 'class' ? props.classPid : undefined)
const canRankGrade = computed(() => auth.can('can_rank_grade'))
const canRankClass = computed(() => props.scopeType === 'class' && auth.can('can_rank_class'))
const rankFields = computed(() => {
  const fields: RankField[] = []
  if (canRankGrade.value) fields.push({ key: 'grade_rank', label: '年排' })
  if (canRankClass.value) fields.push({ key: 'class_rank', label: '班排' })
  return fields
})
const allowedSubjectIds = computed(() =>
  auth.user?.scope.all_subjects ? null : new Set(auth.user?.scope.subject_public_ids ?? []),
)
const subjects = computed(() => {
  if (!auth.can('view_subject')) return []
  return examSubjects.value.filter(
    (subject) => !allowedSubjectIds.value || allowedSubjectIds.value.has(subject.public_id),
  )
})
const shownSubjects = computed(() =>
  subjects.value.filter((subject) => visibleSubjects.value.includes(subject.public_id)),
)
const showFilteredRank = computed(
  () =>
    shownSubjects.value.length > 0 &&
    shownSubjects.value.length < examSubjects.value.length,
)
const filteredRankMap = computed(() => {
  const ranks = new Map<string, number>()
  if (!showFilteredRank.value) return ranks
  const totals: { publicId: string; total: number }[] = []
  for (const row of rows.value) {
    const values = shownSubjects.value.map((subject) => row.scores[subject.name])
    if (values.some((value) => value == null)) continue
    totals.push({
      publicId: row.public_id,
      total: values.reduce<number>((sum, value) => sum + Number(value), 0),
    })
  }
  totals.sort((a, b) => b.total - a.total)
  let previous: number | null = null
  let rank = 0
  totals.forEach((item, index) => {
    if (previous === null || item.total !== previous) {
      rank = index + 1
      previous = item.total
    }
    ranks.set(item.publicId, rank)
  })
  return ranks
})
const canViewTotalForExam = computed(() => subjectsComplete.value && canViewTotal(examSubjects.value))
const canExportFull = computed(() =>
  auth.can('export') && auth.can('can_report_grade') && auth.user?.scope.all_subjects,
)
const canExportRank = computed(() =>
  auth.can('export') &&
  (props.scopeType === 'class' ? canRankClass.value : canRankGrade.value) &&
  (canViewTotalForExam.value || subjects.value.length > 0),
)
const currentExam = computed(() => props.exams.find((exam) => exam.public_id === props.examPid))
const compareExams = computed(() => props.exams.filter((exam) => exam.public_id !== props.examPid))
const compareExam = computed(() => compareExams.value.find((exam) => exam.public_id === comparePid.value))

const classFilterOptions = computed(() =>
  [...new Set(rows.value.map((row) => row.class))].sort((a, b) =>
    a.localeCompare(b, 'zh-Hans-CN', { numeric: true }),
  ),
)
const canFilterClass = computed(
  () => props.scopeType === 'grade' && classFilterOptions.value.length > 1,
)
const totalFullScore = computed(() =>
  examSubjects.value.reduce((sum, subject) => sum + Number(subject.full_score), 0),
)
function subjectFullScore(subjectPid: string) {
  const subject = subjects.value.find((item) => item.public_id === subjectPid)
  return subject ? Number(subject.full_score) : 150
}

function subjectName(subjectPid: string) {
  return subjects.value.find((item) => item.public_id === subjectPid)?.name || '未选择科目'
}

function rankTitle(row: ScoreRow, key: string) {
  const tied = row.tied?.[key]
  return tied && tied > 1 ? `并列 ${tied} 人` : undefined
}

function removeSubjectRange(subjectPid: string) {
  draftFilters.value.subjectScore.items = draftFilters.value.subjectScore.items.filter(
    (item) => item.subjectPid !== subjectPid,
  )
}

const subjectScoreSelection = computed<string[]>({
  get: () => draftFilters.value.subjectScore.items.map((item) => item.subjectPid),
  set: (pids) => {
    const current = new Map(
      draftFilters.value.subjectScore.items.map((item) => [item.subjectPid, item]),
    )
    draftFilters.value.subjectScore.items = pids.map(
      (pid) => current.get(pid) ?? { subjectPid: pid },
    )
  },
})
const enabledFilterCount = computed(() => countActiveFilters(filters.value))
const hasActiveFilters = computed(() => enabledFilterCount.value > 0)

const sortedRows = computed(() => {
  const item = sort.value?.prop.split(':')[0]
  const hasSortColumn = item === TOTAL
    ? canViewTotalForExam.value
    : item === FILTERED_RANK
      ? showFilteredRank.value
      : shownSubjects.value.some((subject) => subject.public_id === item)
  const activeSort = hasSortColumn ? sort.value : null
  const defaultRank = canRankClass.value ? 'class_rank' : 'grade_rank'
  const prop = activeSort?.prop ?? `${TOTAL}:${defaultRank}`
  const direction = activeSort?.order === 'descending' ? -1 : 1
  return [...rows.value].sort((a, b) => {
    const rankA = item === FILTERED_RANK
      ? filteredRankMap.value.get(a.public_id) ?? Infinity
      : a.ranks[prop] ?? Infinity
    const rankB = item === FILTERED_RANK
      ? filteredRankMap.value.get(b.public_id) ?? Infinity
      : b.ranks[prop] ?? Infinity
    if (rankA === rankB) return a.student_no.localeCompare(b.student_no)
    if (!Number.isFinite(rankA)) return 1
    if (!Number.isFinite(rankB)) return -1
    return (rankA - rankB) * direction
  })
})
const searchTerm = computed(() => keyword.value.trim().toLowerCase())
const filteredRows = computed(() =>
  sortedRows.value.filter((row) => matchesFilters(row, filters.value)),
)
const matchedRows = computed(() => {
  const term = searchTerm.value
  if (!term) return filteredRows.value
  return filteredRows.value.filter(
    (row) => row.name.toLowerCase().includes(term) || row.student_no.toLowerCase().includes(term),
  )
})
const pagedRows = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return pageSize.value === 0
    ? matchedRows.value
    : matchedRows.value.slice(start, start + pageSize.value)
})

function changeSort({ prop, order }: { prop: string; order: SortOrder | null }) {
  sort.value = order ? { prop, order } : null
  page.value = 1
}

function hasRange(range: { min?: number; max?: number }) {
  return range.min != null || range.max != null
}

function inRange(value: number, range: { min?: number; max?: number }) {
  if (range.min != null && value < range.min) return false
  if (range.max != null && value > range.max) return false
  return true
}

function countActiveFilters(current: ScoreFilters) {
  let count = 0
  if (canFilterClass.value && current.class.enabled && current.class.names.length) {
    count += 1
  }
  if (canViewTotalForExam.value && current.total.enabled && hasRange(current.total)) {
    count += 1
  }
  if (rankFields.value.length && current.rank.enabled && hasRange(current.rank)) {
    count += 1
  }
  if (subjects.value.length && current.absent.enabled) {
    count += 1
  }
  if (
    subjects.value.length &&
    current.subjectScore.enabled &&
    current.subjectScore.items.some(
      (item) => item.subjectPid && hasRange(item),
    )
  ) {
    count += 1
  }
  return count
}

function matchesFilters(row: ScoreRow, current: ScoreFilters) {
  if (
    canFilterClass.value &&
    current.class.enabled &&
    current.class.names.length &&
    !current.class.names.includes(row.class)
  ) {
    return false
  }

  if (
    canViewTotalForExam.value &&
    current.total.enabled &&
    hasRange(current.total)
  ) {
    if (row.total == null || !inRange(row.total, current.total)) return false
  }

  if (rankFields.value.length && current.rank.enabled && hasRange(current.rank)) {
    if (rankFields.value.some((field) => field.key === current.rank.field)) {
      const rank = row.ranks[`${TOTAL}:${current.rank.field}`]
      if (rank == null || !inRange(rank, current.rank)) return false
    }
  }

  if (subjects.value.length && current.absent.enabled) {
    const names = subjects.value.map((subject) => subject.name)
    const missing = names.filter((name) => row.scores[name] == null)
    if (current.absent.mode === 'none' && missing.length) return false
    if (current.absent.mode === 'any' && !missing.length) return false
    if (current.absent.mode === 'subject' && current.absent.subjectPid) {
      const subject = subjects.value.find(
        (item) => item.public_id === current.absent.subjectPid,
      )
      if (subject && row.scores[subject.name] != null) return false
    }
  }

  if (current.subjectScore.enabled) {
    for (const item of current.subjectScore.items) {
      if (!item.subjectPid || !hasRange(item)) continue
      const subject = subjects.value.find(
        (entry) => entry.public_id === item.subjectPid,
      )
      if (!subject) continue
      const value = row.scores[subject.name]
      if (value == null || !inRange(Number(value), item)) return false
    }
  }

  return true
}

function openFilters() {
  draftFilters.value = cloneFilters(filters.value)
  const availableRanks = rankFields.value
  if (
    availableRanks.length &&
    !availableRanks.some((field) => field.key === draftFilters.value.rank.field)
  ) {
    draftFilters.value.rank.field = availableRanks[0].key
  }
  filterDialogVisible.value = true
}

function applyFilters() {
  filters.value = cloneFilters(draftFilters.value)
  page.value = 1
  filterDialogVisible.value = false
}

function clearDraftFilters() {
  draftFilters.value = makeFilters()
}

watch(searchTerm, () => {
  page.value = 1
})

function canViewTotal(examSubjects: ExamSubject[]) {
  const allowed = allowedSubjectIds.value
  return auth.can('view_total') && examSubjects.length > 0 &&
    (!allowed || examSubjects.every((subject) => allowed.has(subject.public_id)))
}

function sumScores(student: Student, examSubjects: ExamSubject[]) {
  if (student.total_score !== undefined) return student.total_score == null ? null : Number(student.total_score)
  const values = examSubjects.map((subject) => student.scores[subject.name])
  if (values.some((value) => value == null)) return null
  return values.reduce<number>((sum, value) => sum + Number(value), 0)
}

async function loadRanks(
  examPid: string,
  classPid: string | undefined,
  students: ScoreRow[],
  signal: AbortSignal,
) {
  const fields = rankFields.value
  if (!fields.length || !students.length) return false

  const items = subjects.value.map((subject) => subject.public_id)
  if (canViewTotalForExam.value) items.unshift(TOTAL)
  const byStudent = new Map(students.map((student) => [student.public_id, student]))
  const rankClassPid = canRankClass.value ? classPid : undefined
  let failed = false
  // 分批请求，避免多科考试同时占满后端连接。
  for (let start = 0; start < items.length; start += RANK_BATCH_SIZE) {
    const batch = await Promise.allSettled(
      items.slice(start, start + RANK_BATCH_SIZE).map(async (item) => {
        const { data } = await examApi.rankings(examPid, {
          classPid: rankClassPid,
          subjectPid: item === TOTAL ? undefined : item,
          signal,
        })
        return { item, data }
      }),
    )
    if (signal.aborted) return false
    for (const result of batch) {
      if (result.status === 'rejected') {
        failed = true
        continue
      }
      const { item, data } = result.value
      for (const entry of data) {
        const student = byStudent.get(entry.student_public_id)
        if (!student) continue
        for (const field of fields) {
          const key = `${item}:${field.key}`
          const rank = entry[field.key]
          if (rank != null) student.ranks[key] = rank
          student.tied![key] = entry.tied_count
        }
      }
    }
  }
  return failed
}

watch([() => props.examPid, () => props.scopeType], () => {
  sort.value = null
  filters.value = makeFilters()
  draftFilters.value = makeFilters()
  filterDialogVisible.value = false
  if (comparePid.value === props.examPid) comparePid.value = ''
})

watch(comparePid, () => {
  sort.value = null
  page.value = 1
})

watch(
  [() => props.examPid, reportClassPid, reload],
  async ([examPid, classPid], _, onCleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    page.value = 1
    loadError.value = ''
    rows.value = []
    examSubjects.value = []
    subjectsComplete.value = false
    loading.value = !!examPid && classPid !== ''
    if (!loading.value) return

    try {
      const [{ data: detail }, { data: students }] = await Promise.all([
        examApi.detail(examPid, signal),
        examApi.students(examPid, classPid, signal),
      ])
      if (signal.aborted) return
      examSubjects.value = detail.subjects
      subjectsComplete.value = detail.subjects_complete ?? !!auth.user?.scope.all_subjects
      visibleSubjects.value = subjects.value.map((subject) => subject.public_id)
      const scoreRows: ScoreRow[] = students.map((student) => {
        const total = canViewTotalForExam.value ? sumScores(student, detail.subjects) : null
        const hasScores = student.has_score ?? detail.subjects.some((subject) => student.scores[subject.name] != null)
        return {
          ...student,
          total,
          totalText: total != null ? total.toFixed(1) : hasScores ? '部分缺考' : '缺考',
          ranks: {},
          tied: {},
        }
      })
      // 先展示成绩明细，再异步补排名，避免多科排名请求期间表格空白。
      rows.value = scoreRows
      loading.value = false
      const rankLoadFailed = await loadRanks(examPid, classPid, scoreRows, signal)
      if (signal.aborted) return
      rows.value = [...scoreRows]
      if (rankLoadFailed) loadError.value = '部分排名加载失败。'
    } catch {
      if (!signal.aborted) loadError.value = '成绩明细加载失败。'
    } finally {
      if (!signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)

async function exportExcel(item?: string) {
  const isClass = props.scopeType === 'class'
  const params = item === undefined
    ? { kind: 'full', scope: isClass ? 'classes' : 'grade' }
    : {
        kind: isClass ? 'class_rank' : 'grade_rank',
        subject_pid: item === TOTAL ? undefined : item,
        class_pid: isClass ? props.classPid : undefined,
      }
  const exam = currentExam.value
  const scopeLabel = isClass ? '班级' : '年级'
  const title = item === undefined ? `${scopeLabel}_完整成绩表` : `${scopeLabel}排名`
  exporting.value = true
  try {
    const { data } = await examApi.exportFile(props.examPid, params)
    downloadBlob(data, `${exam?.name || '考试'}_${title}.xlsx`)
    ElMessage.success('导出成功')
  } finally {
    exporting.value = false
  }
}
</script>

<style scoped>
.filter-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.filter-block {
  padding-bottom: 12px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.filter-block:last-child {
  padding-bottom: 0;
  border-bottom: none;
}

.filter-config {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin: 10px 0 0 24px;
}

.subject-range-config {
  flex-direction: column;
  align-items: stretch;
}

.subject-range-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.subject-range-name {
  width: 64px;
  font-weight: 600;
}

.subject-range-tip {
  margin: 0;
}

@media (max-width: 640px) {
  .filter-config {
    margin-left: 0;
  }
}
</style>
