<template>
  <main class="firewall-page">
    <firewall-page-header title="规则管理" description="维护 SQL 注入检测规则，使用 AI 生成候选表达式并人工校验。">
      <el-button type="primary" icon="el-icon-plus" @click="openEditor()">新增规则</el-button>
    </firewall-page-header>
    <firewall-list-panel :loading="loading" :error="listError" :total="total" :page-no="searchModel.pageNo" :page-size="searchModel.pageSize" @refresh="refreshList()" @size-change="handleSizeChange" @current-change="handleCurrentChange">
      <div slot="toolbar" class="toolbar-row">
        <div class="toolbar-title"><i class="el-icon-lock" /> 防护规则库 <span>{{ total }} 条</span></div>
        <el-button size="small" icon="el-icon-refresh" @click="refreshList()">刷新</el-button>
      </div>
      <el-table stripe :data="rows" row-key="id" empty-text="暂无规则">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column label="规则表达式" min-width="240">
          <template slot-scope="{ row }"><sql-text :text="row.rule" /></template>
        </el-table-column>
        <el-table-column label="攻击类型" min-width="163">
          <template slot-scope="{ row }"><el-tag effect="plain" size="small">{{ typeLabel(row.injectType) }}</el-tag></template>
        </el-table-column>
        <el-table-column label="示例 SQL" min-width="245">
          <template slot-scope="{ row }"><sql-text :text="row.sqlText" /></template>
        </el-table-column>
        <el-table-column prop="updateTime" label="更新时间" min-width="164" />
        <el-table-column label="操作" width="152" :fixed="$store.getters.device === 'mobile' ? false : 'right'">
          <template slot-scope="{ row }">
            <el-button type="text" :loading="editingId === row.id" @click="openEditor(row.id)">编辑 / 校验</el-button>
            <el-button type="text" class="danger-link" :disabled="deletingIds.includes(row.id)" @click="deleteRule(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </firewall-list-panel>
    <rule-editor :visible.sync="editorVisible" :initial-rule="initialRule" @saved="refreshList()" />
  </main>
</template>

<script>
import ruleApi from '@/api/ruleManager'
import paginatedList from '@/mixins/paginatedList'
import FirewallPageHeader from '@/components/FirewallPageHeader'
import FirewallListPanel from '@/components/FirewallListPanel'
import SqlText from '@/components/SqlText'
import RuleEditor from '@/components/RuleEditor'
import { ATTACK_TYPES } from '@/utils/attackStats'

export default {
  name: 'RuleManager',
  components: { FirewallPageHeader, FirewallListPanel, SqlText, RuleEditor },
  mixins: [paginatedList((params, config) => ruleApi.getruleList(params, config))],
  data() {
    return { editorVisible: false, initialRule: {}, editingId: null, deletingIds: [] }
  },
  created() { this.refreshList() },
  methods: {
    typeLabel(key) {
      const type = ATTACK_TYPES.find(item => item.key === key)
      return type ? type.label : key || '未知'
    },
    async openEditor(id) {
      if (this.editingId !== null) return
      if (id == null) {
        this.initialRule = {}
        this.editorVisible = true
        return
      }
      this.editingId = id
      try {
        const response = await ruleApi.getruleById(id)
        this.initialRule = { ...response.data, id }
        this.editorVisible = true
      } catch (error) {
        // The request layer displays the error.
      } finally {
        this.editingId = null
      }
    },
    async deleteRule(row) {
      if (this.deletingIds.includes(row.id)) return
      this.deletingIds.push(row.id)
      try {
        try {
          await this.$confirm('确认删除此规则？', '删除规则', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
        } catch (cancelled) { return }
        const response = await ruleApi.deleteruleById(row.id)
        this.$message.success(response.message || '规则已删除')
        await this.refreshList()
      } catch (error) {
        // The request layer displays the error.
      } finally {
        this.deletingIds = this.deletingIds.filter(id => id !== row.id)
      }
    }
  }
}
</script>
