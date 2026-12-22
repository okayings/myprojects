<template>
  <main class="login-page">
    <el-form ref="loginForm" :model="form" :rules="rules" class="login-form" label-position="top" @submit.native.prevent="handleLogin">
      <div class="login-heading">
        <div class="login-mark"><svg-icon icon-class="ai" /></div>
        <h2>数据库防火墙可视化管理系统</h2>
        <p>语义剑网 · Semantic Database Firewall</p>
      </div>
      <div v-if="demo" class="login-demo-note"><i class="el-icon-info" /> 本地演示模式 · 数据与 AI 规则生成均为模拟</div>
      <el-form-item label="用户名" prop="username">
        <el-input v-model="form.username" placeholder="请输入用户名" prefix-icon="el-icon-user" autocomplete="username" />
      </el-form-item>
      <el-form-item label="密码" prop="password">
        <el-input v-model="form.password" type="password" show-password placeholder="请输入密码" prefix-icon="el-icon-lock" autocomplete="current-password" @keyup.enter.native="handleLogin" />
      </el-form-item>
      <el-button type="primary" native-type="submit" :loading="loading" class="login-submit">登录</el-button>
      <div v-if="demo" class="login-demo-account">
        <span>演示账号 admin / demo123</span>
        <el-button type="text" @click="fillDemo">填入演示账号</el-button>
      </div>
    </el-form>
  </main>
</template>
<script>
import { validUsername } from '@/utils/validate'

export default {
  name: 'Login',
  data() {
    return {
      form: { username: '', password: '' },
      rules: {
        username: [{ required: true, trigger: 'blur', validator: (rule, value, callback) => validUsername(value) ? callback() : callback(new Error('请输入 1 至 50 字符的用户名')) }],
        password: [{ required: true, message: '请输入密码', trigger: 'blur' }, { min: 6, message: '密码不能少于 6 位', trigger: 'blur' }]
      },
      loading: false,
      demo: process.env.VUE_APP_DEMO === 'true'
    }
  },
  methods: {
    fillDemo() { this.form = { username: 'admin', password: 'demo123' } },
    handleLogin() {
      if (this.loading) return
      this.$refs.loginForm.validate(async valid => {
        if (!valid || this.loading) return
        this.loading = true
        try {
          await this.$store.dispatch('user/login', this.form)
          const redirect = this.$route.query.redirect
          const target = typeof redirect === 'string' && redirect.startsWith('/') && !redirect.startsWith('//') && !redirect.startsWith('/login') ? redirect : '/dashboard'
          this.$router.push(target).catch(() => {})
        } catch (error) {
          // The request layer displays the error.
        } finally {
          this.loading = false
        }
      })
    }
  }
}
</script>
<style lang="scss" scoped>
.login-page {
  min-height:100vh;
  display:grid;
  place-items:center;
  padding:30px 20px;
  background:linear-gradient(90deg,rgba(5,15,31,.24),rgba(5,15,31,.27)), url("../../assets/bg.webp") center center / cover no-repeat;
}
.login-form {
  width:100%;
  max-width:490px;
  border:1px solid rgba(175,193,214,.28);
  border-radius:9px;
  background:rgba(39,53,70,.93);
  padding:35px 41px 26px;
  box-shadow:0 18px 56px rgba(0,0,0,.36);
  color:#f1f5fa;
}
.login-heading { text-align:center; margin-bottom:27px; }
.login-mark { display:inline-grid; place-items:center; width:48px; height:48px; background:#409eff24; border:1px solid #579ee587; border-radius:8px; color:#a5d3ff; font-size:26px; margin-bottom:11px; }
.login-heading h2 { font-size:23px; line-height:1.5; margin:0 0 5px; font-weight:650; }
.login-heading p { margin:0; font-size:12px; color:#b4c8dc; }
.login-form ::v-deep .el-form-item__label { color:#e5ebf2; }
.login-form ::v-deep .el-input__inner { height:43px; background:#202e3b; border:1px solid #526579; color:#f1f5fa; border-radius:4px; }
.login-form ::v-deep .el-input__inner:focus { border-color:#409EFF; }
.login-form ::v-deep .el-input__inner::placeholder { color:#9bacc0; }
.login-form ::v-deep .el-input__prefix { color:#abbdd0; }
.login-form ::v-deep .el-form-item__error { color:#ffb2a7; }
.login-submit { width:100%; height:43px; margin-top:8px; font-weight:600; letter-spacing:2px; }
.login-demo-note { font-size:12px; color:#ffe2ac; background:#9a70283b; border:1px solid #c397475e; border-radius:4px; margin-bottom:21px; padding:9px 10px; line-height:1.5; }
.login-demo-account { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; font-size:12px; margin-top:12px; color:#b1c1d1; }
.login-demo-account .el-button { color:#a3d1ff; }
@media(max-width:550px) { .login-form { padding:27px 23px 19px; } .login-heading h2 { font-size:20px; } }
</style>
