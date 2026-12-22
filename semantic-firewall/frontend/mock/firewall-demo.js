/* Local, in-memory demo of the frontend API contract. No SQL is executed. */
const express = require('express')
const crypto = require('crypto')

const TYPES = ['Time-Based Injection', 'Error-Based Injection', 'Blind Injection', 'Stacked Queries Injection', 'Other Injection']
const SQL = [
  ['SELECT id, total FROM orders WHERE account_id = ?', 'Safe Sql', null],
  ["SELECT * FROM users WHERE name = 'example' OR 1=1", 'ML-Dangerous Sql', 'Blind Injection'],
  ['SELECT id, status FROM accounts WHERE id = ?', 'Safe Sql', null],
  ['SELECT * FROM records WHERE id = 1; SELECT 1', 'Rule-Dangerous Sql', 'Stacked Queries Injection'],
  ['SELECT product_id FROM inventory WHERE available = 1', 'Safe Sql', null],
  ['SELECT IF(1=1, SLEEP(2), 0)', 'ML-Dangerous Sql', 'Time-Based Injection'],
  ['SELECT id FROM products WHERE category_id = ?', 'Safe Sql', null],
  ['SELECT EXTRACTVALUE(1, CONCAT(0x7e, 1))', 'Rule-Dangerous Sql', 'Error-Based Injection'],
  ['SELECT id FROM orders WHERE customer_id = ?', 'Safe Sql', null],
  ['SELECT name FROM records WHERE note = "<sample> & + # ?"', 'Safe Sql', null],
  ['SELECT id FROM reports UNION SELECT 1', 'ML-Dangerous Sql', 'Other Injection'],
  ['SELECT created_at FROM reports WHERE id = ?', 'Safe Sql', null]
]

function localDate(date = new Date()) {
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-')
}

function timestamp(date = new Date()) {
  return localDate(date) + ' ' + date.toTimeString().slice(0, 8)
}

