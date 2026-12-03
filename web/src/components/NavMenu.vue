<template>
  <el-menu
    v-if="!auth.user?.must_change_password"
    :default-active="route.path"
    :collapse="collapse"
    router
    class="menu"
    @select="emit('select')"
  >
    <el-menu-item index="/dashboard">
      <el-icon><HomeFilled /></el-icon>
      <template #title>首页</template>
    </el-menu-item>
    <el-menu-item index="/reports">
      <el-icon><Document /></el-icon>
      <template #title>测验报告</template>
    </el-menu-item>
    <el-menu-item v-if="auth.can('enter_scores')" index="/scores">
      <el-icon><EditPen /></el-icon>
      <template #title>成绩录入</template>
    </el-menu-item>
    <el-menu-item v-if="auth.can('export')" index="/export">
      <el-icon><Download /></el-icon>
      <template #title>导出中心</template>
    </el-menu-item>
    <el-menu-item v-if="auth.can('manage_users')" index="/users">
      <el-icon><UserFilled /></el-icon>
      <template #title>用户管理</template>
    </el-menu-item>
    <el-menu-item v-if="auth.can('manage_config')" index="/config">
      <el-icon><Setting /></el-icon>
      <template #title>配置管理</template>
    </el-menu-item>
    <el-menu-item v-if="auth.can('view_audit')" index="/audit-logs">
      <el-icon><Document /></el-icon>
      <template #title>审计日志</template>
    </el-menu-item>
    <el-menu-item index="/profile">
      <el-icon><User /></el-icon>
      <template #title>个人设置</template>
    </el-menu-item>
  </el-menu>
</template>

<script setup lang="ts">
import { useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'

defineProps<{ collapse?: boolean }>()
const emit = defineEmits<{ (e: 'select'): void }>()

const route = useRoute()
const auth = useAuthStore()
</script>

<style scoped>
.menu {
  border-right: none;
  background: transparent;
  --el-menu-bg-color: transparent;
  --el-menu-text-color: #c0c4cc;
  --el-menu-hover-bg-color: rgba(255, 255, 255, 0.08);
  --el-menu-active-color: #409eff;
}

.menu :deep(.el-menu-item.is-active) {
  background: rgba(64, 158, 255, 0.15);
}
</style>
