<template>
  <div class="page">
    <div class="page-header">
      <h2 class="page-title">审计日志</h2>
    </div>
    <el-card>
      <el-form :inline="true" @submit.prevent="search">
        <el-form-item label="操作者">
          <el-input v-model="actor" placeholder="完整用户名（系统填 auth）" clearable />
        </el-form-item>
        <el-form-item label="操作">
          <el-select v-model="action" class="action-filter" placeholder="选择操作" filterable allow-create default-first-option clearable>
            <el-option v-for="(label, code) in AUDIT_ACTIONS" :key="code" :label="label" :value="code" />
          </el-select>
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

      <el-table v-loading="loading" :data="rows" row-key="id" :empty-text="emptyText">
        <el-table-column label="时间" width="178">
          <template #default="{ row }">{{ formatAuditTime(row.entry.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="actor" label="操作者" min-width="135" show-overflow-tooltip />
        <el-table-column prop="action" label="操作" min-width="145" show-overflow-tooltip />
        <el-table-column prop="summary" label="摘要" min-width="310" show-overflow-tooltip />
        <el-table-column label="查看" width="80">
          <template #default="{ row }">
            <el-button link type="primary" @click="showDetails(row.entry)">详情</el-button>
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

    <el-dialog v-model="detailsOpen" title="审计详情" width="min(760px, 92vw)" destroy-on-close>
      <template v-if="selected && detail">
        <el-descriptions :column="1" size="small" border>
          <el-descriptions-item label="操作">{{ auditAction(selected) }}</el-descriptions-item>
          <el-descriptions-item label="操作者">{{ auditActor(selected) }}</el-descriptions-item>
          <el-descriptions-item label="时间">{{ formatAuditTime(selected.created_at) }}</el-descriptions-item>
          <el-descriptions-item label="摘要">{{ auditSummary(selected) }}</el-descriptions-item>
        </el-descriptions>
        <p v-if="selected.context" class="audit-note">系统补充的关联名称取自当前资料。</p>
        <el-table v-if="detail.fields.length" :data="detail.fields" class="audit-fields" size="small" border>
          <el-table-column prop="label" label="字段" width="145" />
          <el-table-column v-if="detail.compares" prop="before" label="变更前" min-width="150" />
          <el-table-column prop="after" :label="detail.compares ? '变更后' : '记录值'" min-width="150" />
        </el-table>
        <p v-else class="audit-note">本条没有记录字段明细。</p>
        <details class="raw-audit">
          <summary>原始记录</summary>
          <pre>{{ rawRecord }}</pre>
        </details>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { auditApi } from '../api'
import type { AuditLog } from '../types'
import { AUDIT_ACTIONS, auditAction, auditActor, auditDetails, auditSummary, formatAuditTime } from './auditLog'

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

const rows = computed(() => entries.value.map((entry) => ({
  id: entry.id,
  entry,
  action: auditAction(entry),
  actor: auditActor(entry),
  summary: auditSummary(entry),
})))
const detail = computed(() => selected.value && auditDetails(selected.value))
const rawRecord = computed(() => selected.value ? JSON.stringify(
  Object.fromEntries(Object.entries(selected.value).filter(([key]) => key !== 'context')), null, 2,
) : '')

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
      include_context: true,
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
.action-filter {
  width: 192px;
}

.audit-pagination {
  justify-content: flex-end;
  flex-wrap: wrap;
  margin-top: 16px;
}

.audit-note {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}

.audit-fields,
.raw-audit {
  margin-top: 12px;
}

.audit-fields :deep(.cell) {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.raw-audit summary {
  cursor: pointer;
}

pre {
  padding: 12px;
  max-height: 35vh;
  overflow: auto;
  background: var(--el-fill-color-light);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

@media (max-width: 768px) {
  :deep(.el-form--inline) {
    display: flex;
    flex-direction: column;
    align-items: stretch;
  }

  :deep(.el-form--inline .el-form-item) {
    display: flex;
    margin-right: 0;
  }

  :deep(.el-form--inline .el-form-item__content) {
    flex: 1;
    min-width: 0;
  }

  :deep(.el-date-editor) {
    width: 100% !important;
  }

  .action-filter {
    width: 100% !important;
  }

  .audit-pagination {
    justify-content: flex-start;
  }
}
</style>
