<template>
  <code class="sql-text" :title="text">{{ text || '—' }}</code>
</template>
<script>
export default {
  name: 'SqlText',
  props: { text: { type: String, default: '' } }
}
</script>
