<script setup>
import { reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  User,
  Lock,
  ArrowRight,
  CircleCheck,
  Connection,
  DataAnalysis,
} from '@element-plus/icons-vue'
import BrandMark from '../components/BrandMark.vue'
import DemoBanner from '../components/DemoBanner.vue'
import { login, register } from '../api/auth'
import { demoMode, errorMessage } from '../utils/http'
import { setSession, homeRoute } from '../utils/session'

const router = useRouter()
const isLogin = ref(true)
const loading = ref(false)
const formRef = ref()
const form = reactive({ id: '', password: '' })
const error = ref('')
const rules = {
  id: [{ required: true, whitespace: true, message: '请输入账号', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}
function toggleMode() {
  if (loading.value) return
  isLogin.value = !isLogin.value
  error.value = ''
  formRef.value?.resetFields()
}
async function submit() {
  if (loading.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid || loading.value) return
  loading.value = true
  error.value = ''
  try {
    const payload = { id: form.id.trim(), password: form.password }
    const data = await (isLogin.value ? login(payload) : register(payload))
    if (data.status !== 'success') throw new Error(data.error || data.message || '操作失败')
    if (isLogin.value) {
      setSession(data)
      ElMessage.success('登录成功')
      router.replace(homeRoute())
    } else {
      ElMessage.success(data.message || '注册成功，请登录')
      isLogin.value = true
      form.password = ''
    }
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    loading.value = false
  }
}
</script>
<template>
  <div class="login-shell">
    <section class="login-brand-side">
      <BrandMark />
      <div class="brand-copy">
        <div class="brand-kicker"><span></span> ZERO TRUST SECURITY</div>
        <h1>持续验证<br /><em>动态信任。</em></h1>
        <p>统一身份、设备和访问策略，在每次资源访问时评估信任状态。</p>
        <div class="security-visual" aria-hidden="true">
          <div class="orbit orbit-outer"></div>
          <div class="orbit orbit-inner"></div>
          <div class="visual-center">
            <el-icon :size="46"><Lock /></el-icon>
          </div>
          <div class="visual-node n1">
            <el-icon><User /></el-icon> 身份
          </div>
          <div class="visual-node n2">
            <el-icon><Connection /></el-icon> 网络
          </div>
          <div class="visual-node n3">
            <el-icon><DataAnalysis /></el-icon> 设备
          </div>
          <div class="visual-node n4">
            <el-icon><CircleCheck /></el-icon> 行为
          </div>
        </div>
      </div>
      <small class="brand-foot">TrustScope · Identity & Access Management</small>
    </section>
    <section class="login-form-side">
      <DemoBanner />
      <div class="login-form">
        <div class="mobile-brand"><BrandMark /></div>
        <p class="eyebrow">IDENTITY GATEWAY</p>
        <h1>{{ isLogin ? '欢迎回来' : '创建身份账号' }}</h1>
        <p class="login-intro">
          {{ isLogin ? '验证你的身份，安全进入 TrustScope。' : '注册账号以申请访问系统资源。' }}
        </p>
        <el-alert
          v-if="error"
          :title="error"
          type="error"
          show-icon
          :closable="false"
          class="login-error"
        />
        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          :disabled="loading"
          @submit.prevent="submit"
        >
          <el-form-item label="账号 ID" prop="id"
            ><el-input
              v-model="form.id"
              :prefix-icon="User"
              placeholder="输入账号 ID"
              size="large"
              autocomplete="username"
          /></el-form-item>
          <el-form-item label="密码" prop="password"
            ><el-input
              v-model="form.password"
              :prefix-icon="Lock"
              placeholder="输入访问密码"
              type="password"
              show-password
              size="large"
              :autocomplete="isLogin ? 'current-password' : 'new-password'"
          /></el-form-item>
          <el-button
            class="submit"
            type="primary"
            size="large"
            native-type="submit"
            :loading="loading"
            >{{ isLogin ? '安全登录' : '提交注册' }} <el-icon><ArrowRight /></el-icon
          ></el-button>
        </el-form>
        <div class="mode-switch">
          {{ isLogin ? '还没有账号？' : '已有账号？' }}
          <el-button type="primary" link :disabled="loading" @click="toggleMode">{{
            isLogin ? '申请注册' : '返回登录'
          }}</el-button>
        </div>
        <div v-if="demoMode" class="demo-credentials">
          <b>本地演示账号</b><span>管理员 admin / demo123</span
          ><span>普通用户 employee / demo123</span>
        </div>
        <div class="login-note">
          <el-icon><Lock /></el-icon> 身份验证由 API 服务处理
        </div>
      </div>
    </section>
  </div>
</template>
<style scoped>
.login-shell {
  min-height: 100vh;
  display: grid;
  grid-template-columns: minmax(370px, 47%) 1fr;
}
.login-brand-side {
  background: radial-gradient(ellipse at 65% 62%, #1d3e6a 0%, #142641 36%, #0f172a 70%);
  color: white;
  padding: 48px clamp(32px, 5vw, 76px) 30px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  overflow: hidden;
  min-height: 100vh;
}
.brand-copy {
  margin: 44px 0 28px;
}
.brand-kicker {
  color: #93c5fd;
  font-size: 11px;
  letter-spacing: 2px;
  font-weight: 700;
  display: flex;
  align-items: center;
  gap: 10px;
}
.brand-kicker span {
  width: 20px;
  height: 2px;
  background: #60a5fa;
}
.brand-copy h1 {
  font-size: clamp(43px, 5vw, 70px);
  line-height: 1.16;
  letter-spacing: -0.06em;
  margin: 20px 0;
}
.brand-copy h1 em {
  color: #7db5ff;
  font-style: normal;
}
.brand-copy p {
  color: #a8bad5;
  max-width: 360px;
  font-size: 16px;
}
.security-visual {
  height: 260px;
  max-width: 410px;
  position: relative;
  margin: 32px auto 0;
}
.orbit {
  position: absolute;
  border: 1px solid #5277a85c;
  border-radius: 50%;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
}
.orbit-outer {
  width: 235px;
  height: 235px;
}
.orbit-inner {
  width: 164px;
  height: 164px;
  border-style: dashed;
}
.visual-center {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: 92px;
  height: 92px;
  background: #2563eb;
  border: 1px solid #83afff;
  border-radius: 26px;
  display: grid;
  place-items: center;
  box-shadow: 0 0 45px #2563eb77;
}
.visual-node {
  position: absolute;
  display: flex;
  align-items: center;
  gap: 7px;
  color: #dbeafe;
  background: #203a60;
  border: 1px solid #426999;
  border-radius: 10px;
  padding: 12px;
  font-size: 12px;
}
.n1 {
  top: 6%;
  left: 12%;
}
.n2 {
  top: 12%;
  right: 7%;
}
.n3 {
  bottom: 9%;
  left: 7%;
}
.n4 {
  bottom: 9%;
  right: 10%;
}
.brand-foot {
  color: #91a4bf;
  font-size: 12px;
}
.login-form-side {
  background: white;
  display: flex;
  flex-direction: column;
}
.login-form {
  width: min(100%, 440px);
  padding: 42px 28px;
  margin: auto;
}
.login-form h1 {
  font-size: 36px;
  letter-spacing: -1.5px;
}
.login-intro {
  color: #64748b;
  margin: 12px 0 30px;
  font-size: 15px;
}
.login-form .el-form-item {
  margin-bottom: 25px;
}
.submit {
  width: 100%;
  height: 47px;
  margin-top: 6px;
}
.submit .el-icon {
  margin-left: 10px;
}
.mode-switch {
  text-align: center;
  font-size: 14px;
  margin: 23px 0;
  color: #64748b;
}
.login-note {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  border-top: 1px solid #e2e8f0;
  padding-top: 19px;
  color: #94a3b8;
  font-size: 12px;
}
.login-error {
  margin-bottom: 22px;
}
.demo-credentials {
  display: grid;
  gap: 5px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px 15px;
  font-size: 12px;
  color: #64748b;
  margin-bottom: 20px;
}
.mobile-brand {
  display: none;
  color: #17263e;
  margin-bottom: 32px;
}
@media (max-width: 760px) {
  .login-shell {
    display: block;
  }
  .login-brand-side {
    display: none;
  }
  .login-form-side {
    min-height: 100vh;
  }
  .mobile-brand {
    display: block;
  }
  .login-form {
    padding: 28px 24px;
  }
}
</style>
