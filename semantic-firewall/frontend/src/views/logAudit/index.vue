<template>
  <main class="firewall-page">
    <firewall-page-header title="日志审计" description="检查 SQL 访问记录，识别风险并将样本加入防护策略。">
      <span class="refresh-indicator"><i :class="autoRefresh ? 'live-dot' : 'idle-dot'" />{{ autoRefresh ? '自动刷新 · 5 秒' : '自动刷新已暂停' }}</span>
      <el-switch v-model="autoRefresh" active-color="#2474bb" aria-label="自动刷新" @change="changeAutoRefresh" />
      <el-button size="small" icon="el-icon-refresh" @click="refreshList()">刷新</el-button>
    </firewall-page-header>

    <firewall-list-panel :loading="loading" :error="listError" :total="total" :page-no="searchModel.pageNo" :page-size="searchModel.pageSize" @refresh="refreshList()" @size-change="handleSizeChange" @current-change="handleCurrentChange">
      <div slot="toolbar" class="toolbar-row">
        <div class="toolbar-filters">
          <el-input v-model="searchText" clearable placeholder="搜索 SQL 文本" prefix-icon="el-icon-search" @keyup.enter.native="applySearch" @clear="applySearch" />
          <el-select v-model="riskFilter" placeholder="全部安全状态" @change="applySearch">
            <el-option label="全部安全状态" value="" />
            <el-option label="安全 SQL" value="0" />
            <el-option label="危险 SQL" value="1" />
          </el-select>
          <el-button type="primary" @click="applySearch">查询</el-button>
        </div>
        <span class="muted-text">上次更新 {{ lastUpdated ? lastUpdated.toLocaleTimeString('zh-CN', { hour12: false }) : '—' }}</span>
      </div>
      <el-table stripe :data="rows" row-key="logId" empty-text="暂无匹配的 SQL 日志">
        <el-table-column prop="logId" label="ID" width="70" />
        <el-table-column label="SQL 内容" min-width="320">
          <template slot-scope="{ row }"><sql-text :text="row.logName" /></template>
        </el-table-column>
        <el-table-column label="检测结果" min-width="154">
          <template slot-scope="{ row }"><el-tag :type="status(row.logDesc).tone" effect="plain" size="small">{{ status(row.logDesc).text }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="logTime" label="时间" min-width="168" />
        <el-table-column label="操作" width="192" :fixed="$store.getters.device === 'mobile' ? false : 'right'">
          <template slot-scope="{ row }">
            <el-button type="text" @click="openRule(row)">生成规则</el-button>
            <el-button type="text" :disabled="whitelistIds.includes(row.logId)" @click="addWhiteList(row)">加入白名单</el-button>
          </template>
        </el-table-column>
      </el-table>
    </firewall-list-panel>
    <rule-editor :visible.sync="editorVisible" :initial-rule="initialRule" />
  </main>
</template>

<script>
import logApi from '@/api/logManager'
import whiteListApi from '@/api/whiteListManager'
import paginatedList from '@/mixins/paginatedList'
import FirewallPageHeader from '@/components/FirewallPageHeader'
import FirewallListPanel from '@/components/FirewallListPanel'
import SqlText from '@/components/SqlText'
import RuleEditor from '@/components/RuleEditor'

export default {
  name: 'LogAudit',
  components: { FirewallPageHeader, FirewallListPanel, SqlText, RuleEditor },
  mixins: [paginatedList((params, config) => logApi.getLogList(params, config), { logName: '', safeFilter: null })],
  data() {
    return { searchText: '', riskFilter: '', autoRefresh: true, editorVisible: false, initialRule: {}, whitelistIds: [] }
  },
  mounted() {
    this._active = true
    document.addEventListener('visibilitychange', this.onVisibilityChange)
    this.refreshList().then(this.scheduleRefresh)
  },
  activated() {
    this._active = true
    this.scheduleRefresh()
  },
  deactivated() {
    this._active = false
    this.stopRefresh()
  },
  beforeDestroy() {
    this._active = false
    this.stopRefresh()
    document.removeEventListener('visibilitychange', this.onVisibilityChange)
  },
  methods: {
    applySearch() {
      return this.applyFilters({ logName: this.searchText.trim(), safeFilter: this.riskFilter === '' ? null : Number(this.riskFilter) })
    },
    stopRefresh() {
      clearTimeout(this._refreshTimer)
      this._refreshTimer = null
    },
    scheduleRefresh() {
      this.stopRefresh()
      if (!this._active || !this.autoRefresh || document.hidden || this._listDestroyed) return
      this._refreshTimer = setTimeout(async () => {
        this._refreshTimer = null
        await this.refreshList({ background: true })
        this.scheduleRefresh()
      }, 5000)
    },
    changeAutoRefresh(enabled) {
      this.stopRefresh()
      if (enabled) this.refreshList({ background: true }).then(this.scheduleRefresh)
    },
    onVisibilityChange() {
      this.stopRefresh()
      if (!document.hidden && this.autoRefresh && this._active) {
        this.refreshList({ background: true }).then(this.scheduleRefresh)
      }
    },
    status(description) {
      if (description === 'Safe Sql') return { tone: 'success', text: '安全 SQL' }
      if (description === 'ML-Dangerous Sql') return { tone: 'danger', text: 'ML 检测风险' }
      if (description && description.includes('Dangerous')) return { tone: 'warning', text: '规则检测风险' }
      return { tone: 'info', text: description || '未知' }
    },
    openRule(row) {
      this.initialRule = { sqlText: row.logName }
      this.editorVisible = true
    },
    async addWhiteList(row) {
      if (this.whitelistIds.includes(row.logId)) return
      this.whitelistIds.push(row.logId)
      try {
        try {
          await this.$confirm('加入白名单后，该 SQL 将按现有后端策略处理。请确认此操作。', '加入 SQL 白名单', { type: 'warning', confirmButtonText: '确认加入', cancelButtonText: '取消' })
        } catch (cancelled) { return }
        const response = await whiteListApi.addWhiteList(row.logName)
        this.$message.success(response.message || '已加入白名单')
      } catch (error) {
        // The request layer displays the error.
      } finally {
        this.whitelistIds = this.whitelistIds.filter(id => id !== row.logId)
      }
    }
  }
}
</script>
