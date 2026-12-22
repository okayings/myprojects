<template>
  <el-dialog
    :title="form.id == null ? '新增防护规则' : '编辑防护规则'"
    :visible="visible"
    :close-on-click-modal="false"
    :close-on-press-escape="!saving"
    :before-close="closeDialog"
    width="min(640px, 94vw)"
    append-to-body
    @open="initialize"
  >
    <el-form ref="form" :model="form" :rules="rules" label-position="top">
      <el-form-item label="SQL 语句" prop="sqlText">
        <el-input v-model="form.sqlText" type="textarea" :rows="3" placeholder="输入需要分析的 SQL" :disabled="saving" />
      </el-form-item>
      <div class="rule-generate">
        <div>
          <strong>AI 辅助规则生成</strong>
          <p>{{ demo ? '本地演示通过示例匹配生成规则，供流程验证。' : '调用后端生成匹配表达式与攻击类型，请检查后保存。' }}</p>
        </div>
        <el-button type="primary" plain icon="el-icon-magic-stick" :loading="generating" :disabled="saving" @click="generate">生成规则</el-button>
      </div>
      <el-form-item label="规则表达式" prop="rule">
        <el-input v-model="form.rule" type="textarea" :rows="2" placeholder="正则表达式" :disabled="saving || generating" />
      </el-form-item>
      <el-form-item label="注入类型" prop="injectType">
        <el-select v-model="form.injectType" placeholder="选择注入类型" filterable :disabled="saving || generating" style="width: 100%">
          <el-option v-for="type in types" :key="type.key" :value="type.key" :label="type.label + ' · ' + type.key" />
          <el-option v-if="form.injectType && !types.some(type => type.key === form.injectType)" :value="form.injectType" :label="form.injectType" />
        </el-select>
      </el-form-item>
      <div class="rule-check">
        <el-button size="small" icon="el-icon-check" :loading="checking" :disabled="saving || generating" @click="check">校验匹配</el-button>
        <el-tag v-if="checkResult" :type="checkResult.type" size="small" effect="plain">{{ checkResult.text }}</el-tag>
      </div>
      <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="editor-error" />
    </el-form>
    <div slot="footer" class="dialog-footer">
      <el-button :disabled="saving" @click="closeDialog()">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="generating" @click="save">保存规则</el-button>
    </div>
  </el-dialog>
</template>

<script>
import ruleApi from '@/api/ruleManager'
import { ATTACK_TYPES } from '@/utils/attackStats'

const emptyForm = () => ({ id: null, rule: '', injectType: '', sqlText: '' })

export default {
  name: 'RuleEditor',
  props: { visible: Boolean, initialRule: { type: Object, default: () => ({}) } },
  data() {
    return {
      form: emptyForm(),
      types: ATTACK_TYPES,
      demo: process.env.VUE_APP_DEMO === 'true',
      generating: false,
      saving: false,
      checking: false,
      error: '',
      checkResult: null,
      rules: {
        rule: [{ required: true, message: '请输入规则表达式', trigger: 'blur' }, { max: 500, message: '表达式最多 500 字符', trigger: 'blur' }],
        injectType: [{ required: true, message: '请选择注入类型', trigger: 'change' }]
      }
    }
  },
  watch: {
    'form.rule'() { this.checkResult = null },
    'form.sqlText'() { this.checkResult = null }
  },
  beforeDestroy() {
    this._editorVersion = (this._editorVersion || 0) + 1
    this.stopWorker()
  },
  methods: {
    initialize() {
      this._editorVersion = (this._editorVersion || 0) + 1
      this.form = { ...emptyForm(), ...this.initialRule }
      this.generating = false
      this.saving = false
      this.error = ''
      this.checkResult = null
      this.$nextTick(() => this.$refs.form && this.$refs.form.clearValidate())
    },
    closeDialog(done) {
      if (this.saving) return
      this._editorVersion += 1
      this.stopWorker()
      if (typeof done === 'function') done()
      this.$emit('update:visible', false)
    },
    async generate() {
      if (this.generating) return
      const sql = this.form.sqlText.trim()
      if (!sql) {
        this.$message.warning('请先输入 SQL 语句')
        return
      }
      const version = this._editorVersion
      this.generating = true
      this.error = ''
      try {
        const result = await ruleApi.createRuleByAI(sql)
        if (version !== this._editorVersion || !this.visible) return
        if (sql !== this.form.sqlText.trim()) {
          this.error = 'SQL 已变化，请重新生成。'
          return
        }
        const { regex, injectionType } = result.data || {}
        if (typeof regex !== 'string' || !regex || !injectionType) throw new Error('规则生成响应缺少必要字段')
        this.form.rule = regex
        this.form.injectType = injectionType
        this.$message.success('已生成候选规则，请检查后保存')
        this.$nextTick(() => this.$refs.form && this.$refs.form.clearValidate())
      } catch (error) {
        if (version === this._editorVersion) this.error = error.message || '生成规则失败'
      } finally {
        if (version === this._editorVersion) this.generating = false
      }
    },
    stopWorker() {
      if (this._worker) this._worker.terminate()
      clearTimeout(this._workerTimeout)
      this._worker = null
      this.checking = false
    },
    check() {
      if (!this.form.rule || !this.form.sqlText) {
        this.$message.warning('请输入规则及测试 SQL')
        return
      }
      if (this.form.rule.length > 500 || this.form.sqlText.length > 20000) {
        this.$message.warning('测试文本过长')
        return
      }
      this.stopWorker()
      this.checking = true
      const rule = this.form.rule
      const sql = this.form.sqlText
      try {
        const worker = new Worker(process.env.BASE_URL + 'regex-check.worker.js')
        this._worker = worker
        const finish = result => {
          this.stopWorker()
          if (rule === this.form.rule && sql === this.form.sqlText) this.checkResult = result
        }
        worker.onmessage = event => {
          if (event.data.error) finish({ type: 'danger', text: '表达式无效' })
          else finish({ type: event.data.matched ? 'success' : 'warning', text: event.data.matched ? '匹配成功' : '未匹配' })
        }
        worker.onerror = () => finish({ type: 'danger', text: '无法运行校验' })
        this._workerTimeout = setTimeout(() => finish({ type: 'warning', text: '校验超时' }), 1000)
        worker.postMessage({ rule, sql })
      } catch (error) {
        this.stopWorker()
        this.checkResult = { type: 'danger', text: '无法运行校验' }
      }
    },
    save() {
      if (this.saving || this.generating) return
      this.$refs.form.validate(async valid => {
        if (!valid || this.saving) return
        this.saving = true
        this.error = ''
        try {
          const result = await ruleApi.saverule({ ...this.form })
          this.$message.success(result.message || '规则已保存')
          this.$emit('saved')
          this.$emit('update:visible', false)
        } catch (error) {
          this.error = error.message || '保存失败，请重试'
        } finally {
          this.saving = false
        }
      })
    }
  }
}
</script>

<style scoped>
.rule-generate { display:flex; align-items:center; justify-content:space-between; gap:14px; border:1px solid #d6e5f5; background:#f2f7fd; padding:14px; border-radius:10px; margin-bottom:18px; }
.rule-generate strong { color:#255a96; font-size:14px; }
.rule-generate p { color:#61778d; font-size:12px; margin:6px 0 0; line-height:1.5; }
.rule-check { display:flex; align-items:center; gap:12px; }
.editor-error { margin-top:14px; }
</style>
