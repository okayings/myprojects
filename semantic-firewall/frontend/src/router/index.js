import Vue from 'vue'
import Router from 'vue-router'
import Layout from '@/layout'

Vue.use(Router)

export const constantRoutes = [
  { path: '/login', component: () => import('@/views/login/index'), hidden: true },
  { path: '/404', component: () => import('@/views/404'), hidden: true },
  {
    path: '/',
    component: Layout,
    redirect: '/dashboard',
    children: [{
      path: 'dashboard',
      name: 'Dashboard',
      component: () => import('@/views/dashboard/index'),
      meta: { title: '首页', icon: 'dashboard', affix: true }
    }]
  },
  {
    path: '/user',
    component: Layout,
    redirect: '/user/user',
    children: [{
      path: 'user',
      name: 'UserManager',
      component: () => import('@/views/sys/user'),
      meta: { title: '用户管理', icon: 'userManage', noCache: true }
    }]
  },
  {
    path: '/security',
    component: Layout,
    redirect: '/rule',
    children: [{
      path: '/rule',
      name: 'RuleManager',
      component: () => import('@/views/rule/rule'),
      meta: { title: '规则管理', icon: 'roleManage', noCache: true }
    }]
  },
  {
    path: '/audit',
    component: Layout,
    redirect: '/logAudit',
    children: [{
      path: '/logAudit',
      name: 'LogAudit',
      component: () => import('@/views/logAudit/index'),
      meta: { title: '日志审计', icon: 'form', noCache: true }
    }]
  },
  {
    path: '/nested',
    component: Layout,
    redirect: '/nested/whitelist',
    children: [{
      path: 'whitelist',
      name: 'WhiteList',
      component: () => import('@/views/whiteList/index'),
      meta: { title: 'SQL 白名单', icon: 'table', noCache: true }
    }]
  },
  { path: '*', redirect: '/404', hidden: true }
]

const createRouter = () => new Router({
  scrollBehavior: () => ({ y: 0 }),
  routes: constantRoutes
})
const router = createRouter()

export function resetRouter() {
  router.matcher = createRouter().matcher
}
export default router
