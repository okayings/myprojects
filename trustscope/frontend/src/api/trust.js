import http from '../utils/http'
export const getSummary = (config) => http.get('/api/admin/dashboard_summary', config)
export const getAuditLogs = (config) => http.get('/api/admin/logs', config)
export const getStatus = (config) => http.get('/api/user_status', config)
export const accessResource = (path, config) => http.get(path, config)
