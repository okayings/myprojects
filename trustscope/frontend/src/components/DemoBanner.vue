<script setup>
import { demoMode } from '../utils/http'
</script>
<template>
  <div v-if="demoMode" class="demo-banner">
    演示模式 · 使用本地模拟 API，数据与认证结果仅供界面验证
  </div>
</template>
