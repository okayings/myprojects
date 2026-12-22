<template>
  <main class="firewall-page dashboard-page">
    <firewall-page-header title="综合分析" description="数据库防火墙规则管理系统">
      <el-button size="small" icon="el-icon-refresh" @click="loadStats">刷新数据</el-button>
    </firewall-page-header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="dashboard-alert">
      <el-button type="text" @click="loadStats">重试</el-button>
    </el-alert>
    <div class="overview-columns">
      <aside class="overview-side">
        <section class="firewall-panel account-panel">
          <div class="account-profile">
            <img src="../../assets/bg.webp" alt="" class="profile-avatar">
            <div><strong>{{ accountName }}</strong><p>当前登录账号</p></div>
          </div>
          <div class="profile-line"><span>接口模式</span><strong>{{ demo ? '本地演示' : '真实接口' }}</strong></div>
          <div class="profile-line"><span>统计更新时间</span><strong>{{ refreshedAt ? refreshedAt.toLocaleTimeString('zh-CN', { hour12: false }) : '—' }}</strong></div>
          <div class="profile-line"><span>当前日期</span><strong>{{ todayDate }}</strong></div>
        </section>
        <section v-loading="loading" class="firewall-panel overview-metrics">
          <div class="original-panel-title">SQL 防护详情</div>
          <div v-for="metric in metrics" :key="metric.label" class="original-metric">
            <span class="metric-icon" :class="metric.tone"><i :class="metric.icon" /></span>
            <div class="original-metric-value"><span>{{ metric.label }}</span><strong>{{ metric.value }}</strong><small>{{ metric.detail }}</small></div>
          </div>
        </section>
        <section class="firewall-panel quick-panel">
          <div class="original-panel-title">业务操作</div>
          <div class="quick-grid">
            <router-link v-for="item in quickLinks" :key="item.to" :to="item.to" class="quick-link">
              <i :class="item.icon" /><span><strong>{{ item.title }}</strong><small>{{ item.detail }}</small></span><i class="el-icon-arrow-right" />
            </router-link>
          </div>
        </section>
      </aside>

      <section class="overview-analysis">
        <article class="firewall-panel chart-panel" v-loading="loading">
          <div class="section-heading">
            <div><h2>SQL 注入情况</h2><p>按日期统计各类注入攻击数量</p></div>
            <div class="date-controls">
              <el-date-picker v-if="$store.getters.device !== 'mobile'" v-model="range" type="daterange" range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期" value-format="yyyy-MM-dd" :clearable="false" :picker-options="pickerOptions" @change="loadStats" />
              <div v-else class="mobile-date-controls">
                <input v-model="range[0]" type="date" aria-label="开始日期" :max="range[1]" @change="loadStats">
                <span>至</span>
                <input v-model="range[1]" type="date" aria-label="结束日期" :min="range[0]" @change="loadStats">
              </div>
            </div>
          </div>
          <div v-if="hasAttacks" class="chart-legend"><span v-for="type in types" :key="type.key"><i :style="{ background: type.color }" />{{ type.label }}</span></div>
          <responsive-chart v-if="hasAttacks" canvas-id="firewall-trend" :options="trendOptions" />
          <div v-else class="chart-empty"><i class="el-icon-data-line" />{{ loading ? '正在加载统计数据' : '当前区间暂无攻击数据' }}</div>
          <div class="chart-footnote">风险 SQL 数量以统计接口返回值为准。</div>
        </article>
        <article class="firewall-panel chart-panel" v-loading="loading">
          <div class="section-heading"><div><h2>今日 SQL 攻击分析</h2><p>{{ todayDate }} · 注入分类</p></div></div>
          <div class="today-analysis">
            <div v-if="today && today.dangerous > 0 && today.types.some(count => count > 0)" class="donut-zone">
              <responsive-chart canvas-id="firewall-distribution" :options="pieOptions" />
            </div>
            <div v-else class="chart-empty donut-empty"><i class="el-icon-pie-chart" />今日暂无攻击分类数据</div>
            <div class="type-breakdown">
              <div v-for="(type, index) in types" :key="type.key"><span><i :style="{ background: type.color }" />{{ type.label }}</span><strong>{{ today ? today.types[index] : '—' }}</strong></div>
            </div>
          </div>
        </article>
      </section>
    </div>
  </main>
</template>
<script>
import axios from 'axios'
import FirewallPageHeader from '@/components/FirewallPageHeader'
import ResponsiveChart from '@/components/ResponsiveChart'
import statApi from '@/api/statisticManager'
import { ATTACK_TYPES, formatDate, recentDays, normalizeStats } from '@/utils/attackStats'

