<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  SwitchButton,
  Document,
  Lock,
  Setting,
  ArrowRight,
  Connection,
} from '@element-plus/icons-vue'
import { session, clearSession } from '../utils/session'
import { useTrustStatus } from '../composables/useTrustStatus'
import { useAccessActions } from '../composables/useAccessActions'
import BrandMark from '../components/BrandMark.vue'
import DemoBanner from '../components/DemoBanner.vue'
import StatusFeedback from '../components/StatusFeedback.vue'
import TrustStatusPanel from '../components/TrustStatusPanel.vue'
import DeviceContext from '../components/DeviceContext.vue'
import AccessChallenge from '../components/AccessChallenge.vue'

const router = useRouter()
const simulatedIp = ref('physical')
const headers = () =>
  simulatedIp.value !== 'physical' ? { 'X-Simulate-IP': simulatedIp.value } : {}
const poll = useTrustStatus(headers)
const { status, dimensions, error, loading, updatedAt, refresh } = poll
const {
  events,
  busy,
  challenge,
  dialog,
  countdown,
  setup,
  code,
  setupError,
  request,
  submitMfa,
  retry,
  retrySetup,
} = useAccessActions({
  headers,
  poll,
  isMfaBound: () => Boolean(status.value?.mfa_bound),
  onAdmin: () => {
    if (session.value?.role === 'admin') router.push('/admin')
    else ElMessage.warning('当前角色没有管理后台访问权限')
  },
})
const resources = [
  { label: '普通业务系统', description: '标准业务资源', path: '/api/normal_data', icon: Document },
  { label: '加密资源', description: '可能触发增强认证', path: '/api/top_secret', icon: Lock },
  {
    label: '管理控制台权限校验',
    description: '请求管理员接口进行访问判定',
    path: '/api/admin/users',
    icon: Setting,
    admin: true,
  },
]
function logout() {
  clearSession()
  router.replace('/login')
}
</script>
<template>
  <div class="portal-shell">
    <header class="portal-header">
      <BrandMark />
      <div class="portal-header-actions">
        <router-link v-if="session?.role === 'admin'" to="/admin"
          ><el-button :icon="Setting" text>管理后台</el-button></router-link
        ><span class="portal-user">{{ session?.id }}</span
        ><el-button :icon="SwitchButton" text @click="logout">退出</el-button>
      </div>
    </header>
    <DemoBanner />
    <main class="page portal-page">
      <div class="page-heading">
        <div>
          <p class="eyebrow">PERSONAL ACCESS PORTAL</p>
          <h1>我的安全工作台</h1>
          <p>查看当前会话的信任状态，发起访问与增强认证。</p>
        </div>
        <StatusFeedback
          :error="error"
          :loading="loading"
          :updated-at="updatedAt"
          @retry="refresh"
        />
      </div>
      <div class="portal-grid">
        <div class="stack">
          <TrustStatusPanel :status="status" :dimensions="dimensions" />
          <DeviceContext :status="status" />
        </div>
        <div class="stack">
          <article class="panel">
            <div class="panel-head">
              <div>
                <h2>资源访问</h2>
                <p>网关将根据会话和环境属性判定访问。</p>
              </div>
              <span class="icon-tile blue"
                ><el-icon :size="20"><Connection /></el-icon
              ></span>
            </div>
            <div class="panel-body">
              <div class="environment">
                <label for="environment">网络环境模拟</label
                ><el-select
                  id="environment"
                  v-model="simulatedIp"
                  :disabled="busy || dialog"
                  @change="refresh"
                  ><el-option label="当前设备物理 IP" value="physical" /><el-option
                    label="系统内网 IP (192.168.1.100)"
                    value="192.168.1.100" /><el-option
                    label="公用 Wi-Fi (203.0.113.50)"
                    value="203.0.113.50" /><el-option
                    label="异地高危网络 (114.114.114.114)"
                    value="114.114.114.114" /></el-select
                ><small>模拟头仅随当前门户的 API 请求发送。</small>
              </div>
              <div class="resources">
                <button
                  v-for="resource in resources"
                  :key="resource.path"
                  type="button"
                  :disabled="busy || dialog"
                  @click="request(resource)"
                >
                  <span class="resource-icon icon-tile blue"
                    ><el-icon :size="21"><component :is="resource.icon" /></el-icon></span
                  ><span
                    ><b>{{ resource.label }}</b
                    ><small>{{ resource.description }}</small></span
                  ><el-icon class="resource-arrow"><ArrowRight /></el-icon>
                </button>
              </div>
            </div>
          </article>
          <article class="panel">
            <div class="panel-head">
              <div>
                <h2>访问活动</h2>
                <p>本次页面会话的网关操作结果</p>
              </div>
              <el-tag effect="plain" type="info">{{ events.length }} 条事件</el-tag>
            </div>
            <div class="panel-body">
              <el-empty
                v-if="!events.length"
                description="暂无访问活动，选择资源后将在此显示判定结果。"
                :image-size="70"
              />
              <div v-else class="activity-list">
                <div v-for="event in events" :key="event.id" class="activity">
                  <span :class="['event-marker', event.type]"></span>
                  <div>
                    <b>{{ event.message }}</b
                    ><small>{{ event.time }}</small>
                  </div>
                  <el-tag
                    :type="event.type === 'error' ? 'danger' : event.type"
                    size="small"
                    effect="light"
                    >{{
                      { info: '请求', success: '放行', warning: '认证', error: '阻断' }[event.type]
                    }}</el-tag
                  >
                </div>
              </div>
            </div>
          </article>
        </div>
      </div>
    </main>
    <AccessChallenge
      v-model:visible="dialog"
      v-model:code="code"
      :challenge="challenge"
      :countdown="countdown"
      :setup="setup"
      :setup-error="setupError"
      :busy="busy"
      @retry="retry"
      @retry-setup="retrySetup"
      @verify="submitMfa"
    />
  </div>
