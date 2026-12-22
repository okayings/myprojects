<template>
  <div ref="container" class="chart-wrap">
    <schart v-if="width > 0" :key="width" :canvas-id="canvasId" :options="chartOptions" class="chart-canvas" />
  </div>
</template>
<script>
import Schart from 'vue-schart'

export default {
  name: 'ResponsiveChart',
  components: { Schart },
  props: {
    canvasId: { type: String, required: true },
    options: { type: Object, required: true }
  },
  data() { return { width: 0 } },
  computed: {
    chartOptions() {
      const options = { ...this.options, radius: Math.min(88, Math.max(38, (this.width - 26) / 2)) }
      if (options.type === 'line' && options.labels) {
        const maxLabels = Math.max(3, Math.floor((this.width - 64) / 54))
        const step = Math.max(1, Math.ceil(options.labels.length / maxLabels))
        options.labels = options.labels.map((label, index) => index % step === 0 || index === options.labels.length - 1 ? label : '')
      }
      return options
    }
  },
  mounted() {
    this.measure()
    if (typeof ResizeObserver !== 'undefined') {
      this._observer = new ResizeObserver(this.measure)
      this._observer.observe(this.$refs.container)
    } else {
      window.addEventListener('resize', this.measure)
    }
  },
  activated() { this.$nextTick(this.measure) },
  beforeDestroy() {
    if (this._observer) this._observer.disconnect()
    window.removeEventListener('resize', this.measure)
  },
  methods: {
    measure() {
      const width = this.$refs.container && Math.floor(this.$refs.container.clientWidth)
      if (width && width !== this.width) this.width = width
    }
  }
}
</script>
<style scoped>
.chart-wrap, .chart-canvas { width:100%; height:270px; min-width:0; overflow:hidden; }
</style>
