import request from '@/utils/request'

export default {
  getStatisticData(begin, end, config = {}) {
    return request({
      ...config,
      url: '/stat/logStat',
      method: 'get',
      params: { begin, end }
    })
  }
}