export default {
  name: 'Dashboard',
  components: { FirewallPageHeader, ResponsiveChart },
  data() {
    return {
      range: recentDays(7),
      demo: process.env.VUE_APP_DEMO === 'true',
      loading: true,
      error: '',
      refreshedAt: null,
      stats: null,
      today: null,
      todayDate: formatDate(new Date()),
      types: ATTACK_TYPES,
      pickerOptions: {
        shortcuts: [3, 7, 30, 90].map(days => ({
          text: '最近 ' + days + ' 天',
          onClick(picker) {
            const end = new Date()
            const start = new Date(end)
            start.setDate(start.getDate() - days + 1)
            picker.$emit('pick', [start, end])
          }
        }))
      },
      quickLinks: [
        { to: '/logAudit', title: '日志审计', detail: '查询 SQL 与安全状态', icon: 'el-icon-document' },
        { to: '/rule', title: '规则管理', detail: '生成及维护防护规则', icon: 'el-icon-lock' },
        { to: '/nested/whitelist', title: 'SQL 白名单', detail: '管理已审核 SQL', icon: 'el-icon-circle-check' }
      ]
    }
  },
  computed: {
    accountName() { return this.$store.getters.name || '管理员' },
    metrics() {
      const total = this.stats && this.stats.total
      const dangerous = this.stats && this.stats.dangerous
      return [
        { label: 'SQL 访问总量', value: total == null ? '—' : total.toLocaleString(), detail: '所选时间范围', icon: 'el-icon-data-board', tone: 'blue' },
        { label: '风险 SQL', value: dangerous == null ? '—' : dangerous.toLocaleString(), detail: '所选时间范围', icon: 'el-icon-warning-outline', tone: 'red' },
        { label: '今日 SQL 访问', value: this.today ? this.today.sql.toLocaleString() : '—', detail: this.todayDate, icon: 'el-icon-pie-chart', tone: 'green' },
        { label: '今日攻击数量', value: this.today ? this.today.dangerous.toLocaleString() : '—', detail: this.today && this.today.sql ? '占今日访问 ' + (100 * this.today.dangerous / this.today.sql).toFixed(1) + '%' : '今日统计', icon: 'el-icon-aim', tone: 'amber' }
      ]
    },
    hasAttacks() { return this.stats && this.stats.days.some(day => day.types.some(value => value > 0)) },
    trendOptions() {
      const days = this.stats ? this.stats.days : []

      return {
        type: 'line', showValue: false, legend: { display: false },
        topPadding: 22, leftPadding: 44, rightPadding: 18, bottomPadding: 38, gridColor: '#e7edf5',
        labels: days.map(day => day.date.slice(5)),
        datasets: this.types.map((type, index) => ({ label: type.label, fillColor: type.color, data: days.map(day => day.types[index]) }))
      }
    },
    pieOptions() {
      return {
        type: 'pie', showValue: false, legend: { display: false },
        innerRadius: 56,
        labels: this.types.map(type => type.label),
        datasets: [{ data: this.today ? this.today.types : [], colorList: this.types.map(type => type.color) }]
      }
    }
  },
  created() { this.loadStats() },
  beforeDestroy() {
    if (this._statsCancel) this._statsCancel.cancel('Page unmounted')
  },
  methods: {
    async loadStats() {
      if (!Array.isArray(this.range) || this.range.length !== 2 || !this.range[0] || !this.range[1] || this.range[0] > this.range[1]) this.range = recentDays(7)
      if (this._statsCancel) this._statsCancel.cancel('Date range changed')
      const source = axios.CancelToken.source()
      this._statsCancel = source
      const range = this.range.slice()
      const today = formatDate(new Date())
      this.todayDate = today
      this.loading = true
      this.error = ''
      const config = { cancelToken: source.token, silent: true }
      try {
        const periodRequest = statApi.getStatisticData(range[0], range[1], config)
        const todayInRange = today >= range[0] && today <= range[1]
        const todayRequest = todayInRange ? Promise.resolve(null) : statApi.getStatisticData(today, today, config)
        const [periodResult, todayResult] = await Promise.all([periodRequest, todayRequest])
        if (this._statsCancel !== source) return
        this.stats = normalizeStats((periodResult.data || {}).dataList, range)
        const todayStats = todayInRange ? this.stats : normalizeStats((todayResult.data || {}).dataList, [today, today])
        this.today = todayStats.days.find(day => day.date === today) || null
        this.refreshedAt = new Date()
      } catch (error) {
        if (!axios.isCancel(error) && this._statsCancel === source) {
          this.stats = null
          this.today = null
          this.refreshedAt = null
          this.error = error.message || '统计接口暂时不可用'
        }
      } finally {
        if (this._statsCancel === source) this.loading = false
      }
    }
  }
}
</script>
