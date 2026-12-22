<script setup>
defineProps({ error: String, loading: Boolean, updatedAt: Date })
defineEmits(['retry'])
</script>
<template>
  <div class="feedback">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon
      ><template #default
        ><el-button size="small" text type="primary" @click="$emit('retry')"
          >重试</el-button
        ></template
      ></el-alert
    >
    <span v-else class="sync-label"
      ><i :class="['status-dot', updatedAt ? 'online' : '']"></i
      >{{
        loading
          ? '正在同步…'
          : updatedAt
            ? '更新于 ' + updatedAt.toLocaleTimeString('zh-CN')
            : '等待同步'
      }}</span
    >
  </div>
</template>
