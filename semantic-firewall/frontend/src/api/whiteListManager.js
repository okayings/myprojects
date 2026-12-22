import request from '@/utils/request'

export default {
  getWhiteList(pageNo, pageSize, config = {}) {
    return request({ ...config, url: '/whitelist/list', method: 'get', params: { pageNo, pageSize } })
  },
  addWhiteList(sqlText) {
    return request({
      url: '/whitelist',
      method: 'post',
      data: { createTime: '', id: '', updateTime: '', sqlText }
    })
  },
  updateWhiteList(id, sqlText) {
    return request({
      url: '/whitelist/',
      method: 'put',
      data: { createTime: '', id, updateTime: '', sqlText }
    })
  },
  saveWhiteList(data) {
    const { id, sqlText } = data
    return id == null || id === ''
      ? this.addWhiteList(sqlText)
      : this.updateWhiteList(id, sqlText)
  },
  getWhiteListById(id) {
    return request({ url: '/whitelist/' + encodeURIComponent(id), method: 'get' })
  },
  deleteWhiteListById(id) {
    return request({ url: '/whitelist/' + encodeURIComponent(id), method: 'delete' })
  }
}
