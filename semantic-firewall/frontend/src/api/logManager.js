import request from '@/utils/request'

export default {
  getLogList(searchModel, config = {}) {
    return request({
      ...config,
      url: '/log/list',
      method: 'get',
      params: {
        pageNo: searchModel.pageNo,
        pageSize: searchModel.pageSize,
        logName: searchModel.logName,
        safeFilter: searchModel.safeFilter
      }
    })
  },
  addLog(log) {
    return request({ url: '/log', method: 'post', data: log })
  },
  updateLog(log) {
    return request({ url: '/log', method: 'put', data: log })
  },
  getLogById(id) {
    return request({ url: '/log/' + encodeURIComponent(id), method: 'get' })
  },
  saveLog(log) {
    return log.logId == null ? this.addLog(log) : this.updateLog(log)
  },
  deleteLogById(id) {
    return request({ url: '/log/' + encodeURIComponent(id), method: 'delete' })
  }
}
