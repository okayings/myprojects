<template>
  <div class="list-layout">
    <div v-if="$slots.toolbar" class="firewall-panel list-toolbar"><slot name="toolbar" /></div>
    <section class="firewall-panel list-content">
      <div v-if="error" role="alert" class="list-error">
        <i class="el-icon-warning-outline" />
        <span>{{ error }}</span>
        <el-button type="text" size="small" @click="$emit('refresh')">重新加载</el-button>
      </div>
      <div v-if="compact" class="table-scroll-hint">横向滑动查看完整字段 <i class="el-icon-arrow-right" /></div>
      <div v-loading="loading" class="list-table"><slot /></div>
    </section>
    <div class="list-footer">
      <span v-if="compact" class="mobile-total">共 {{ total }} 条</span>
      <el-pagination
        :current-page="pageNo"
        :page-sizes="[5, 10, 20, 50]"
        :page-size="pageSize"
        :total="total"
        :layout="compact ? 'prev, pager, next' : 'total, sizes, prev, pager, next, jumper'"
        :small="compact"
        :pager-count="compact ? 5 : 7"
        background
        @size-change="$emit('size-change', $event)"
        @current-change="$emit('current-change', $event)"
      />
    </div>
  </div>
</template>
<script>
export default {
  name: 'FirewallListPanel',
  props: {
    loading: Boolean,
    error: { type: String, default: '' },
    total: { type: Number, required: true },
    pageNo: { type: Number, required: true },
    pageSize: { type: Number, required: true }
  },
  computed: {
    compact() { return this.$store.getters.device === 'mobile' }
  }
}
</script>
