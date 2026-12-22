import request from '@/utils/request'

export default {
  getruleList(searchModel, config = {}) {
    return request({
      ...config,
      url: '/rule/list',
      method: 'get',
      params: { pageNo: searchModel.pageNo, pageSize: searchModel.pageSize }
    })
  },
  addrule(rule) {
    return request({ url: '/rule', method: 'post', data: rule })
  },
  updaterule(rule) {
    return request({ url: '/rule', method: 'put', data: rule })
  },
  getruleById(id) {
    return request({ url: '/rule/' + encodeURIComponent(id), method: 'get' })
  },
  saverule(rule) {
    const id = rule.id == null ? rule.ruleId : rule.id
    return id == null || id === ''
      ? this.addrule(rule)
      : this.updaterule({ ...rule, id })
  },
  deleteruleById(id) {
    return request({ url: '/rule/' + encodeURIComponent(id), method: 'delete' })
  },
  createRuleByAI(sql) {
    return request({
      url: '/aiCall',
      method: 'get',
      params: { sql },
      timeout: 60000
    })
  }
}
