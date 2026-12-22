import request from '@/utils/request'

export default {
  getUserList(searchModel, config = {}) {
    return request({
      ...config,
      url: '/user/list',
      method: 'get',
      params: { pageNo: searchModel.pageNo, pageSize: searchModel.pageSize, username: searchModel.username, phone: searchModel.phone }
    })
  },
  addUser(user) { return request({ url: '/user', method: 'post', data: user }) },
  updateUser(user) { return request({ url: '/user', method: 'put', data: user }) },
  getUserById(id) { return request({ url: '/user/' + encodeURIComponent(id), method: 'get' }) },
  saveUser(user) { return user.id == null ? this.addUser(user) : this.updateUser(user) },
  deleteUserById(id) { return request({ url: '/user/' + encodeURIComponent(id), method: 'delete' }) }
}
