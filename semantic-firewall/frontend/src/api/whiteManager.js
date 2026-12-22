import request from '@/utils/request'

export default {
  getWhiteList (searchModel) {
    return request({
      url: '/log/list',
      method: 'get',
      params: {
        pageNo: searchModel.pageNo,
        pageSize: searchModel.pageSize,
        logName: searchModel.logName
      }
    })
  },

  addWhiteList (log) {
    return request({
      url: '/log',
      method: 'post',
      data: log

    })
  },

  updateWhiteList (log) {
    return request({
      url: '/log',
      method: 'put',
      data: log

    })
  },

  getLogById (id) {
    return request({
      url: `/log/${id}`,
      method: 'get'

    })
  },

  saveLog (log) {
    if (log.logId == null && log.logId == undefined) {
      return this.addLog(log)
    }
    return this.updateLog(log)
  },

  deleteLogById (id) {
    return request({
      url: `/log/${id}`,
      method: 'delete'

    })
  }
}
