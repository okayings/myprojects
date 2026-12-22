import http from '../utils/http'
export const getAHP = (config) => http.get('/api/admin/config/ahp', config)
export const saveAHP = (payload) => http.post('/api/admin/config/ahp', payload)
export const getAttributes = (config) => http.get('/api/admin/config/attributes', config)
export const saveAttributes = (payload) => http.post('/api/admin/config/attributes', payload)
