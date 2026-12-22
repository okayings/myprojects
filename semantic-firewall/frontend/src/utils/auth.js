import Cookies from 'js-cookie'

const TokenKey = process.env.VUE_APP_DEMO === 'true'
  ? 'semantic_firewall_demo_token'
  : 'semantic_firewall_token'

export function getToken() { return Cookies.get(TokenKey) }
export function setToken(token) { return Cookies.set(TokenKey, token, { sameSite: 'Lax' }) }
export function removeToken() { return Cookies.remove(TokenKey) }
