<template>
  <el-dialog
    v-model="visible"
    :title="exam ? '编辑考试信息' : '新增考试'"
    width="min(480px, 92vw)"
    :close-on-click-modal="false"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @open="resetForm"
  >
    <el-form
      id="exam-form"
      label-width="96px"
      :disabled="saving"
      @submit.prevent="submit"
    >
      <el-form-item label="考试名称" required>
        <el-input v-model="form.name" placeholder="请输入考试名称" />
      </el-form-item>
      <el-form-item v-if="!exam" label="考试类型" required>
        <el-select v-model="form.exam_type" @change="changeType">
          <el-option
            v-for="type in examTypes"
            :key="type.value"
            :label="type.label"
            :value="type.value"
          />
        </el-select>
      </el-form-item>
      <el-form-item v-else label="考试类型">
        {{ examTypeLabel(exam.exam_type) }}
      </el-form-item>
      <el-form-item v-if="exam" label="发布状态">
        <el-switch v-model="published" active-text="已发布" inactive-text="草稿" />
      </el-form-item>
      <el-form-item v-if="!exam && form.exam_type === 'weekly'" label="考试科目" required>
        <el-select
          v-model="form.subject_public_id"
          :loading="loadingSubjects"
          placeholder="选择科目"
        >
          <el-option
            v-for="subject in subjects"
            :key="subject.public_id"
            :label="subject.name"
            :value="subject.public_id"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="考试日期">
        <el-date-picker
          v-model="form.exam_date"
          type="date"
          value-format="YYYY-MM-DD"
          clearable
          placeholder="选填"
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button :disabled="saving" @click="visible = false">取消</el-button>
      <el-button type="primary" native-type="submit" form="exam-form" :loading="saving">
        {{ exam ? '保存' : '创建' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { examApi, metaApi } from '../api'
import { examTypeLabel, examTypes } from '../examTypes'
import type { ExamCreateInput, ExamInfo, Subject } from '../types'

const visible = defineModel<boolean>({ required: true })
const props = defineProps<{ exam: ExamInfo | null }>()
const emit = defineEmits<{ created: [exam: ExamInfo]; updated: [exam: ExamInfo] }>()

const saving = ref(false)
const published = ref(false)
const loadingSubjects = ref(false)
const subjects = ref<Subject[]>([])
const form = reactive<Required<ExamCreateInput>>({
  name: '',
  exam_type: 'monthly',
  exam_date: '',
  subject_public_id: '',
})

function resetForm() {
  published.value = props.exam?.status === 'published'
  form.name = props.exam?.name ?? ''
  form.exam_type = 'monthly'
  form.exam_date = props.exam?.exam_date ?? ''
  form.subject_public_id = ''
}

async function changeType() {
  form.subject_public_id = ''
  if (form.exam_type !== 'weekly' || loadingSubjects.value) return

  subjects.value = []
  loadingSubjects.value = true
  try {
    const { data } = await metaApi.subjects()
    subjects.value = data
  } catch {
    // API 客户端已提示错误，重新选择周考可重试。
  } finally {
    loadingSubjects.value = false
  }
}

async function submit() {
  if (saving.value) return

  const exam = props.exam
  const name = form.name.trim()
  if (!name) {
    ElMessage.warning('请输入考试名称')
    return
  }
  if (!exam && form.exam_type === 'weekly' && !form.subject_public_id) {
    ElMessage.warning('请选择周考科目')
    return
  }

  const examDate = form.exam_date || null
  saving.value = true
  try {
    if (exam) {
      const status = published.value ? 'published' : 'draft'
      const { data } = await examApi.update(exam.public_id, {
        name: form.name === exam.name ? undefined : name,
        exam_date: examDate === exam.exam_date ? undefined : examDate,
        status: status === exam.status ? undefined : status,
      })
      ElMessage.success('考试信息已保存')
      emit('updated', data)
    } else {
      const { data } = await examApi.create({
        name,
        exam_type: form.exam_type,
        exam_date: examDate ?? undefined,
        subject_public_id: form.exam_type === 'weekly' ? form.subject_public_id : undefined,
      })
      ElMessage.success('考试已创建')
      emit('created', { ...data, exam_type: form.exam_type, exam_date: examDate, status: 'draft' })
    }
    visible.value = false
  } catch {
    // API 客户端已提示错误，保留表单以便修改后重试。
  } finally {
    saving.value = false
  }
}
</script>
