<template>
  <div class="page">
    <div class="page-header">
      <div>
        <el-button v-if="selectedExam" link :disabled="saving" @click="returnToList">
          ← 返回考试列表
        </el-button>
        <h2 class="page-title">{{ selectedExam ? `${selectedExam.name} · 成绩录入` : '成绩录入' }}</h2>
      </div>
      <div v-if="selectedExam" class="header-actions">
        <el-button
          :loading="loading"
          :disabled="busy"
          @click="refreshScores"
        >
          刷新
        </el-button>
        <el-button
          v-if="canEnter"
          type="primary"
          :loading="saving"
          :disabled="busy || dirtyCount === 0"
          @click="save"
        >
          保存{{ dirtyCount ? `（${dirtyCount} 项）` : '' }}
        </el-button>
      </div>
      <el-button v-else-if="canManageExams" type="primary" :disabled="loadingExams" @click="openExamForm(null)">
        新增考试
      </el-button>
    </div>

    <div v-if="!selectedExam" v-loading="loadingExams" class="exam-list">
      <div v-if="exams.length" class="exam-grid">
        <el-card v-for="exam in exams" :key="exam.public_id" shadow="hover">
          <div class="exam-card-heading">
            <h3>{{ exam.name }}</h3>
            <el-tag size="small">{{ examTypeLabel(exam.exam_type) }}</el-tag>
          </div>
          <p class="muted exam-date">{{ exam.exam_date || '未设置日期' }}</p>
          <div class="header-actions">
            <el-button v-if="canManageExams" size="small" @click="openExamForm(exam)">编辑信息</el-button>
            <el-button v-if="canEnter" size="small" type="primary" @click="openExam(exam.public_id)">
              录入成绩
            </el-button>
          </div>
        </el-card>
      </div>
      <el-empty v-else-if="!loadingExams" :description="listFailed ? '考试列表加载失败' : '暂无考试'">
        <el-button v-if="listFailed" @click="loadExams">重试</el-button>
      </el-empty>
    </div>

    <template v-else>
      <div class="toolbar">
        <el-select
          :model-value="classPid"
          placeholder="选择班级"
          style="width: 160px"
          :disabled="busy"
          @change="selectClass"
        >
          <el-option
            v-for="cls in classes"
            :key="cls.public_id"
            :label="cls.name"
            :value="cls.public_id"
          />
        </el-select>
        <span v-if="canEnter" class="muted">留空表示缺考；Tab 切换单元格</span>
        <span v-else class="muted">当前账号对该范围只读</span>
      </div>

      <el-table
        v-loading="loading"
        :data="rows"
        border
        stripe
        :height="isMobile ? 'calc(100dvh - 300px)' : 'calc(100vh - 250px)'"
        empty-text="暂无学生数据"
      >
        <el-table-column
          prop="student_no"
          label="考号"
          :width="isMobile ? 90 : 110"
          :fixed="!isMobile"
        />
        <el-table-column prop="name" label="姓名" :width="isMobile ? 80 : 100" fixed />
        <el-table-column
          v-for="sub in subjects"
          :key="sub.public_id"
          :label="`${sub.name}（${sub.full_score}）`"
          min-width="120"
        >
          <template #default="{ row }">
            <el-input
              v-if="canEnter"
              :model-value="cellValue(row, sub)"
              :disabled="busy"
              size="small"
              inputmode="decimal"
              placeholder="缺考"
              @update:model-value="(value: string) => setCell(row, sub, value)"
            />
            <span v-else>{{ row.scores[sub.name] ?? '—' }}</span>
          </template>
        </el-table-column>
      </el-table>
    </template>

    <ExamFormDialog
      v-if="canManageExams"
      v-model="examDialogVisible"
      :exam="editingExam"
      @created="selectCreatedExam"
      @updated="updateExamInfo"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { examApi, metaApi } from '../api'
