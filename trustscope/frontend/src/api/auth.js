import http from '../utils/http'
export const login = (payload) => http.post('/api/login', payload, { publicRequest: true })
export const register = (payload) => http.post('/api/register', payload, { publicRequest: true })
export const setupMfa = (config) => http.get('/setup_mfa', config)
export const verifyMfa = (code, config) =>
  http.post('/mfa_verify', { code }, { ...config, preserveSession: true })
