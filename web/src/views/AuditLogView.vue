<template>
  <div class="page">
    <div class="page-header">
      <h2 class="page-title">审计日志</h2>
    </div>
    <el-card>
      <el-form :inline="true" @submit.prevent="search">
        <el-form-item label="操作者">
          <el-input v-model="actor" placeholder="完整用户名" clearable />
        </el-form-item>
        <el-form-item label="操作">
          <el-input v-model="action" placeholder="例如 score.update" clearable />
        </el-form-item>
        <el-form-item label="日期">
          <el-date-picker
            v-model="period"
            type="daterange"
            value-format="YYYY-MM-DD"
            start-placeholder="开始日期"
            end-placeholder="结束日期"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" native-type="submit">查询</el-button>
          <el-button @click="reset">重置</el-button>
        </el-form-item>
      </el-form>

      <el-table v-loading="loading" :data="entries" row-key="id" :empty-text="emptyText">
        <el-table-column label="时间" width="178">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="actor" label="操作者" min-width="120" show-overflow-tooltip />
        <el-table-column prop="action" label="操作" min-width="170" show-overflow-tooltip />
        <el-table-column prop="table_name" label="数据表" min-width="100" />
        <el-table-column prop="record_id" label="记录 ID" min-width="110" show-overflow-tooltip />
        <el-table-column label="查看" width="80">
          <template #default="{ row }">
            <el-button link type="primary" @click="showDetails(row)">详情</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination
        v-model:current-page="page"
        :page-size="PAGE_SIZE"
        :total="total"
        layout="total, prev, pager, next"
        class="audit-pagination"
        background
      />
    </el-card>

    <el-dialog v-model="detailsOpen" title="审计详情" width="min(720px, 92vw)">
      <template v-if="selected">
        <p>{{ selected.action }} · {{ selected.actor }} · {{ formatTime(selected.created_at) }}</p>
        <p v-if="selected.record_id">记录 ID：{{ selected.record_id }}</p>
        <h4>变更前</h4>
        <pre>{{ formatPayload(selected.old_value) }}</pre>
        <h4>变更后</h4>
        <pre>{{ formatPayload(selected.new_value) }}</pre>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { auditApi } from '../api'
import type { AuditLog } from '../types'

const PAGE_SIZE = 50
const page = ref(1)
const total = ref(0)
const actor = ref('')
const action = ref('')
const period = ref<[string, string] | null>(null)
const filters = ref<Record<string, string | undefined>>({})
const loading = ref(false)
const entries = ref<AuditLog[]>([])
const emptyText = ref('暂无审计日志')
const selected = ref<AuditLog | null>(null)
const detailsOpen = ref(false)

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

function formatTime(value: string) {
  return timeFormat.format(new Date(value))
}

function formatPayload(value: AuditLog['new_value']) {
  return value === null ? '—' : JSON.stringify(value, null, 2)
}

function showDetails(entry: AuditLog) {
  selected.value = entry
  detailsOpen.value = true
}

function search() {
  filters.value = {
    actor: actor.value.trim() || undefined,
    action: action.value.trim() || undefined,
    date_from: period.value?.[0],
    date_to: period.value?.[1],
  }
  page.value = 1
}

function reset() {
  actor.value = ''
  action.value = ''
  period.value = null
  search()
}

watch([page, filters], async ([currentPage, currentFilters], _previous, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  loading.value = true
  emptyText.value = '暂无审计日志'
  try {
    const { data } = await auditApi.list({
      ...currentFilters,
      limit: PAGE_SIZE,
      offset: (currentPage - 1) * PAGE_SIZE,
    }, controller.signal)
    if (!controller.signal.aborted) {
      entries.value = data.items
      total.value = data.total
    }
  } catch {
    if (!controller.signal.aborted) {
      entries.value = []
      emptyText.value = '加载失败，请重试'
    }
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })
</script>

<style scoped>
.audit-pagination {
  justify-content: flex-end;
  flex-wrap: wrap;
  margin-top: 16px;
}

pre {
  padding: 12px;
  max-height: 35vh;
  overflow: auto;
  background: var(--el-fill-color-light);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
