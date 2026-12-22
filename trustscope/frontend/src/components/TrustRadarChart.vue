<script setup>
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import { init, use } from 'echarts/core'
import { RadarChart } from 'echarts/charts'
import { RadarComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
use([RadarChart, RadarComponent, TooltipComponent, CanvasRenderer])

const props = defineProps({ scores: { type: Object, default: () => ({}) } })
const host = ref(null)
let chart, observer
const axes = [
  { key: 'behavior', name: '行为' },
  { key: 'network', name: '网络' },
  { key: 'device', name: '设备' },
]
function update() {
  if (!chart) return
  const values = axes.map(({ key }) => props.scores[key])
  const valid = values.every(
    (value) => value !== null && value !== undefined && Number.isFinite(Number(value))
  )
  chart.setOption({
    animation: false,
    tooltip: { trigger: 'item' },
    radar: {
      indicator: axes.map(({ name }) => ({ name, max: 100 })),
      radius: '68%',
      axisName: { color: '#52647b', fontSize: 13 },
      splitArea: { areaStyle: { color: ['#f7faff', '#eef4ff'] } },
      splitLine: { lineStyle: { color: '#dbe5f5' } },
      axisLine: { lineStyle: { color: '#dbe5f5' } },
    },
    series: [
      {
        type: 'radar',
        data: valid
          ? [
              {
                value: values.map(Number),
                name: '当前信任维度',
                lineStyle: { color: '#2563eb', width: 2 },
                itemStyle: { color: '#2563eb' },
                areaStyle: { color: 'rgba(37,99,235,.18)' },
              },
            ]
          : [],
      },
    ],
  })
}
onMounted(() => {
  chart = init(host.value)
  update()
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(host.value)
})
watch(() => props.scores, update, { deep: true })
onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.dispose()
  chart = undefined
})
</script>
<template>
  <div ref="host" class="radar-chart" role="img" aria-label="行为、网络及设备信任维度雷达图"></div>
</template>
<style scoped>
.radar-chart {
  width: 100%;
  height: 265px;
  min-width: 0;
}
</style>
