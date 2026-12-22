import http from '../utils/http'
const userPath = (id) => '/api/admin/users/' + encodeURIComponent(id)
export const getUsers = (config) => http.get('/api/admin/users', config)
export const createUser = (payload) => http.post('/api/admin/users', payload)
export const updateUser = (id, payload) => http.put(userPath(id), payload)
export const deleteUser = (id) => http.delete(userPath(id))
export const unblockUser = (id) => http.post('/api/admin/unblock/' + encodeURIComponent(id))
export const getVouches = (config) => http.get('/api/admin/vouches', config)
export const approveVouch = (id) => http.post('/api/admin/vouches/' + encodeURIComponent(id))
