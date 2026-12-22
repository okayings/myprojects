<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { Plus, Refresh, Delete } from '@element-plus/icons-vue'
import { getAHP, saveAHP, getAttributes, saveAttributes } from '../../api/policy'
import { errorMessage, isCanceled } from '../../utils/http'
const pairs = [
  { factor_row: 'role', factor_col: 'dept', label: '角色 / 部门' },
  { factor_row: 'role', factor_col: 'history', label: '角色 / 历史' },
  { factor_row: 'dept', factor_col: 'history', label: '部门 / 历史' },
]
const ahp = ref([])
const attributes = ref([])
const ahpError = ref('')
const attributeError = ref('')
const ahpReady = ref(false)
const attributeReady = ref(false)
const loading = ref(false)
const saving = ref('')
let controller
async function load() {
  if (loading.value || saving.value) return
  controller = new AbortController()
  const signal = controller.signal
  loading.value = true
  ahpError.value = ''
  attributeError.value = ''
  const [a, b] = await Promise.allSettled([getAHP({ signal }), getAttributes({ signal })])
  if (signal.aborted) return
  if (a.status === 'fulfilled') {
    ahp.value = pairs.map((pair) => ({
      ...pair,
      weight_value:
        a.value.find(
          (row) => row.factor_row === pair.factor_row && row.factor_col === pair.factor_col
        )?.weight_value ?? undefined,
    }))
    ahpReady.value = true
  } else if (!isCanceled(a.reason)) {
    ahpError.value = errorMessage(a.reason)
    ahpReady.value = false
  }
  if (b.status === 'fulfilled') {
    attributes.value = b.value.map((row) => ({ ...row, score: Number(row.score) }))
    attributeReady.value = true
  } else if (!isCanceled(b.reason)) {
    attributeError.value = errorMessage(b.reason)
    attributeReady.value = false
  }
  loading.value = false
}
onMounted(load)
onBeforeUnmount(() => controller?.abort())
function add() {
  attributes.value.push({ attribute_type: '', attribute_value: '', score: 60 })
}
async function save(kind) {
  if (saving.value || loading.value) return
  const isAHP = kind === 'ahp'
  const valid = isAHP
    ? ahp.value.every((row) => Number.isFinite(row.weight_value) && row.weight_value > 0)
    : attributes.value.every(
        (row) =>
          row.attribute_type?.trim() &&
          row.attribute_value?.trim() &&
          Number.isFinite(row.score) &&
          row.score >= 0 &&
          row.score <= 100
      )
  if (!valid)
    return ElMessage.warning(isAHP ? '请输入有效的正数权重' : '请补全属性与 0–100 范围内的赋分')
  if (
    !isAHP &&
    new Set(
      attributes.value.map((row) =>
        JSON.stringify([row.attribute_type.trim(), row.attribute_value.trim()])
      )
    ).size !== attributes.value.length
  )
    return ElMessage.warning('存在重复属性规则')
  saving.value = kind
  try {
    const result = isAHP
      ? await saveAHP(
          ahp.value.map(({ factor_row, factor_col, weight_value }) => ({
            factor_row,
            factor_col,
            weight_value,
          }))
        )
      : await saveAttributes(
          attributes.value.map((row) => ({
            ...row,
            attribute_type: row.attribute_type.trim(),
            attribute_value: row.attribute_value.trim(),
          }))
        )
    ElMessage.success(result.message || '策略保存成功')
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    saving.value = ''
  }
}
</script>
<template>
  <section class="page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">TRUST POLICIES</p>
        <h1>信任策略</h1>
        <p>配置 AHP 层次分析权重及 ABAC 属性赋分规则。</p>
      </div>
      <el-button :icon="Refresh" :loading="loading" :disabled="!!saving" @click="load"
        >重新加载</el-button
      >
    </div>
    <div class="equal-grid">
      <article class="panel">
        <div class="panel-head">
          <div>
            <h2>AHP 权重矩阵</h2>
            <p>配置角色、部门、历史因素的相对重要程度。</p>
          </div>
          <el-tag effect="plain">AHP</el-tag>
        </div>
        <div class="panel-body" v-loading="loading">
          <el-alert v-if="ahpError" :title="ahpError" type="error" :closable="false" show-icon />
          <el-form
            label-position="top"
            novalidate
            :disabled="!ahpReady || !!saving"
            @submit.prevent="save('ahp')"
            ><div class="weight-item" v-for="pair in ahp" :key="pair.label">
              <el-form-item :label="pair.label"
                ><el-input-number
                  v-model="pair.weight_value"
                  :step="0.1"
                  :min="0.01"
                  :precision="2"
              /></el-form-item>
            </div>
            <p class="muted policy-note">提交后由后端校验矩阵并处理信任度计算。</p>
            <el-button
              type="primary"
              native-type="submit"
              :loading="saving === 'ahp'"
              :disabled="!ahpReady || !!saving"
              >保存 AHP 权重</el-button
            ></el-form
          >
        </div>
      </article>
      <article class="panel">
        <div class="panel-head">
          <div>
            <h2>ABAC 属性赋分</h2>
            <p>设置属性类型与属性值对应的信任分。</p>
          </div>
          <el-button
            :icon="Plus"
            :disabled="!attributeReady || loading || !!saving"
            plain
            @click="add"
            >新增规则</el-button
          >
        </div>
        <div class="panel-body" v-loading="loading">
          <el-alert
            v-if="attributeError"
            :title="attributeError"
            type="error"
            :closable="false"
            show-icon
          />
          <el-table :data="attributes" empty-text="暂无属性规则"
            ><el-table-column label="属性类型" min-width="108"
              ><template #default="{ row }"
                ><el-input
                  v-model="row.attribute_type"
                  :disabled="!!saving"
                  placeholder="role" /></template></el-table-column
            ><el-table-column label="属性值" min-width="108"
              ><template #default="{ row }"
                ><el-input
                  v-model="row.attribute_value"
                  :disabled="!!saving"
                  placeholder="employee" /></template></el-table-column
            ><el-table-column label="赋分" width="104"
              ><template #default="{ row }"
                ><el-input-number
                  v-model="row.score"
                  :controls="false"
                  :min="0"
                  :max="100"
                  :disabled="!!saving"
                  class="score-input" /></template></el-table-column
            ><el-table-column label="操作" width="65"
              ><template #default="{ $index }"
                ><el-button
                  :icon="Delete"
                  type="danger"
                  link
                  :disabled="!!saving"
                  aria-label="删除规则"
                  @click="attributes.splice($index, 1)" /></template></el-table-column
          ></el-table>
          <p class="muted policy-note">修改仅在保存后提交给服务端。</p>
          <el-button
            type="primary"
            :disabled="!attributeReady || !!saving"
            :loading="saving === 'abac'"
            @click="save('abac')"
            >保存全局规则</el-button
          >
        </div>
      </article>
    </div>
  </section>
</template>
<style scoped>
.weight-item {
  background: #f8fafc;
  border-radius: 9px;
  border: 1px solid #edf1f6;
  padding: 14px 16px;
  margin-bottom: 13px;
}
.weight-item .el-form-item {
  margin: 0;
}
.weight-item .el-input-number {
  width: 100%;
  max-width: 220px;
}
.score-input {
  width: 80px;
}
.policy-note {
  font-size: 13px;
  margin: 19px 0 15px;
}
</style>
