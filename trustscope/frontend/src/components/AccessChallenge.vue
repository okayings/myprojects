<script setup>
import { Lock, Timer } from '@element-plus/icons-vue'
defineProps({
  visible: Boolean,
  challenge: String,
  countdown: Number,
  setup: Object,
  setupError: String,
  code: String,
  busy: Boolean,
})
const emit = defineEmits(['update:visible', 'update:code', 'retry', 'retrySetup', 'verify'])
</script>
<template>
  <el-dialog
    :model-value="visible"
    :title="challenge === 'vouch' ? '辅助认证' : 'MFA 动态认证'"
    width="450px"
    :close-on-click-modal="!busy"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @update:model-value="emit('update:visible', $event)"
  >
    <div v-if="challenge === 'vouch'" class="challenge-body">
      <span class="challenge-icon amber"
        ><el-icon :size="30"><Timer /></el-icon
      ></span>
      <h2>{{ countdown }} 秒</h2>
      <p class="muted">联系管理员完成辅助认证后，重新校验当前资源访问。</p>
      <el-button type="primary" :loading="busy" @click="emit('retry')">重新校验</el-button>
    </div>
    <div v-else class="challenge-body">
      <span class="challenge-icon blue"
        ><el-icon :size="30"><Lock /></el-icon
      ></span>
      <p class="muted">请输入认证器中生成的 6 位动态验证码。</p>
      <div v-if="setup" class="mfa-setup">
        <img :src="setup.qr" alt="MFA 绑定二维码" width="176" height="176" />
        <p>手动绑定密钥</p>
        <code>{{ setup.secret }}</code>
      </div>
      <el-alert v-if="setupError" :title="setupError" type="error" :closable="false"
        ><el-button text @click="emit('retrySetup')">重新获取</el-button></el-alert
      ><el-form @submit.prevent="emit('verify')"
        ><el-input
          :model-value="code"
          size="large"
          placeholder="6 位动态验证码"
          maxlength="6"
          inputmode="numeric"
          autocomplete="one-time-code"
          :disabled="busy"
          @update:model-value="emit('update:code', $event)"
        /><el-button type="primary" native-type="submit" :loading="busy"
          >验证身份</el-button
        ></el-form
      >
    </div>
  </el-dialog>
</template>
<style scoped>
.challenge-body {
  display: grid;
  gap: 16px;
  text-align: center;
  justify-items: center;
}
.challenge-icon {
  width: 58px;
  height: 58px;
  border-radius: 16px;
  display: grid;
  place-items: center;
}
.challenge-body .el-form,
.challenge-body .el-button {
  width: 100%;
}
.challenge-body .el-form .el-button {
  margin-top: 13px;
}
.mfa-setup {
  padding: 12px;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  width: 100%;
}
.mfa-setup code {
  overflow-wrap: anywhere;
}
.mfa-setup p {
  font-size: 12px;
  color: #64748b;
}
</style>
