<script setup>
import { ref, computed, watch, onBeforeUnmount, onMounted } from 'vue'
import { ElMessage, ElMessageBox, ElPagination } from 'element-plus'
import 'element-plus/es/components/pagination/style/css'
import { Plus, Search, Refresh } from '@element-plus/icons-vue'
import {
  getUsers,
  createUser,
  updateUser,
  deleteUser,
  unblockUser,
  getVouches,
  approveVouch,
} from '../../api/identity'
import { errorMessage, isCanceled } from '../../utils/http'
import { usePolling } from '../../composables/usePolling'
import StatusFeedback from '../../components/StatusFeedback.vue'
const rows = ref([])
const total = ref(0)
const directoryTotal = ref(0)
const departmentOptions = ref([])
const page = ref(1)
const pageSize = ref(20)
const search = ref('')
const roleFilter = ref('')
const departmentFilter = ref('')
const roles = [
  { label: '管理员', value: 'admin' },
  { label: '员工', value: 'employee' },
  { label: '承包商', value: 'contractor' },
  { label: '待审批', value: 'pending' },
]
const loading = ref(false)
const loadError = ref('')
const pending = ref([])
const dialog = ref(false)
const editing = ref(false)
const busy = ref(false)
const formRef = ref()
const fresh = () => ({ id: '', role: 'employee', department: 'HR', base_score: 70 })
const form = ref(fresh())
let usersController
let filterTimer
let disposed = false
const departments = computed(() => [...new Set(['IT', 'HR', 'Sales', ...departmentOptions.value])].sort())
const vouches = usePolling(async (signal) => {
  const result = await getVouches({ signal })
  if (!signal.aborted) pending.value = result
}, 5000)
async function loadUsers() {
  clearTimeout(filterTimer)
  usersController?.abort()
  const controller = new AbortController()
  usersController = controller
  loading.value = true
  loadError.value = ''
  try {
    const result = await getUsers({
      signal: controller.signal,
      params: {
        page: page.value, page_size: pageSize.value, q: search.value.trim(),
        role: roleFilter.value, department: departmentFilter.value,
      },
    })
    if (!controller.signal.aborted) {
      rows.value = result.items
      total.value = result.total
      directoryTotal.value = result.directory_total
      departmentOptions.value = result.departments
      page.value = result.page
    }
  } catch (error) {
    if (!isCanceled(error)) loadError.value = errorMessage(error)
  } finally {
    if (usersController === controller) loading.value = false
  }
}
function changePage(value) {
  if (value === page.value) return
  page.value = value
  loadUsers()
}
function changePageSize(value) {
  pageSize.value = value
  page.value = 1
  loadUsers()
}
watch([search, roleFilter, departmentFilter], () => {
  page.value = 1
  clearTimeout(filterTimer)
  usersController?.abort()
  loading.value = true
  filterTimer = setTimeout(loadUsers, 200)
}, { flush: 'sync' })
onMounted(loadUsers)
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(filterTimer)
  usersController?.abort()
})
function open(user) {
  editing.value = Boolean(user)
  form.value = user
    ? { id: user.id, role: user.role, department: user.department, base_score: user.base_score }
    : fresh()
  dialog.value = true
}
async function mutate(operation, message, after) {
  if (busy.value) return
  busy.value = true
  try {
    await operation()
    ElMessage.success(message)
    if (!disposed) await after?.()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    busy.value = false
  }
}
async function save() {
  if (busy.value || !(await formRef.value.validate().catch(() => false))) return
  const payload = { ...form.value, id: form.value.id.trim() }
  const isNew = !editing.value
  await mutate(
    () => (editing.value ? updateUser(payload.id, payload) : createUser(payload)),
    '身份已保存',
    async () => {
      dialog.value = false
      // Show a newly added identity regardless of its sort position in the directory.
      if (isNew) {
        roleFilter.value = ''
        departmentFilter.value = ''
        search.value = payload.id
        page.value = 1
      }
      await loadUsers()
    }
  )
}
async function confirmMutation(id, action) {
  try {
    await ElMessageBox.confirm(
      action === 'delete'
        ? '确定删除身份 ' + id + '？'
        : '确定解除 ' + id + ' 的风险状态并重置信任分？',
      '确认操作',
      { type: 'warning', confirmButtonText: '确定', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  await mutate(
    () => (action === 'delete' ? deleteUser(id) : unblockUser(id)),
    action === 'delete' ? '身份已删除' : '风险状态已解除',
    loadUsers
  )
}
async function approve(id) {
  vouches.pause()
  try {
    await mutate(() => approveVouch(id), '辅助认证已提交')
  } finally {
    vouches.resume()
  }
}
const rules = {
  id: [{ required: true, whitespace: true, message: '请输入账号 ID' }],
  role: [{ required: true, message: '请选择角色' }],
  department: [{ required: true, message: '请选择部门' }],
  base_score: [{ required: true, type: 'number', min: 0, max: 100, message: '初始分必须为 0–100' }],
}
</script>
<template>
  <section class="page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">IDENTITY MANAGEMENT</p>
        <h1>身份管理</h1>
        <p>管理身份库属性，处理辅助认证与风险解封。</p>
      </div>
      <el-button
        type="primary"
        :icon="Plus"
        :disabled="busy || loading || !!loadError"
        @click="open()"
        >新增身份</el-button
      >
    </div>
    <div class="stack">
      <article class="panel">
        <div class="panel-head">
          <div>
            <h2>身份目录</h2>
            <p>共 {{ directoryTotal }} 个身份 · 匹配 {{ total }} 条记录</p>
          </div>
          <el-button :icon="Refresh" :loading="loading" :disabled="busy" @click="loadUsers"
            >刷新</el-button
          >
        </div>
        <div class="panel-body">
          <div class="toolbar">
            <el-input
              v-model="search"
              :prefix-icon="Search"
              clearable
              placeholder="搜索账号、角色、部门"
            /><el-select v-model="roleFilter" clearable placeholder="全部角色" class="filter"
              ><el-option v-for="role in roles" :key="role.value" v-bind="role"
            /></el-select>
            <el-select v-model="departmentFilter" clearable filterable placeholder="全部部门" class="filter">
              <el-option v-for="dept in departmentOptions" :key="dept" :label="dept" :value="dept" />
            </el-select>
          </div>
          <el-alert v-if="loadError" :title="loadError" type="error" show-icon :closable="false" />
          <el-table :data="rows" v-loading="loading" max-height="620" empty-text="暂无匹配身份"
            ><el-table-column prop="id" label="身份标识" min-width="145"
              ><template #default="{ row }"
                ><div class="identity-cell">
                  <span class="identity-avatar">{{ String(row.id).slice(0, 2).toUpperCase() }}</span
                  ><div class="identity-name"><b>{{ row.id }}</b><small v-if="row.id.startsWith('SYN-')">合成身份</small></div>
                </div></template
              ></el-table-column
            ><el-table-column label="角色" min-width="110"
              ><template #default="{ row }"
                ><el-tag :type="row.role === 'admin' ? 'primary' : 'info'" effect="light">{{
                  row.role
                }}</el-tag></template
              ></el-table-column
            ><el-table-column prop="department" label="部门" min-width="100" /><el-table-column
              label="初始信任分"
              min-width="125"
              ><template #default="{ row }"
                ><span>{{ row.base_score ?? '—' }}</span
                ><el-progress
                  v-if="Number.isFinite(Number(row.base_score)) && row.base_score !== null"
                  :percentage="Math.max(0, Math.min(100, Number(row.base_score)))"
                  :show-text="false"
                  :stroke-width="5" /></template></el-table-column
            ><el-table-column label="操作" width="215"
              ><template #default="{ row }"
                ><div class="row-actions">
                  <el-button
                    size="small"
                    type="primary"
                    link
                    :disabled="busy || loading"
                    @click="open(row)"
                    >编辑</el-button
                  ><el-button
                    size="small"
                    type="success"
                    link
                    :disabled="busy || loading"
                    @click="confirmMutation(row.id, 'unblock')"
                    >解封</el-button
                  ><el-button
                    size="small"
                    type="danger"
                    link
                    :disabled="busy || loading"
                    @click="confirmMutation(row.id, 'delete')"
                    >删除</el-button
                  >
                </div></template
              ></el-table-column
            ></el-table
          >
          <div class="directory-pagination">
            <span class="muted">显示 {{ total ? (page - 1) * pageSize + 1 : 0 }}–{{ Math.min(page * pageSize, total) }} / {{ total }}</span>
            <el-pagination
              :current-page="page"
              :page-size="pageSize"
              :total="total"
              :pager-count="5"
              :disabled="loading || busy"
              background
              layout="prev, pager, next"
              @current-change="changePage"
            />
            <el-select :model-value="pageSize" :disabled="loading || busy" class="page-size-select" aria-label="每页数量" @change="changePageSize">
              <el-option v-for="size in [20, 50, 100]" :key="size" :label="size + ' 条/页'" :value="size" />
            </el-select>
          </div>
        </div>
      </article>
      <article class="panel">
        <div class="panel-head">
          <div>
            <h2>
              辅助认证请求
              <el-tag v-if="pending.length" type="warning">{{ pending.length }} 待处理</el-tag>
            </h2>
            <p>审核由资源访问触发的辅助认证请求。</p>
          </div>
          <StatusFeedback
            :error="vouches.error.value"
            :loading="vouches.loading.value"
            :updated-at="vouches.updatedAt.value"
            @retry="vouches.refresh"
          />
        </div>
        <div class="panel-body">
          <el-table :data="pending" empty-text="当前无待处理的辅助认证请求"
            ><el-table-column prop="user_id" label="请求方" min-width="120" /><el-table-column
              label="请求时间"
              min-width="170"
              ><template #default="{ row }">{{
                new Date(row.timestamp * 1000).toLocaleString('zh-CN')
              }}</template></el-table-column
            ><el-table-column label="操作" min-width="120"
              ><template #default="{ row }"
                ><el-button
                  type="primary"
                  size="small"
                  :disabled="busy"
                  @click="approve(row.user_id)"
                  >辅助认证</el-button
                ></template
              ></el-table-column
            ></el-table
          >
        </div>
      </article>
    </div>
    <el-dialog
      v-model="dialog"
      :title="editing ? '编辑身份' : '新增身份'"
      width="480px"
      :close-on-click-modal="!busy"
      :close-on-press-escape="!busy"
      :show-close="!busy"
      destroy-on-close
      ><el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        :disabled="busy"
        @submit.prevent="save"
        ><el-form-item label="账号 ID" prop="id"
          ><el-input v-model="form.id" :disabled="editing" /></el-form-item
        ><el-form-item label="基础角色" prop="role"
          ><el-select v-model="form.role"
            ><el-option v-for="role in roles" :key="role.value" v-bind="role" /></el-select></el-form-item
        ><el-form-item label="部门" prop="department"
          ><el-select v-model="form.department" allow-create filterable
            ><el-option
              v-for="dept in departments"
              :key="dept"
              :label="dept"
              :value="dept" /></el-select></el-form-item
        ><el-form-item label="初始信任分" prop="base_score"
          ><el-input-number v-model="form.base_score" :min="0" :max="100"
        /></el-form-item>
        <div class="form-actions">
          <el-button :disabled="busy" @click="dialog = false">取消</el-button
          ><el-button type="primary" native-type="submit" :loading="busy">保存身份</el-button>
        </div></el-form
      ></el-dialog
    >
  </section>
</template>
<style scoped>
.filter {
  width: 170px;
}
.identity-cell {
  display: flex;
  align-items: center;
  gap: 10px;
}
.identity-name {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.identity-name small {
  color: #64748b;
  font-size: 11px;
}
.directory-pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  padding-top: 18px;
}
.directory-pagination > span {
  margin-right: auto;
}
.directory-pagination .page-size-select {
  width: 104px;
}
.identity-avatar {
  background: #eff6ff;
  color: #2563eb;
  border-radius: 8px;
  width: 32px;
  height: 32px;
  display: grid;
  place-items: center;
  flex: none;
  font-size: 11px;
  font-weight: 700;
}
.el-progress {
  max-width: 90px;
  margin-top: 6px;
}
.el-select {
  width: 100%;
}
.toolbar .filter {
  width: 165px;
}
</style>