function makeDemoRouter() {
  const app = express.Router()
  app.use(express.json({ limit: '64kb' }))

  const sessions = new Map()
  const users = [
    { id: 1, username: 'admin', phone: '13800000001', email: 'admin@example.test', status: 1 },
    { id: 2, username: 'security.operator', phone: '13800000002', email: 'operator@example.test', status: 1 },
    { id: 3, username: 'auditor', phone: '', email: 'auditor@example.test', status: 1 }
  ]
  const passwords = new Map([[1, 'demo123'], [2, 'demo123'], [3, 'demo123']])
  const rules = [
    { id: 1, rule: 'OR\\s+1\\s*=\\s*1', injectType: TYPES[2], sqlText: SQL[1][0], updateTime: timestamp() },
    { id: 2, rule: 'SLEEP\\s*\\(', injectType: TYPES[0], sqlText: SQL[5][0], updateTime: timestamp() },
    { id: 3, rule: 'UNION\\s+SELECT', injectType: TYPES[4], sqlText: SQL[10][0], updateTime: timestamp() }
  ]
  const whitelist = [
    { id: 1, sqlText: SQL[0][0], createTime: timestamp(), updateTime: timestamp() },
    { id: 2, sqlText: SQL[2][0], createTime: timestamp(), updateTime: timestamp() }
  ]
  const logs = []
  let logId = 1
  for (let day = 19; day >= 0; day--) {
    const date = new Date()
    date.setDate(date.getDate() - day)
    const count = 15 + ((day * 7) % 12)
    for (let index = 0; index < count; index++) {
      const entry = SQL[(index + day * 3) % SQL.length]
      date.setHours(8 + (index % 12), (index * 7) % 60, index % 60, 0)
      if (day === 0) {
        const now = new Date()
        const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate())
        date.setTime(midnight.getTime() + Math.floor((now.getTime() - midnight.getTime()) * (index + 1) / (count + 1)))
      }
      logs.push({ logId: logId++, logName: entry[0], logDesc: entry[1], injectType: entry[2], logTime: timestamp(date) })
    }
  }
  const ok = (res, data, message = '操作成功') => res.json({ code: 20000, message, data })
  const fail = (res, message, code = 20001) => res.json({ code, message, data: null })
  const page = (res, records, query) => {
    const size = Math.min(50, Math.max(1, Number(query.pageSize) || 10))
    const number = Math.max(1, Number(query.pageNo) || 1)
    return ok(res, { rows: records.slice((number - 1) * size, number * size), total: records.length })
  }
  const matches = (value, query) => String(value || '').toLowerCase().includes(String(query || '').toLowerCase())

  app.post('/user/login', (req, res) => {
    const user = users.find(item => item.username === req.body.username && item.status === 1)
    if (!user || passwords.get(user.id) !== req.body.password) return fail(res, '用户名或密码不正确')
    const token = crypto.randomBytes(24).toString('hex')
    sessions.set(token, user.id)
    return ok(res, { token })
  })
  app.use((req, res, next) => {
    const token = req.get('X-Token') || req.query.token
    const user = users.find(item => item.id === sessions.get(token) && item.status === 1)
    if (!user) return fail(res, '登录状态无效', 50014)
    req.demoToken = token
    req.demoUser = user
    next()
  })
  app.get('/user/info', (req, res) => ok(res, { name: req.demoUser.username, avatar: '' }))
  app.post('/user/logout', (req, res) => {
    sessions.delete(req.demoToken)
    ok(res, null)
  })

  app.get('/user/list', (req, res) => page(res, users.filter(item => matches(item.username, req.query.username) && matches(item.phone, req.query.phone)), req.query))
  app.get('/rule/list', (req, res) => page(res, rules.slice().reverse(), req.query))
  app.get('/whitelist/list', (req, res) => page(res, whitelist.slice().reverse(), req.query))
  app.get('/log/list', (req, res) => {
    const filter = req.query.safeFilter
    const filtered = logs.filter(item => {
      const safe = item.logDesc === 'Safe Sql'
      return matches(item.logName, req.query.logName) &&
        (filter == null || filter === '' || (filter === '0' && safe) || (filter === '1' && !safe))
    }).sort((a, b) => b.logTime.localeCompare(a.logTime) || b.logId - a.logId)
    page(res, filtered, req.query)
  })

  function registerCrud(path, collection, fields, validate) {
    let nextId = 1 + Math.max(0, ...collection.map(item => item.id))
    app.get(path + '/:id', (req, res) => {
      const record = collection.find(item => item.id === Number(req.params.id))
      return record ? ok(res, record) : fail(res, '记录不存在')
    })
    app.post(path, (req, res) => {
      const problem = validate(req.body, null)
      if (problem) return fail(res, problem)
      const record = { id: nextId++, createTime: timestamp(), updateTime: timestamp() }
      fields.forEach(field => { record[field] = req.body[field] })
      if (path === '/user') {
        passwords.set(record.id, req.body.password)
      }
      collection.push(record)
      ok(res, record, '新增成功')
    })
    app.put([path, path + '/'], (req, res) => {
      const record = collection.find(item => item.id === Number(req.body.id))
      if (!record) return fail(res, '记录不存在')
      const problem = validate(req.body, record.id)
      if (problem) return fail(res, problem)
      fields.forEach(field => { if (req.body[field] !== undefined) record[field] = req.body[field] })
      record.updateTime = timestamp()
      ok(res, record, '保存成功')
    })
    app.delete(path + '/:id', (req, res) => {
      const index = collection.findIndex(item => item.id === Number(req.params.id))
      if (index === -1) return fail(res, '记录不存在')
      if (path === '/user' && collection[index].id === req.demoUser.id) return fail(res, '演示模式无法删除当前账号')
      if (path === '/user') passwords.delete(collection[index].id)
      collection.splice(index, 1)
      ok(res, null, '删除成功')
    })
  }

  registerCrud('/user', users, ['username', 'phone', 'email', 'status'], (body, id) => {
    if (!body.username || !body.email || (id == null && !body.password)) return '请填写完整的账号信息'
    if (users.some(item => item.username === body.username && item.id !== id)) return '用户名已存在'
  })
  registerCrud('/rule', rules, ['rule', 'injectType', 'sqlText'], body => {
    if (!body.rule || !body.injectType) return '请填写规则内容和类型'
  })
  registerCrud('/whitelist', whitelist, ['sqlText'], (body, id) => {
    if (!body.sqlText || !body.sqlText.trim()) return 'SQL 不能为空'
    if (whitelist.some(item => item.sqlText === body.sqlText && item.id !== id)) return '该 SQL 已在白名单中'
  })

  app.get('/stat/logStat', (req, res) => {
    const grouped = new Map()
    logs.forEach(item => {
      const date = item.logTime.slice(0, 10)
      if (date < req.query.begin || date > req.query.end) return
      if (!grouped.has(date)) grouped.set(date, {
        date, sqlCount: 0, dangerousSqlCount: 0,
        map: Object.fromEntries(TYPES.map(type => [type, 0]))
      })
      const data = grouped.get(date)
      data.sqlCount++
      if (item.injectType) {
        data.dangerousSqlCount++
        data.map[item.injectType]++
      }
    })
    ok(res, { dataList: Array.from(grouped.values()).sort((a, b) => a.date.localeCompare(b.date)) })
  })

  app.get('/aiCall', (req, res) => {
    const sql = String(req.query.sql || '').trim()
    if (!sql) return fail(res, '请输入 SQL 文本')
    const examples = [
      [/SLEEP\s*\(/i, 'SLEEP\\s*\\(', TYPES[0]],
      [/EXTRACTVALUE/i, 'EXTRACTVALUE', TYPES[1]],
      [/OR\s+1\s*=\s*1/i, 'OR\\s+1\\s*=\\s*1', TYPES[2]],
      [/;\s*SELECT/i, ';\\s*SELECT', TYPES[3]],
      [/UNION\s+SELECT/i, 'UNION\\s+SELECT', TYPES[4]]
    ]
    const example = examples.find(item => item[0].test(sql))
    const regex = example ? example[1] : sql.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    // This is an example rule generator for UI testing, not a detection model.
    setTimeout(() => ok(res, { regex, injectionType: example ? example[2] : TYPES[4] }, '演示规则已生成'), 850)
  })
  app.use((req, res) => fail(res, '演示接口不存在'))
  return app
}

module.exports = function installDemoApi(app) {
  app.use('/api', makeDemoRouter())
}
