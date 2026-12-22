<template>
  <header class="firewall-page-header">
    <div>
      <h1>{{ title }}</h1>
      <p v-if="description">{{ description }}</p>
    </div>
    <div v-if="$slots.default" class="page-actions"><slot /></div>
  </header>
</template>
<script>
export default {
  name: 'FirewallPageHeader',
  props: {
    title: { type: String, required: true },
    description: { type: String, default: '' }
  }
}
</script>
