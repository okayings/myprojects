<script setup>
defineProps({
  title: String,
  value: [String, Number],
  icon: [Object, Function],
  tone: { type: String, default: 'blue' },
  detail: String,
})
</script>
<template>
  <article class="metric-card panel">
    <div class="metric-card-top">
      <span>{{ title }}</span
      ><span :class="['icon-tile', tone]"
        ><el-icon :size="20"><component :is="icon" /></el-icon
      ></span>
    </div>
    <strong>{{ value ?? '—' }}</strong
    ><small>{{ detail }}</small>
  </article>
</template>