</template>
<style scoped>
.portal-header {
  height: 74px;
  background: #0f172a;
  color: white;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 max(24px, calc((100vw - 1390px) / 2));
}
.portal-header-actions {
  display: flex;
  align-items: center;
  gap: 14px;
}
.portal-header-actions .el-button {
  color: #dbeafe;
}
.portal-user {
  font-size: 13px;
  color: #bfdbfe;
  border-left: 1px solid #334155;
  padding-left: 14px;
  overflow-wrap: anywhere;
}
.portal-page {
  max-width: 1440px;
}
.portal-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.25fr);
  gap: 20px;
}
.environment {
  display: grid;
  gap: 9px;
  margin-bottom: 20px;
}
.environment label {
  font-size: 13px;
  font-weight: 650;
}
.environment small {
  font-size: 12px;
}
.resources {
  display: grid;
  gap: 11px;
}
.resources button {
  display: flex;
  align-items: center;
  gap: 12px;
  text-align: left;
  width: 100%;
  color: #18243a;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 13px;
  cursor: pointer;
  transition:
    background 0.16s,
    border-color 0.16s;
}
.resources button:hover:not(:disabled) {
  background: #f5f9ff;
  border-color: #93b7f8;
}
.resources button:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.resources b,
.resources small {
  display: block;
}
.resources b {
  font-size: 14px;
}
.resources small {
  margin-top: 5px;
  font-size: 12px;
}
.resource-arrow {
  margin-left: auto;
  color: #64748b;
}
.activity-list {
  max-height: 410px;
  overflow-y: auto;
  display: grid;
  gap: 0;
}
.activity {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  border-bottom: 1px solid #edf1f6;
  padding: 14px 0;
}
.activity:last-child {
  border: 0;
}
.activity > div {
  flex: 1;
  min-width: 0;
}
.activity b {
  font-size: 13px;
  font-weight: 550;
  overflow-wrap: anywhere;
}
.activity small {
  display: block;
  margin-top: 7px;
  font-size: 11px;
}
.event-marker {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #64748b;
  flex: none;
  margin-top: 5px;
}
.event-marker.success {
  background: #10b981;
}
.event-marker.warning {
  background: #f59e0b;
}
.event-marker.error {
  background: #ef4444;
}
@media (max-width: 850px) {
  .portal-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 560px) {
  .portal-header {
    height: auto;
    min-height: 68px;
    padding: 12px;
    flex-wrap: wrap;
  }
  .portal-header-actions {
    gap: 2px;
  }
  .portal-user {
    padding-left: 6px;
  }
  .portal-header :deep(.brand) {
    font-size: 19px;
  }
  .portal-header :deep(.brand-mark) {
    width: 33px;
    height: 33px;
  }
}
</style>
