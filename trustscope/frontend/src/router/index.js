import { createRouter, createWebHistory } from 'vue-router'
import { ElMessage } from 'element-plus'
import { session, homeRoute } from '../utils/session'
import { setSessionExpiredHandler } from '../utils/http'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/login' },
    { path: '/login', component: () => import('../views/Login.vue') },
    { path: '/portal', component: () => import('../views/Portal.vue'), meta: { auth: true } },
    {
      path: '/admin',
      component: () => import('../layouts/AdminLayout.vue'),
      meta: { auth: true, admin: true },
      children: [
        {
          path: '',
          name: 'overview',
          component: () => import('../views/admin/Overview.vue'),
          meta: { title: '安全概览' },
        },
        {
          path: 'identities',
          name: 'identities',
          component: () => import('../views/admin/Identities.vue'),
          meta: { title: '身份管理' },
        },
        {
          path: 'policies',
          name: 'policies',
          component: () => import('../views/admin/Policies.vue'),
          meta: { title: '信任策略' },
        },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.beforeEach((to) => {
  if (to.meta.auth && !session.value) return '/login'
  if (to.meta.admin && session.value?.role !== 'admin') {
    ElMessage.warning('仅管理员可访问管理后台')
    return '/portal'
  }
  if (to.path === '/login' && session.value) return homeRoute()
})

setSessionExpiredHandler(() => {
  ElMessage.warning('登录状态已失效，请重新登录')
  router.replace('/login')
})

export default router
