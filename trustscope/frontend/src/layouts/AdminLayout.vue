<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Odometer,
  User,
  SetUp,
  Connection,
  SwitchButton,
  Fold,
  Expand,
} from '@element-plus/icons-vue'
import BrandMark from '../components/BrandMark.vue'
import DemoBanner from '../components/DemoBanner.vue'
import { session, clearSession } from '../utils/session'
const router = useRouter()
const route = useRoute()
const mobileOpen = ref(false)
const nav = [
  { to: '/admin', label: '安全概览', icon: Odometer },
  { to: '/admin/identities', label: '身份管理', icon: User },
  { to: '/admin/policies', label: '信任策略', icon: SetUp },
]
const title = computed(() => route.meta.title)
watch(
  () => route.fullPath,
  () => {
    mobileOpen.value = false
  }
)
function logout() {
  clearSession()
  router.replace('/login')
}
</script>
<template>
  <div class="admin-shell">
    <div v-if="mobileOpen" class="nav-overlay" @click="mobileOpen = false"></div>
    <aside :class="['sidebar', { open: mobileOpen }]">
      <BrandMark />
      <p class="nav-label">管理工作台</p>
      <nav aria-label="管理导航">
        <router-link
          v-for="item in nav"
          :key="item.to"
          :to="item.to"
          :class="{ active: route.path === item.to }"
          ><el-icon :size="19"><component :is="item.icon" /></el-icon>{{ item.label }}</router-link
        >
      </nav>
      <div class="sidebar-bottom">
        <router-link to="/portal"
          ><el-icon :size="18"><Connection /></el-icon> 用户门户</router-link
        >
        <div class="sidebar-account">
          <span class="avatar">{{ session?.id?.slice(0, 2).toUpperCase() }}</span>
          <div>
            <b>{{ session?.id }}</b
            ><small>系统管理员</small>
          </div>
        </div>
      </div>
    </aside>
    <main class="admin-main">
      <header class="topbar">
        <div class="breadcrumb">
          <el-button
            class="mobile-menu"
            text
            :icon="mobileOpen ? Fold : Expand"
            aria-label="切换导航"
            @click="mobileOpen = !mobileOpen"
          /><span>工作台</span><span class="muted">/</span><b>{{ title }}</b>
        </div>
        <div class="topbar-right">
          <span class="role-label"><i class="status-dot online"></i> 已登录</span
          ><el-button :icon="SwitchButton" text @click="logout">退出登录</el-button>
        </div>
      </header>
      <DemoBanner />
      <router-view />
    </main>
  </div>
</template>
<style scoped>
.admin-shell {
  min-height: 100vh;
  display: grid;
  grid-template-columns: 232px minmax(0, 1fr);
}
.sidebar {
  height: 100vh;
  position: sticky;
  top: 0;
  background: #0f172a;
  color: #e2e8f0;
  padding: 28px 16px 20px;
  display: flex;
  flex-direction: column;
  z-index: 20;
}
.sidebar .brand {
  margin: 0 6px 42px;
}
.nav-label {
  color: #71839e;
  font-size: 11px;
  font-weight: 650;
  padding: 0 12px;
  margin-bottom: 13px;
  letter-spacing: 1px;
}
.sidebar nav {
  display: grid;
  gap: 6px;
}
.sidebar a {
  color: #aebdd2;
  min-height: 45px;
  display: flex;
  align-items: center;
  gap: 12px;
  border-radius: 8px;
  padding: 0 13px;
  font-size: 14px;
}
.sidebar a:hover {
  background: #1e293b;
  color: white;
}
.sidebar a.active {
  background: #2563eb;
  color: white;
  font-weight: 650;
}
.sidebar-bottom {
  margin-top: auto;
}
.sidebar-account {
  border-top: 1px solid #2b3a50;
  margin-top: 19px;
  padding: 20px 8px 0;
  display: flex;
  align-items: center;
  gap: 11px;
  overflow: hidden;
}
.avatar {
  width: 37px;
  height: 37px;
  border-radius: 9px;
  background: #294065;
  color: #bfdbfe;
  display: grid;
  place-items: center;
  flex: none;
  font-size: 12px;
  font-weight: 750;
}
.sidebar-account b {
  display: block;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.sidebar-account small {
  font-size: 11px;
  display: block;
  margin-top: 4px;
  color: #8294ad;
}
.admin-main {
  min-width: 0;
}
.topbar {
  height: 66px;
  position: sticky;
  top: 0;
  z-index: 5;
  background: white;
  border-bottom: 1px solid #e2e8f0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 30px;
  gap: 16px;
}
.breadcrumb,
.topbar-right,
.role-label {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 13px;
}
.breadcrumb > span:first-of-type {
  color: #64748b;
}
.role-label {
  color: #64748b;
}
.mobile-menu {
  display: none;
}
.nav-overlay {
  display: none;
}
@media (max-width: 760px) {
  .admin-shell {
    display: block;
  }
  .sidebar {
    position: fixed;
    left: 0;
    top: 0;
    bottom: 0;
    width: 232px;
    transform: translateX(-100%);
    transition: transform 0.2s;
  }
  .sidebar.open {
    transform: none;
  }
  .nav-overlay {
    display: block;
    position: fixed;
    inset: 0;
    background: #0f172a66;
    z-index: 19;
  }
  .mobile-menu {
    display: inline-flex;
  }
  .topbar {
    padding: 0 12px;
  }
  .role-label {
    display: none;
  }
  .breadcrumb {
    gap: 6px;
  }
}
</style>
