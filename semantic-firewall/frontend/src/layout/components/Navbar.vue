<template>
  <div class="navbar">
    <hamburger :is-active="sidebar.opened" class="hamburger-container" @toggleClick="toggleSideBar" />
    <breadcrumb class="breadcrumb-container" />
    <div class="right-menu">
      <span v-if="demo" class="mode-tag"><i class="el-icon-info" /> 本地演示</span>
      <el-dropdown trigger="click" @command="handleCommand">
        <button type="button" class="account-button">
          <span class="avatar-mark">{{ initial }}</span>
          <span class="account-name">{{ name || '管理员' }}</span>
          <i class="el-icon-arrow-down" />
        </button>
        <el-dropdown-menu slot="dropdown">
          <el-dropdown-item command="logout" icon="el-icon-switch-button">退出登录</el-dropdown-item>
        </el-dropdown-menu>
      </el-dropdown>
    </div>
  </div>
</template>
<script>
import { mapGetters } from 'vuex'
import Breadcrumb from '@/components/Breadcrumb'
import Hamburger from '@/components/Hamburger'

export default {
  components: { Breadcrumb, Hamburger },
  data() { return { demo: process.env.VUE_APP_DEMO === 'true' } },
  computed: {
    ...mapGetters(['sidebar', 'name']),
    initial() { return (this.name || 'A').slice(0, 1).toUpperCase() }
  },
  methods: {
    toggleSideBar() { this.$store.dispatch('app/toggleSideBar') },
    async handleCommand(command) {
      if (command !== 'logout') return
      try {
        await this.$store.dispatch('user/logout')
      } catch (error) {
        await this.$store.dispatch('user/resetToken')
      }
      await this.$store.dispatch('tagsView/delAllViews')
      this.$router.push('/login').catch(() => {})
    }
  }
}
</script>
<style scoped>
.navbar { height:60px; display:flex; align-items:center; border-bottom:1px solid #e3e9ef; background:white; padding-right:24px; gap:8px; }
.hamburger-container { line-height:58px; display:inline-block; cursor:pointer; }
.breadcrumb-container { min-width:0; overflow:hidden; }
.right-menu { margin-left:auto; display:flex; align-items:center; gap:17px; flex-shrink:0; }
.mode-tag { background:#fff3df; border:1px solid #efdbaa; border-radius:6px; color:#805b1e; padding:5px 8px; font-size:12px; }
.account-button { display:flex; align-items:center; gap:8px; border:0; background:transparent; color:#31465e; cursor:pointer; padding:0; }
.avatar-mark { width:33px; height:33px; display:grid; place-items:center; background:#e8f1fb; color:#2165a4; border-radius:50%; font-weight:700; }
.account-name { font-size:13px; }
@media(max-width:650px) { .navbar { padding-right:12px; gap:0; } .right-menu { gap:8px; } .account-name { display:none; } .mode-tag { font-size:11px; } .breadcrumb-container { display:none; } }
</style>
