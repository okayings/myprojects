<template>
  <main class="firewall-page">
    <firewall-page-header title="SQL 白名单" description="管理经过审核的 SQL 样本，维护后端允许策略。">
      <el-button type="primary" icon="el-icon-plus" @click="openEditor()">新增白名单</el-button>
    </firewall-page-header>
    <firewall-list-panel :loading="loading" :error="listError" :total="total" :page-no="searchModel.pageNo" :page-size="searchModel.pageSize" @refresh="refreshList()" @size-change="handleSizeChange" @current-change="handleCurrentChange">
      <div slot="toolbar" class="toolbar-row">
        <div class="toolbar-title"><i class="el-icon-circle-check" /> 已审核 SQL <span>{{ total }} 条</span></div>
        <el-button size="small" icon="el-icon-refresh" @click="refreshList()">刷新</el-button>
      </div>
      <el-table stripe :data="rows" row-key="id" empty-text="暂无白名单记录">
        <el-table-column prop="id" label="ID" width="82" />
        <el-table-column label="SQL 语句" min-width="380"><template slot-scope="{ row }"><sql-text :text="row.sqlText" /></template></el-table-column>
        <el-table-column prop="updateTime" label="更新时间" min-width="174" />
        <el-table-column label="操作" width="134" :fixed="$store.getters.device === 'mobile' ? false : 'right'">
          <template slot-scope="{ row }">
            <el-button type="text" :loading="editingId === row.id" @click="openEditor(row.id)">编辑</el-button>
            <el-button type="text" class="danger-link" :disabled="deletingIds.includes(row.id)" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </firewall-list-panel>
    <el-dialog :title="form.id == null ? '新增白名单' : '编辑白名单'" :visible.sync="editorVisible" width="min(560px, 94vw)" :close-on-click-modal="false" :before-close="closeEditor" append-to-body @closed="resetForm">
      <el-form ref="form" :model="form" :rules="rules" label-position="top">
        <el-form-item label="SQL 语句" prop="sqlText">
          <el-input v-model="form.sqlText" type="textarea" :rows="4" placeholder="请输入需要加入白名单的 SQL" :disabled="saving" />
        </el-form-item>
      </el-form>
      <div slot="footer">
        <el-button :disabled="saving" @click="editorVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </div>
    </el-dialog>
  </main>
</template>

<script>
import whiteListApi from '@/api/whiteListManager'
import paginatedList from '@/mixins/paginatedList'
import FirewallPageHeader from '@/components/FirewallPageHeader'
import FirewallListPanel from '@/components/FirewallListPanel'
import SqlText from '@/components/SqlText'

const emptyForm = () => ({ id: null, sqlText: '' })

export default {
  name: 'WhiteList',
  components: { FirewallPageHeader, FirewallListPanel, SqlText },
  mixins: [paginatedList((params, config) => whiteListApi.getWhiteList(params.pageNo, params.pageSize, config))],
  data() {
    return {
      form: emptyForm(), editorVisible: false, saving: false, editingId: null, deletingIds: [],
      rules: { sqlText: [{ required: true, whitespace: true, message: '请输入 SQL 语句', trigger: 'blur' }] }
    }
  },
  created() { this.refreshList() },
  methods: {
    resetForm() {
      this.form = emptyForm()
      if (this.$refs.form) this.$refs.form.clearValidate()
    },
    closeEditor(done) {
      if (!this.saving) done()
    },
    async openEditor(id) {
      if (this.editingId !== null) return
      if (id == null) {
        this.resetForm()
        this.editorVisible = true
        return
      }
      this.editingId = id
      try {
        const result = await whiteListApi.getWhiteListById(id)
        this.form = { ...emptyForm(), ...result.data, id }
        this.editorVisible = true
        this.$nextTick(() => this.$refs.form && this.$refs.form.clearValidate())
      } catch (error) {
        // The request layer displays the error.
      } finally {
        this.editingId = null
      }
    },
    save() {
      if (this.saving) return
      this.$refs.form.validate(async valid => {
        if (!valid || this.saving) return
        this.saving = true
        try {
          const result = await whiteListApi.saveWhiteList(this.form)
          this.$message.success(result.message || '保存成功')
          this.editorVisible = false
          await this.refreshList()
        } catch (error) {
          // The request layer displays the error; the form stays open.
        } finally {
          this.saving = false
        }
      })
    },
    async remove(row) {
      if (this.deletingIds.includes(row.id)) return
      this.deletingIds.push(row.id)
      try {
        try {
          await this.$confirm('确认删除这条 SQL 白名单记录？', '删除白名单', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
        } catch (cancelled) { return }
        const result = await whiteListApi.deleteWhiteListById(row.id)
        this.$message.success(result.message || '删除成功')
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
