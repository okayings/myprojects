<script setup>
import { computed } from 'vue'
import TrustRadarChart from './TrustRadarChart.vue'
const props = defineProps({ status: Object, dimensions: Object })
const score = computed(() => props.status?.score)
const risk = computed(() => {
  if (score.value === null || score.value === undefined || !Number.isFinite(Number(score.value)))
    return { label: '待评估', tone: 'info', css: '' }
  if (Number(score.value) >= 80) return { label: '高信任分', tone: 'success', css: 'good' }
  if (Number(score.value) >= 75) return { label: '需关注', tone: 'warning', css: 'warning' }
  return { label: '低信任分 · 存在风险', tone: 'danger', css: 'danger' }
})
</script>
<template>
  <article class="panel">
    <div class="panel-head">
      <div>
        <h2>持续信任评估</h2>
        <p>当前会话的综合信任评分及各项维度</p>
      </div>
      <el-tag :type="risk.tone" effect="light">{{ risk.label }}</el-tag>
    </div>
    <div class="panel-body">
      <div class="score-row">
        <span :class="['score-large', risk.css]">{{ score ?? '—' }}</span
        ><small>/ 100</small>
      </div>
      <TrustRadarChart :scores="dimensions" />
      <div class="dimension-list">
        <div
          v-for="(label, key) in { behavior: '行为', network: '网络', device: '设备' }"
          :key="key"
        >
          {{ label }}<b>{{ dimensions?.[key] ?? '—' }}</b>
        </div>
      </div>
    </div>
  </article>
</template>
