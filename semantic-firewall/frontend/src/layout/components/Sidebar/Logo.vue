<template>
  <router-link class="sidebar-logo-container" :class="{ collapse }" to="/dashboard" aria-label="语义剑网首页">
    <span class="sidebar-mark"><svg-icon icon-class="ai" /></span>
    <span v-if="!collapse" class="sidebar-brand"><strong>语义剑网</strong><small>防火墙规则管理系统</small></span>
  </router-link>
</template>
<script>
export default {
  name: 'SidebarLogo',
  props: { collapse: { type: Boolean, required: true } }
}
</script>
<style scoped>
.sidebar-logo-container { height:70px; background:#263445; display:flex!important; gap:10px; align-items:center; padding:0 17px; white-space:nowrap; color:#f0f5fc; border-bottom:1px solid #415365; }
.sidebar-mark { width:34px; height:34px; display:grid; place-items:center; border-radius:5px; background:#3d5974; color:#a2cefc; flex-shrink:0; font-size:22px; }
.sidebar-mark .svg-icon { margin-right:0!important; }
.sidebar-brand strong,.sidebar-brand small { display:block; }
.sidebar-brand strong { font-weight:650; font-size:17px; line-height:1.5; }
.sidebar-brand small { font-size:10px; color:#bac8d6; }
.sidebar-logo-container.collapse { padding:0 10px; }
</style>