import ExamFormDialog from '../components/ExamFormDialog.vue'
import { useIsMobile } from '../composables/useIsMobile'
import { examTypeLabel } from '../examTypes'
import { useAuthStore } from '../stores/auth'
import type { ClassItem, ExamDetail, ExamInfo, ExamSubject, Student } from '../types'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const isMobile = useIsMobile()
const canEnter = computed(() => auth.can('enter_scores'))
const canManageExams = computed(() => auth.can('create_exam'))

const exams = ref<ExamInfo[]>([])
const classes = ref<ClassItem[]>([])
const classesLoaded = ref(false)
const loadedExam = ref<ExamDetail | null>(null)
const rows = ref<Student[]>([])
const selectedExam = computed(() => exams.value.find((exam) => exam.public_id === route.query.exam))
const examPid = computed(() => selectedExam.value?.public_id)
const classPid = ref('')
const loadingExams = ref(true)
const listFailed = ref(false)
const loading = ref(false)
const saving = ref(false)
const busy = computed(() => loading.value || saving.value)
const examDialogVisible = ref(false)
const editingExam = ref<ExamInfo | null>(null)
let scoreRequest: AbortController | null = null

const subjects = computed(() => {
  const exam = loadedExam.value
  if (!exam || exam.public_id !== examPid.value) return []
  const scope = auth.user?.scope
  if (scope?.all_subjects) return exam.subjects
  const allowed = new Set(scope?.subject_public_ids ?? [])
  return exam.subjects.filter((subject) => allowed.has(subject.public_id))
})

const edits = reactive<Record<string, string>>({})
const originals = ref<Record<string, number | null>>({})

function cellKey(studentPid: string, subjectPid: string) {
  return `${studentPid}:${subjectPid}`
}

function cellValue(row: Student, sub: ExamSubject): string {
  const key = cellKey(row.public_id, sub.public_id)
  if (key in edits) return edits[key]
  const value = row.scores[sub.name]
  return value == null ? '' : String(value)
}

function setCell(row: Student, sub: ExamSubject, value: string) {
  edits[cellKey(row.public_id, sub.public_id)] = value
}

/** 返回 null=缺考，undefined=非法输入 */
function parseScore(raw: string): number | null | undefined {
  const text = raw.trim()
  if (text === '') return null
  const value = Number(text)
  if (!Number.isFinite(value) || value < 0) return undefined
  return value
}

const dirtyCount = computed(() => {
  let count = 0
  for (const [key, raw] of Object.entries(edits)) {
    const parsed = parseScore(raw)
    if (parsed === undefined) continue
    const original = originals.value[key] ?? null
    if (parsed !== original) count += 1
  }
  return count
})

async function confirmDiscard() {
  if (saving.value) {
    ElMessage.info('正在保存成绩，请稍候')
    return false
  }
  const hasUnsavedScores = Object.entries(edits).some(
    ([key, raw]) => parseScore(raw) !== (originals.value[key] ?? null),
  )
  if (!hasUnsavedScores) return true
  try {
    await ElMessageBox.confirm('继续后将丢失未保存的成绩。', '未保存的成绩', {
      type: 'warning', confirmButtonText: '放弃修改', cancelButtonText: '继续录入',
    })
    return true
  } catch {
    return false
  }
}

onBeforeRouteUpdate((to) => to.query.exam === route.query.exam || confirmDiscard())
onBeforeRouteLeave(() => !auth.isLoggedIn || confirmDiscard())

function openExam(pid: string) {
  return router.push({ name: 'scores', query: { exam: pid } })
}

function returnToList() {
  return router.push({ name: 'scores' })
}

function openExamForm(exam: ExamInfo | null) {
  editingExam.value = exam
  examDialogVisible.value = true
}

function selectCreatedExam(exam: ExamInfo) {
  exams.value.unshift(exam)
  return openExam(exam.public_id)
}

