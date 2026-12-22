// Local-only API fixture for UI regression. State is reset when this process exits.
import http from 'node:http'
import { randomUUID } from 'node:crypto'

const port = Number(process.env.DEMO_PORT || 5001)
const users = new Map([
  ['admin', { id: 'admin', role: 'admin', department: 'IT', base_score: 95, password: 'demo123' }],
  [
    'employee',
    { id: 'employee', role: 'employee', department: 'HR', base_score: 78, password: 'demo123' },
  ],
  [
    'lin.chen',
    { id: 'lin.chen', role: 'employee', department: 'Sales', base_score: 72, password: 'demo123' },
  ],
  [
    'amy.wu',
    { id: 'amy.wu', role: 'employee', department: 'IT', base_score: 87, password: 'demo123' },
  ],
  [
    'sam.tan',
    { id: 'sam.tan', role: 'employee', department: 'HR', base_score: 83, password: 'demo123' },
  ],
])
const tokens = new Map()
const vouches = new Map()
const audit = [
  {
    user_id: 'employee',
    action: '访问放行',
    detail: '普通业务系统',
    timestamp: new Date().toLocaleString('zh-CN'),
  },
  {
    user_id: 'lin.chen',
    action: '访问阻断',
    detail: '高风险网络访问',
    timestamp: new Date().toLocaleString('zh-CN'),
  },
  {
    user_id: 'admin',
    action: '登录成功',
    detail: '身份验证通过',
    timestamp: new Date().toLocaleString('zh-CN'),
  },
]
let ahp = [
  { factor_row: 'role', factor_col: 'dept', weight_value: 3 },
  { factor_row: 'role', factor_col: 'history', weight_value: 5 },
  { factor_row: 'dept', factor_col: 'history', weight_value: 2 },
]
let attributes = [
  { attribute_type: 'role', attribute_value: 'admin', score: 95 },
  { attribute_type: 'role', attribute_value: 'employee', score: 75 },
  { attribute_type: 'department', attribute_value: 'IT', score: 85 },
]
const visible = ({ password, ...user }) => user
function record(user, action, detail) {
  audit.unshift({ user_id: user.id, action, detail, timestamp: new Date().toLocaleString('zh-CN') })
  if (audit.length > 100) audit.pop()
}
function json(res, status, data) {
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'Content-Type, Authorization, X-Simulate-IP',
    'Access-Control-Allow-Methods': 'GET,POST,PUT,DELETE,OPTIONS',
  })
  res.end(JSON.stringify(data))
}
async function body(req) {
  let data = ''
  for await (const chunk of req) {
    data += chunk
    if (data.length > 65536) throw new Error('请求过大')
  }
  return data ? JSON.parse(data) : {}
}
function statusData(user, req) {
  const ip = req.headers['x-simulate-ip']
  const network = ip === '114.114.114.114' ? 35 : ip === '203.0.113.50' ? 65 : 96
  const behavior = user.base_score
  const device = 88
  return {
    status: 'success',
    score: Math.round((behavior + network + device) / 3),
    sub_scores: { behavior, network, device },
    attributes: { role: user.role, department: user.department },
    device_info: { firewall: 'ON', disk: 'ON', os: 'Windows 11 (demo)' },
    mfa_bound: Boolean(user.mfa_bound),
  }
}
const server = http.createServer(async (req, res) => {
  const send = (status, data) => json(res, status, data)
  const ok = (data = {}) => send(200, { status: 'success', ...data })
  const fail = (status, error, message) => send(status, { status: 'error', error, message })
  if (req.method === 'OPTIONS') return send(200, {})
  const url = new URL(req.url, 'http://localhost')
  const path = url.pathname
  const method = req.method
  try {
    if (path === '/api/login' && method === 'POST') {
      const { id, password } = await body(req)
      const user = users.get(id)
      if (!user || user.password !== password) return fail(401, '账号或密码错误')
      const token = randomUUID()
      tokens.set(token, { id, verified: false, vouched: false })
      record(user, '登录成功', '身份验证通过')
      return ok({ token, user_id: id, role: user.role })
    }
    if (path === '/api/register' && method === 'POST') {
      const { id, password } = await body(req)
      if (!id || !password) return fail(400, '请填写账户和密码')
      if (users.has(id)) return fail(409, '账号已存在')
      users.set(id, { id, password, department: 'HR', role: 'employee', base_score: 70 })
      return ok({ message: '注册成功' })
    }
    const token = String(req.headers.authorization || '').replace(/^Bearer /, '')
    const current = tokens.get(token)
    const user = users.get(current?.id)
    if (!user) return fail(401, 'Invalid session')
    if (path === '/api/user_status') return send(200, statusData(user, req))
    if (path === '/setup_mfa') {
      return send(200, {
        message: '成功',
        secret_key: 'JBSWY3DPEHPK3PXP',
        uri: 'otpauth://totp/TrustScope:demo?secret=JBSWY3DPEHPK3PXP&issuer=TrustScope',
      })
    }
    if (path === '/mfa_verify' && method === 'POST') {
      const { code } = await body(req)
      if (code !== '123456') return fail(400, '演示验证码为 123456')
      user.mfa_bound = true
      current.verified = true
      return ok({ message: 'MFA 验证成功（演示）' })
    }
    if (path === '/api/normal_data' || path === '/api/top_secret') {
      if (req.headers['x-simulate-ip'] === '114.114.114.114') {
        record(user, '访问阻断', '高风险网络')
        return fail(403, 'Access denied', '高风险网络，资源访问已阻断')
      }
      if (path === '/api/top_secret' && user.role !== 'admin' && !current.vouched) {
        if (!vouches.has(user.id))
          vouches.set(user.id, { user_id: user.id, timestamp: Math.floor(Date.now() / 1000) })
        return fail(401, 'Vouch Required')
      }
      if (path === '/api/top_secret' && !current.verified) return fail(401, 'MFA Required')
      record(user, '访问放行', path === '/api/top_secret' ? '加密资源' : '普通业务系统')
      return ok({ data: path === '/api/top_secret' ? '演示加密资源内容' : '演示业务资源内容' })
    }
    if (path.startsWith('/api/admin/')) {
      if (user.role !== 'admin') return fail(403, '权限不足', '管理员角色才可执行此请求')
      if (path === '/api/admin/dashboard_summary') {
        const all = [...users.values()]
        const groupCounts = (field) => {
          const counts = new Map()
          for (const user of all) counts.set(user[field], (counts.get(user[field]) || 0) + 1)
          return [...counts].map(([value, count]) => ({ [field]: value, count }))
            .sort((a, b) => b.count - a.count || String(a[field]).localeCompare(String(b[field])))
        }
        return ok({
          data: {
            total_users: all.length,
            online_entities: new Set(
              [...tokens.values()].filter((t) => users.has(t.id)).map((t) => t.id)
            ).size,
            avg_trust_score: Math.round(all.reduce((sum, u) => sum + u.base_score, 0) / all.length),
            threat_blocks_today: audit.filter((log) => log.action.includes('阻断')).length,
            role_counts: groupCounts('role'),
            department_counts: groupCounts('department'),
          },
        })
      }
      if (path === '/api/admin/logs') return send(200, audit)
      if (path === '/api/admin/users') {
        if (method === 'GET') {
          const all = [...users.values()].map(visible).sort((a, b) => a.id.localeCompare(b.id))
          const params = url.searchParams
          if (!['page', 'page_size', 'q', 'role', 'department'].some((key) => params.has(key))) {
            return send(200, all)
          }
          const size = Number(params.get('page_size') || 20)
          const requestedPage = Number(params.get('page') || 1)
          if (!Number.isInteger(size) || size < 1 || size > 100 || !Number.isInteger(requestedPage) || requestedPage < 1) {
            return fail(400, '页码必须为正数，每页数量为 1–100')
          }
          const q = (params.get('q') || '').trim().toLowerCase()
          const role = params.get('role')
          const department = params.get('department')
          const matches = all.filter((item) =>
            (!role || item.role === role) && (!department || item.department === department) &&
            [item.id, item.role, item.department].some((value) => String(value).toLowerCase().includes(q))
          )
          const page = Math.min(requestedPage, Math.max(1, Math.ceil(matches.length / size)))
          return send(200, {
            items: matches.slice((page - 1) * size, page * size),
            total: matches.length, directory_total: all.length, page, page_size: size,
            departments: [...new Set(all.map((item) => item.department))].sort(),
          })
        }
        if (method === 'POST') {
          const data = await body(req)
          if (!data.id || users.has(data.id)) return fail(409, '账号无效或已存在')
          users.set(data.id, { ...data, password: 'demo123' })
          record(user, '身份新增', data.id)
          return ok()
        }
      }
      if (path.startsWith('/api/admin/users/')) {
        const id = decodeURIComponent(path.split('/').pop())
        const subject = users.get(id)
        if (!subject) return fail(404, '身份不存在')
        if (method === 'PUT') {
          const data = await body(req)
          Object.assign(subject, {
            role: data.role,
            department: data.department,
            base_score: data.base_score,
          })
          record(user, '身份更新', id)
          return ok()
        }
        if (method === 'DELETE') {
          if (id === user.id) return fail(400, '演示管理员不能删除当前账号')
          users.delete(id)
          record(user, '身份删除', id)
          return ok()
        }
      }
      if (path.startsWith('/api/admin/unblock/') && method === 'POST') {
        const id = decodeURIComponent(path.split('/').pop())
        if (!users.has(id)) return fail(404, '身份不存在')
        users.get(id).base_score = 80
        record(user, '身份解封', id)
        return ok()
      }
      if (path === '/api/admin/vouches') return send(200, [...vouches.values()])
      if (path.startsWith('/api/admin/vouches/') && method === 'POST') {
        const id = decodeURIComponent(path.split('/').pop())
        if (!vouches.has(id)) return fail(404, '请求不存在')
        vouches.delete(id)
        for (const session of tokens.values()) if (session.id === id) session.vouched = true
        record(user, '辅助认证', id)
        return ok()
      }
      if (path === '/api/admin/config/ahp') {
        if (method === 'GET') return send(200, ahp)
        const data = await body(req)
        if (!Array.isArray(data) || data.some((row) => !(row.weight_value > 0)))
          return fail(400, '权重必须为正数')
        ahp = data
        record(user, '策略更新', 'AHP')
        return ok({ message: 'AHP 权重已保存（演示）' })
      }
      if (path === '/api/admin/config/attributes') {
        if (method === 'GET') return send(200, attributes)
        attributes = await body(req)
        record(user, '策略更新', 'ABAC')
        return ok({ message: 'ABAC 规则已保存（演示）' })
      }
    }
    return fail(404, '接口不存在')
  } catch (error) {
    return fail(400, error.message)
  }
})
server.listen(port, '127.0.0.1', () =>
  console.log('TrustScope DEMO API (in-memory fixtures): http://127.0.0.1:' + port)
)
