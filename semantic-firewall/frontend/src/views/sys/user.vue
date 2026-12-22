<template>
  <main class="firewall-page">
    <firewall-page-header title="用户管理" description="维护控制台账号、联系方式和启用状态。">
      <el-button type="primary" icon="el-icon-plus" @click="openEditor()">新增用户</el-button>
    </firewall-page-header>
    <firewall-list-panel :loading="loading" :error="listError" :total="total" :page-no="searchModel.pageNo" :page-size="searchModel.pageSize" @refresh="refreshList()" @size-change="handleSizeChange" @current-change="handleCurrentChange">
      <div slot="toolbar" class="toolbar-row">
        <div class="toolbar-filters">
          <el-input v-model="username" placeholder="用户名" prefix-icon="el-icon-user" clearable @keyup.enter.native="search" @clear="search" />
          <el-input v-model="phone" placeholder="联系电话" clearable @keyup.enter.native="search" @clear="search" />
          <el-button type="primary" @click="search">查询</el-button>
        </div>
        <el-button size="small" icon="el-icon-refresh" @click="refreshList()">刷新</el-button>
      </div>
      <el-table stripe :data="rows" row-key="id" empty-text="暂无用户">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="username" label="用户名" min-width="170" />
        <el-table-column prop="phone" label="联系电话" min-width="140" />
        <el-table-column label="账号状态" min-width="110">
          <template slot-scope="{ row }"><el-tag :type="Number(row.status) === 1 ? 'success' : 'info'" effect="plain" size="small">{{ Number(row.status) === 1 ? '已启用' : '已禁用' }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="email" label="电子邮件" min-width="220" />
        <el-table-column label="操作" width="124" :fixed="$store.getters.device === 'mobile' ? false : 'right'">
          <template slot-scope="{ row }">
            <el-button type="text" :loading="editingId === row.id" @click="openEditor(row.id)">编辑</el-button>
            <el-button type="text" class="danger-link" :disabled="deletingIds.includes(row.id)" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </firewall-list-panel>
    <el-dialog :title="form.id == null ? '新增用户' : '编辑用户'" :visible.sync="editorVisible" width="min(560px, 94vw)" :close-on-click-modal="false" :before-close="closeEditor" append-to-body @closed="resetForm">
      <el-form ref="form" :model="form" :rules="rules" label-position="top">
        <el-form-item label="用户名" prop="username"><el-input v-model="form.username" autocomplete="off" :disabled="saving" /></el-form-item>
        <el-form-item v-if="form.id == null" label="初始密码" prop="password"><el-input v-model="form.password" show-password type="password" autocomplete="new-password" :disabled="saving" /></el-form-item>
        <el-form-item label="联系电话"><el-input v-model="form.phone" :disabled="saving" /></el-form-item>
        <el-form-item label="电子邮件" prop="email"><el-input v-model="form.email" autocomplete="off" :disabled="saving" /></el-form-item>
        <el-form-item label="账号状态"><el-switch v-model="form.status" :active-value="1" :inactive-value="0" active-text="启用" inactive-text="禁用" :disabled="saving" /></el-form-item>
      </el-form>
      <div slot="footer">
        <el-button :disabled="saving" @click="editorVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </div>
    </el-dialog>
  </main>
</template>

<script>
import userApi from '@/api/userManager'
import paginatedList from '@/mixins/paginatedList'
import FirewallPageHeader from '@/components/FirewallPageHeader'
import FirewallListPanel from '@/components/FirewallListPanel'

const emptyForm = () => ({ id: null, username: '', password: '', phone: '', email: '', status: 1 })

export default {
  name: 'UserManager',
  components: { FirewallPageHeader, FirewallListPanel },
  mixins: [paginatedList((params, config) => userApi.getUserList(params, config), { username: '', phone: '' })],
  data() {
    return {
      username: '', phone: '', form: emptyForm(), editorVisible: false, saving: false, editingId: null, deletingIds: [],
      rules: {
        username: [{ required: true, whitespace: true, message: '请输入用户名', trigger: 'blur' }, { min: 3, max: 50, message: '用户名长度为 3 至 50 字符', trigger: 'blur' }],
        password: [{ required: true, message: '请输入密码', trigger: 'blur' }, { min: 6, max: 16, message: '密码长度为 6 至 16 字符', trigger: 'blur' }],
        email: [{ required: true, type: 'email', message: '请输入有效邮箱', trigger: 'blur' }]
      }
    }
  },
  created() { this.refreshList() },
  methods: {
    search() {
      return this.applyFilters({ username: this.username.trim(), phone: this.phone.trim() })
    },
    resetForm() {
      this.form = emptyForm()
      if (this.$refs.form) this.$refs.form.clearValidate()
    },
    closeEditor(done) { if (!this.saving) done() },
    async openEditor(id) {
      if (this.editingId !== null) return
      if (id == null) {
        this.resetForm()
        this.editorVisible = true
        return
      }
      this.editingId = id
      try {
        const result = await userApi.getUserById(id)
        this.form = { ...emptyForm(), ...result.data, id, status: Number(result.data.status), password: '' }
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
          const payload = { ...this.form }
          if (payload.id != null) delete payload.password
          const result = await userApi.saveUser(payload)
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
          await this.$confirm('确认删除用户 ' + row.username + '？', '删除用户', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
        } catch (cancelled) { return }
        const result = await userApi.deleteUserById(row.id)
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