function updateExamInfo(updated: ExamInfo) {
  exams.value = exams.value.map((exam) => exam.public_id === updated.public_id ? updated : exam)
}

async function selectClass(pid: string) {
  const currentExam = examPid.value
  if (pid === classPid.value || busy.value) return
  if (!(await confirmDiscard()) || examPid.value !== currentExam) return
  classPid.value = pid
  setRows([])
  await loadStudents()
}

async function refreshScores() {
  if (await confirmDiscard()) await loadStudents()
}

function setRows(students: Student[]) {
  rows.value = students
  for (const key of Object.keys(edits)) delete edits[key]
  const map: Record<string, number | null> = {}
  for (const student of students) {
    for (const sub of subjects.value) {
      const value = student.scores[sub.name]
      map[cellKey(student.public_id, sub.public_id)] =
        value == null ? null : Number(value)
    }
  }
  originals.value = map
}

async function loadStudents() {
  const pid = examPid.value
  if (!pid) return
  scoreRequest?.abort()
  const request = new AbortController()
  scoreRequest = request
  const { signal } = request
  loading.value = true
  try {
    if (!classesLoaded.value) {
      const { data } = await metaApi.classes(signal)
      if (signal.aborted) return
      classes.value = data
      classesLoaded.value = true
      classPid.value = data[0]?.public_id || ''
    }
    if (loadedExam.value?.public_id !== pid) {
      const { data } = await examApi.detail(pid, signal)
      if (signal.aborted) return
      loadedExam.value = data
    }
    if (!classPid.value) return
    const { data } = await examApi.students(pid, classPid.value, signal)
    if (!signal.aborted) setRows(data)
  } catch {
    // API 客户端已提示错误，可用「刷新」重试。
  } finally {
    if (scoreRequest === request) {
      scoreRequest = null
      loading.value = false
    }
  }
}

async function save() {
  const pid = examPid.value
  if (!pid || busy.value) return
  const items: {
    student_public_id: string
    subject_public_id: string
    score: number | null
  }[] = []
  for (const [key, raw] of Object.entries(edits)) {
    const parsed = parseScore(raw)
    if (parsed === undefined) {
      ElMessage.error(`存在非法分数：${raw}`)
      return
    }
    const original = originals.value[key] ?? null
    if (parsed === original) continue
    const [studentPid, subjectPid] = key.split(':')
    items.push({
      student_public_id: studentPid,
      subject_public_id: subjectPid,
      score: parsed,
    })
  }
  if (!items.length) {
    ElMessage.info('没有需要保存的修改')
    return
  }
  saving.value = true
  try {
    const { data } = await examApi.saveScores(pid, items)
    ElMessage.success(`已保存 ${data.saved} 项，实际变更 ${data.changed} 项`)
    if (pid === examPid.value) await loadStudents()
  } catch {
    // 请求错误已由 API 客户端提示；保留未保存的修改。
  } finally {
    saving.value = false
  }
}

async function loadExams() {
  loadingExams.value = true
  listFailed.value = false
  try {
    const { data } = await examApi.list()
    exams.value = data
  } catch {
    listFailed.value = true
  } finally {
    loadingExams.value = false
  }
}

watch(
  examPid,
  (pid) => {
    scoreRequest?.abort()
    scoreRequest = null
    loading.value = false
    loadedExam.value = null
    setRows([])
    if (pid) void loadStudents()
  },
  { flush: 'sync' },
)

onMounted(loadExams)
onBeforeUnmount(() => scoreRequest?.abort())
</script>

<style scoped>
.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.header-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.exam-list {
  min-height: 150px;
}

.exam-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr));
  gap: 16px;
}

.exam-card-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.exam-card-heading h3 {
  margin: 0;
  font-size: 16px;
  overflow-wrap: anywhere;
}

.exam-card-heading :deep(.el-tag) {
  flex-shrink: 0;
}

.exam-date {
  margin: 8px 0 12px;
}
</style>
