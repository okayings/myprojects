<script setup>
import { ref, computed } from 'vue'
import { User, Connection, DataLine, Warning, Download } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import MetricCard from '../../components/MetricCard.vue'
import TrustRadarChart from '../../components/TrustRadarChart.vue'
import StatusFeedback from '../../components/StatusFeedback.vue'
import { getSummary, getAuditLogs } from '../../api/trust'
import { usePolling } from '../../composables/usePolling'
import { useTrustStatus } from '../../composables/useTrustStatus'
const stats = ref(null)
const logs = ref([])
const {
  status,
  dimensions,
  error: trustError,
  refresh: refreshTrust,
  loading: trustLoading,
  updatedAt: trustUpdated,
} = useTrustStatus()
const { error, loading, updatedAt, refresh } = usePolling(async (signal) => {
  const results = await Promise.allSettled([getSummary({ signal }), getAuditLogs({ signal })])
  if (signal.aborted) return
  if (results[0].status === 'fulfilled') stats.value = results[0].value.data
  if (results[1].status === 'fulfilled') logs.value = results[1].value
  const failure = results.find((result) => result.status === 'rejected')
  if (failure) throw failure.reason
}, 5000)

const cards = computed(() => [
  { title: '身份主体', value: stats.value?.total_users, icon: User, detail: '系统身份总量' },
  {
    title: '活跃连接',
    value: stats.value?.online_entities,
    icon: Connection,
    tone: 'green',
    detail: '最近活跃主体',
  },
  {
    title: '平均基准信任分',
    value: stats.value?.avg_trust_score,
    icon: DataLine,
    tone: 'amber',
    detail: '目录身份基准分均值',
  },
  {
    title: '今日熔断',
    value: stats.value?.threat_blocks_today,
    icon: Warning,
    tone: 'red',
    detail: '风险阻断次数',
  },
])
const roleLabels = { admin: '管理员', employee: '员工', contractor: '承包商', pending: '待审批' }
const distributions = computed(() => [
  {
    title: '角色分布',
    rows: (stats.value?.role_counts || []).map((row) => ({
      label: roleLabels[row.role] || row.role, count: row.count,
    })),
  },
  {
    title: '部门分布',
    rows: (stats.value?.department_counts || []).map((row) => ({
      label: row.department, count: row.count,
    })),
  },
])
function share(count) {
  return stats.value?.total_users ? Number(((100 * count) / stats.value.total_users).toFixed(1)) : 0
}
function exportCsv() {
  if (!logs.value.length) return ElMessage.warning('暂无审计记录')
  const cell = (input) => {
    let value = String(input ?? '')
    if (/^[\s]*[=+@-]/.test(value)) value = "'" + value
    return '"' + value.replaceAll('"', '""') + '"'
  }
  const content =
    '\uFEFF' +
    [
      ['时间戳', '主体 ID', '动作类型', '审计详情'],
      ...logs.value.map((log) => [log.timestamp, log.user_id, log.action, log.detail]),
    ]
      .map((row) => row.map(cell).join(','))
      .join('\r\n')
  const url = URL.createObjectURL(new Blob([content], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = 'trustscope-audit.csv'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>
<template>
  <section class="page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">SECURITY OVERVIEW</p>
        <h1>安全概览</h1>
        <p>查看身份态势、信任评分与网关审计事件。</p>
      </div>
      <StatusFeedback :error="error" :loading="loading" :updated-at="updatedAt" @retry="refresh" />
    </div>
    <div class="metric-grid">
      <MetricCard v-for="item in cards" :key="item.title" v-bind="item" />
    </div>
    <article v-if="distributions.some((group) => group.rows.length)" class="panel identity-distribution">
      <div class="panel-head">
        <div><h2>身份目录分布</h2><p>按组织角色与部门汇总全部已登记身份。</p></div>
        <el-tag effect="plain" type="info">{{ stats.total_users }} 个身份</el-tag>
      </div>
      <div class="panel-body distribution-grid">
        <section v-for="group in distributions" :key="group.title" class="distribution-group">
          <h3>{{ group.title }}</h3>
          <div v-for="row in group.rows" :key="row.label" class="distribution-row">
            <span>{{ row.label }}</span>
            <el-progress :percentage="share(row.count)" :show-text="false" :stroke-width="7" />
            <b>{{ row.count }}</b>
          </div>
        </section>
      </div>
    </article>
    <div class="split-grid">
      <article class="panel">
        <div class="panel-head">
          <div>
            <h2>当前账号信任评估</h2>
            <p>行为、网络、设备三项实时维度</p>
          </div>
          <el-tag type="info" effect="plain">个人视角</el-tag>
        </div>
        <div class="panel-body">
          <StatusFeedback
            :error="trustError"
            :loading="trustLoading"
            :updated-at="trustUpdated"
            @retry="refreshTrust"
          />
          <div class="score-row">
            <span class="score-large">{{ status?.score ?? '—' }}</span
            ><small>/ 100</small>
          </div>
          <TrustRadarChart :scores="dimensions" />
          <div class="dimension-list">
            <div
              v-for="(label, key) in { behavior: '行为', network: '网络', device: '设备' }"
              :key="key"
            >
              {{ label }}<b>{{ dimensions[key] ?? '—' }}</b>
            </div>
          </div>
        </div>
      </article>
      <article class="panel">
        <div class="panel-head">
          <div>
            <h2>实时审计</h2>
            <p>最新资源访问与策略判定记录</p>
          </div>
          <el-button :icon="Download" plain :disabled="!logs.length" @click="exportCsv"
            >导出 CSV</el-button
          >
        </div>
        <div class="panel-body">
          <el-table
            :data="logs"
            v-loading="loading && !updatedAt"
            height="380"
            empty-text="暂无审计记录"
            ><el-table-column prop="timestamp" label="时间" min-width="140" /><el-table-column
              prop="user_id"
              label="主体"
              min-width="80" /><el-table-column label="事件" min-width="115"
              ><template #default="{ row }"
                ><el-tag
                  :type="String(row.action).includes('阻断') ? 'danger' : 'info'"
                  effect="light"
                  >{{ row.action }}</el-tag
                ></template
              ></el-table-column
            ><el-table-column prop="detail" label="详情" min-width="160" show-overflow-tooltip
          /></el-table>
        </div>
      </article>
    </div>
  </section>
</template>
<style scoped>
.identity-distribution {
  margin-bottom: 20px;
}
.distribution-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.5fr);
  gap: 32px;
}
.distribution-group h3 {
  margin: 0 0 12px;
  font-size: 14px;
}
.distribution-row {
  display: grid;
  grid-template-columns: minmax(0, 120px) minmax(0, 1fr) 44px;
  align-items: center;
  gap: 12px;
  padding: 8px 0;
  font-size: 13px;
}
.distribution-row span {
  overflow-wrap: anywhere;
}
.distribution-row b {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.distribution-group {
  min-width: 0;
  max-height: 250px;
  overflow-y: auto;
}
@media (max-width: 768px) {
  .distribution-grid {
    grid-template-columns: 1fr;
    gap: 20px;
  }
}
</style>
