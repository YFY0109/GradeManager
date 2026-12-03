<template>
  <div v-loading="loadingCurrent || loadingReference" class="comparison-panel">
    <el-alert v-if="loadError" type="error" :closable="false" title="对比考试的成绩加载失败。">
      <el-button link type="primary" @click="reload += 1">重试</el-button>
    </el-alert>
    <template v-else-if="item">
      <div class="toolbar">
        <el-select
          v-if="options.items.length > 1"
          v-model="itemId"
          aria-label="对比项目"
          placeholder="选择对比项目"
          style="width: 180px"
        >
          <el-option
            v-for="option in options.items"
            :key="option.id"
            :label="option.label"
            :value="option.id"
          />
        </el-select>
        <strong v-else>{{ item.label }}</strong>
        <span class="muted">本次：{{ currentName }} · 对比：{{ referenceExam.name }}</span>
      </div>
      <p v-if="!options.sameSubjects || !item.comparePoints" class="muted comparison-note">
        <template v-if="!options.sameSubjects">两场考试科目不同，仅对比共同科目。 </template>
        <template v-if="!item.comparePoints">
          科目满分不同，按满分换算得分率。<template v-if="item.currentSubjects.length > 1">合计按各科得分率等权计算。</template>
        </template>
      </p>
      <p v-if="item.currentSubjects.length > 1" class="muted comparison-note">
        纳入科目：{{ item.currentSubjects.map((subject) => subject.name).join('、') }}
      </p>
      <p v-if="defaultRankField" class="muted comparison-note">
        两场考试按相同科目分别排名，缺考不参与。默认按{{ defaultRankField.label }}变化排序，上升较多的在前。
      </p>
      <p class="muted comparison-note">分差和得分率差按本次减对比计算，缺考时显示「—」。</p>
      <p v-if="rankError" class="muted comparison-note" role="status">
        对比名次加载失败。<el-button link type="primary" @click="reloadRanks += 1">重试</el-button>
      </p>

      <div v-if="summary" class="comparison-summary">
        <strong>{{ summary.label }}</strong>
        <span>可比 {{ summary.comparable }} 人</span>
        <span class="up">进步 {{ summary.improved }}</span>
        <span class="down">退步 {{ summary.declined }}</span>
        <span>持平 {{ summary.flat }}</span>
        <span v-if="summary.average != null">
          平均变化 {{ formatChange(summary.average) }}{{ summary.unit }}
        </span>
        <span v-if="summary.best && summary.best.change > 0">
          最大进步 {{ summary.best.name }} {{ formatChange(summary.best.change) }}{{ summary.unit }}
        </span>
        <span v-if="summary.worst && summary.worst.change < 0">
          最大退步 {{ summary.worst.name }} {{ formatChange(summary.worst.change) }}{{ summary.unit }}
        </span>
      </div>

      <el-table
        :key="item.id"
        v-loading="loadingRanks"
        :data="pagedRows"
        :default-sort="defaultSort"
        row-key="public_id"
        border
        stripe
        :height="isMobile ? 'calc(100dvh - 340px)' : 'calc(100vh - 370px)'"
        :empty-text="searching ? '未找到匹配的学生' : '暂无学生数据'"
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
          v-if="!classPid"
          prop="class"
          label="班级"
          :width="isMobile ? 70 : 80"
          :fixed="!isMobile"
        />
        <el-table-column
          v-for="rank in item.rankItem ? rankFields : []"
          :key="rank.key"
          :prop="rank.key"
          :label="`${rank.label}（对比 → 本次）`"
          sortable="custom"
          min-width="175"
        >
          <template #default="{ row }">
            <span :class="changeColor(row.ranks[rank.key]?.change ?? null)">{{ formatRank(row.ranks[rank.key]) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="对比成绩 / 满分" width="140">
          <template #default="{ row }">{{ formatScore(row.reference) }}</template>
        </el-table-column>
        <el-table-column label="本次成绩 / 满分" width="140">
          <template #default="{ row }">{{ formatScore(row.current) }}</template>
        </el-table-column>
        <el-table-column v-if="item.comparePoints" prop="pointsChange" label="分差" sortable="custom" width="95">
          <template #default="{ row }">
            <span :class="changeColor(row.pointsChange)">{{ formatChange(row.pointsChange) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="得分率（对比 → 本次）" width="175">
          <template #default="{ row }">{{ formatRate(row.reference.rate) }} → {{ formatRate(row.current.rate) }}</template>
        </el-table-column>
        <el-table-column prop="rateChange" label="得分率差（百分点）" sortable="custom" width="175">
          <template #default="{ row }">
            <span :class="changeColor(row.rateChange)">{{ formatChange(row.rateChange) }}</span>
          </template>
        </el-table-column>
      </el-table>

      <TablePager
        :page="page"
        :page-size="pageSize"
        :total="rows.length"
        @update:page="page = $event"
        @update:page-size="pageSize = $event"
      />
    </template>
    <el-empty v-else-if="!loadingReference && !loadingCurrent" description="两场考试没有可对比的科目或总分" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { examApi } from '../../api'
import TablePager from '../../components/TablePager.vue'
import type { ComparisonRankRow, Exam, ExamSubject, Student } from '../../types'
import { COMMON_RANK_ITEM, comparisonOptions, comparisonScore, TOTAL_RANK_ITEM } from './scoreComparison'
import type { RankedStudent, RankField } from './scoreComparison'

type Score = ReturnType<typeof comparisonScore>
interface RankComparison {
  reference: number | null
  current: number | null
  change: number | null
}
interface RankResults {
  current?: Map<string, ComparisonRankRow>
  reference: Map<string, ComparisonRankRow>
}
type RankKey = RankField['key']
type SortField = 'pointsChange' | 'rateChange' | RankKey
type SortOrder = 'ascending' | 'descending'

const props = defineProps<{
  examPid: string
  currentName: string
  referenceExam: Exam
  classPid?: string
  currentSubjects: ExamSubject[]
  visibleSubjects: ExamSubject[]
  canViewTotal: boolean
  rankFields: RankField[]
  rows: RankedStudent[]
  loadingCurrent: boolean
  searching: boolean
}>()

const isMobile = ref(window.innerWidth < 768)

function handleResize() {
  isMobile.value = window.innerWidth < 768
}

onMounted(() => window.addEventListener('resize', handleResize))
onBeforeUnmount(() => window.removeEventListener('resize', handleResize))

const reference = shallowRef<{ subjects: ExamSubject[]; complete: boolean; students: Map<string, Student> } | null>(null)
const rankResults = shallowRef<RankResults | null>(null)
const loadingReference = ref(false)
const loadingRanks = ref(false)
const loadError = ref(false)
const rankError = ref(false)
const reload = ref(0)
const reloadRanks = ref(0)
const itemId = ref('')
const sort = ref<{ prop: SortField; order: SortOrder | null } | null>(null)
const page = ref(1)
const pageSize = defineModel<number>('pageSize', { required: true })

const options = computed(() => comparisonOptions(
  props.currentSubjects,
  reference.value?.subjects ?? [],
  props.visibleSubjects,
  props.canViewTotal,
  reference.value?.complete ?? false,
))
const item = computed(() => options.value.items.find((option) => option.id === itemId.value))
const rankItem = computed(() => props.rankFields.length ? item.value?.rankItem : undefined)
const rankClassPid = computed(() =>
  rankItem.value === COMMON_RANK_ITEM || props.rankFields.some((rank) => rank.key === 'class_rank')
    ? props.classPid
    : undefined,
)
const defaultRankField = computed(() => rankItem.value
  ? props.rankFields.find((rank) => rank.key === 'class_rank') ?? props.rankFields[0]
  : undefined,
)
const defaultSort = computed(() => defaultRankField.value
  ? { prop: defaultRankField.value.key, order: 'descending' as const }
  : undefined,
)

const allRows = computed(() => {
  const metric = item.value
  const other = reference.value
  if (!metric || !other) return []

  const equalWeight = !metric.comparePoints && metric.currentSubjects.length > 1
  const rows = props.rows.map((student) => {
    const examTotal = metric.rankItem === TOTAL_RANK_ITEM
    const current = comparisonScore(student, metric.currentSubjects, equalWeight, examTotal)
    const referenceScore = comparisonScore(other.students.get(student.public_id), metric.referenceSubjects, equalWeight, examTotal)
    const ranks: Partial<Record<RankKey, RankComparison>> = {}
    if (metric.rankItem) {
      const previousRanks = rankResults.value?.reference.get(student.public_id)
      const currentRanks = rankResults.value?.current?.get(student.public_id)
      for (const { key } of props.rankFields) {
        const position = metric.rankItem === COMMON_RANK_ITEM
          ? currentRanks?.[key]
          : student.ranks[`${metric.rankItem}:${key}`]
        const currentRank = current.score == null ? null : position ?? null
        const referenceRank = referenceScore.score == null ? null : previousRanks?.[key] ?? null
        ranks[key] = { reference: referenceRank, current: currentRank, change: difference(referenceRank, currentRank) }
      }
    }
    return {
      ...student,
      current,
      reference: referenceScore,
      pointsChange: metric.comparePoints ? difference(current.score, referenceScore.score) : null,
      rateChange: difference(current.rate, referenceScore.rate),
      ranks,
    }
  })

  const order = sort.value ?? defaultSort.value
  if (order?.order) {
    const value = (row: (typeof rows)[number]) => order.prop === 'pointsChange' || order.prop === 'rateChange'
      ? row[order.prop]
      : row.ranks[order.prop]?.change ?? null
    rows.sort((a, b) => {
      const first = value(a)
      const second = value(b)
      if (first === second) return 0
      if (first == null) return 1
      if (second == null) return -1
      return order.order === 'ascending' ? first - second : second - first
    })
  }
  return rows
})

const pagedRows = computed(() => {
  const rows = allRows.value
  const start = (page.value - 1) * pageSize.value
  return pageSize.value === 0 ? rows : rows.slice(start, start + pageSize.value)
})

const summary = computed(() => {
  const metric = item.value
  const rank = defaultRankField.value
  if (!metric || (rank && (!rankResults.value || props.loadingCurrent))) return null

  const measure = metric.comparePoints ? '分差' : '得分率差'
  let improved = 0
  let declined = 0
  let flat = 0
  let total = 0
  let counted = 0
  let best: { name: string; change: number } | null = null
  let worst: { name: string; change: number } | null = null
  for (const row of allRows.value) {
    const value = rank ? row.ranks[rank.key]?.change : metric.comparePoints ? row.pointsChange : row.rateChange
    if (value == null) continue
    counted += 1
    total += value
    if (value > 0) improved += 1
    else if (value < 0) declined += 1
    else flat += 1
    if (!best || value > best.change) best = { name: row.name, change: value }
    if (!worst || value < worst.change) worst = { name: row.name, change: value }
  }
  return {
    label: rank ? `按${rank.label}变化` : `按${measure}`,
    comparable: counted,
    improved,
    declined,
    flat,
    average: counted ? total / counted : null,
    best,
    worst,
    unit: rank ? '名' : metric.comparePoints ? '分' : '个百分点',
  }
})

const numberFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })

function difference(a: number | null, b: number | null) {
  return a == null || b == null ? null : Math.round((a - b) * 100) / 100
}

function formatScore({ score, fullScore }: Score) {
  if (score == null) return '—'
  const points = numberFormat.format(score)
  return fullScore == null ? points : `${points} / ${numberFormat.format(fullScore)}`
}

function formatRate(rate: number | null) {
  return rate == null ? '—' : `${rate.toFixed(2)}%`
}

function formatChange(change: number | null) {
  return change == null ? '—' : `${change > 0 ? '+' : ''}${numberFormat.format(change || 0)}`
}

function changeColor(change: number | null) {
  if (!change) return ''
  return change > 0 ? 'delta-up' : 'delta-down'
}

function formatRank(rank?: RankComparison) {
  if (!rank || (rank.reference == null && rank.current == null)) return '—'
  const position = `${rank.reference ?? '—'} → ${rank.current ?? '—'}`
  if (rank.change == null) return position
  if (rank.change === 0) return `${position}（持平）`
  return `${position}（${rank.change > 0 ? '升' : '降'} ${Math.abs(rank.change)} 名）`
}

function changeSort({ prop, order }: { prop: SortField; order: SortOrder | null }) {
  sort.value = { prop, order }
  page.value = 1
}

watch(() => options.value.items, (items) => {
  if (!items.some((option) => option.id === itemId.value)) itemId.value = items[0]?.id ?? ''
})
watch(itemId, () => {
  sort.value = null
})
watch([() => props.rows, itemId], () => {
  page.value = 1
})

watch(
  [() => props.referenceExam.public_id, () => props.classPid, reload],
  async ([examPid, classPid], _, onCleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    reference.value = null
    loadingReference.value = true
    loadError.value = false
    try {
      const [{ data: detail }, { data: students }] = await Promise.all([
        examApi.detail(examPid, signal),
        examApi.students(examPid, classPid, signal),
      ])
      if (signal.aborted) return
      reference.value = {
        subjects: detail.subjects,
        complete: detail.subjects_complete ?? true,
        students: new Map(students.map((student) => [student.public_id, student])),
      }
    } catch {
      if (!signal.aborted) loadError.value = true
    } finally {
      if (!signal.aborted) loadingReference.value = false
    }
  },
  { immediate: true },
)

watch(
  [() => props.examPid, () => props.referenceExam.public_id, rankItem, rankClassPid, reloadRanks],
  async ([examPid, referenceExamPid, selected, classPid], _, onCleanup) => {
    rankResults.value = null
    rankError.value = false
    loadingRanks.value = !!selected
    if (!selected) return

    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    try {
      if (selected === COMMON_RANK_ITEM) {
        const { data } = await examApi.comparisonRanks(examPid, referenceExamPid, classPid, signal)
        if (!signal.aborted) {
          rankResults.value = {
            current: new Map(data.current.map((row) => [row.student_public_id, row])),
            reference: new Map(data.reference.map((row) => [row.student_public_id, row])),
          }
        }
      } else {
        const { data } = await examApi.rankings(referenceExamPid, {
          classPid,
          subjectPid: selected === TOTAL_RANK_ITEM ? undefined : selected,
          signal,
        })
        if (!signal.aborted) {
          rankResults.value = { reference: new Map(data.map((row) => [row.student_public_id, row])) }
        }
      }
    } catch {
      if (!signal.aborted) rankError.value = true
    } finally {
      if (!signal.aborted) loadingRanks.value = false
    }
  },
)
</script>

<style scoped>
.comparison-panel {
  min-height: 120px;
}

.comparison-note {
  margin: 0 0 8px;
}

.delta-up {
  color: #67c23a;
  font-weight: 600;
}

.delta-down {
  color: #f56c6c;
  font-weight: 600;
}

.comparison-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 20px;
  padding: 8px 12px;
  margin-bottom: 8px;
  background: #f5f7fa;
  border-radius: 4px;
  font-size: 13px;
}

.comparison-summary .up {
  color: #67c23a;
  font-weight: 600;
}

.comparison-summary .down {
  color: #f56c6c;
  font-weight: 600;
}
</style>
