import axios from 'axios'

/**
 * Central API client for the APRI Flask service.
 * Keep the same-origin /api proxy so the backend's Origin checks remain valid.
 */
const http = axios.create({
  baseURL: '/api/v1',
  timeout: 20000,
  headers: {
    Accept: 'application/json'
  }
})

http.interceptors.response.use(
  response => response,
  error => {
    const responseMessage = error.response?.data?.error ||
      error.response?.data?.message ||
      error.response?.data?.description

    if (responseMessage) {
      error.userMessage = responseMessage
    } else if (error.code === 'ECONNABORTED') {
      error.userMessage = '请求超时，请确认本地 Flask 服务正常运行后重试。'
    } else if (!error.response) {
      error.userMessage = '无法连接本地数据服务，请检查 Flask 服务和 Vite 代理。'
    } else {
      error.userMessage = `请求失败（HTTP ${error.response.status}），请稍后重试。`
    }

    return Promise.reject(error)
  }
)

export function getApiErrorMessage(error, fallback = '数据加载失败，请稍后重试。') {
  return error?.userMessage ||
    error?.response?.data?.error ||
    error?.response?.data?.message ||
    error?.message ||
    fallback
}

export function getSummary(config = {}) {
  return http.get('/summary', config)
}

export function getReleases(params = {}, config = {}) {
  return http.get('/releases', { ...config, params })
}

export function getReviewQueue(params = {}, config = {}) {
  return http.get('/review', { ...config, params })
}

export function getRankings(params = {}, config = {}) {
  return http.get('/intelligence/rankings', { ...config, params })
}

export function getRecommendations(params = {}, config = {}) {
  return http.get('/intelligence/recommendations', { ...config, params })
}

export function getReleaseDetail(eventId, config = {}) {
  return http.get(`/releases/${encodeURIComponent(eventId)}`, config)
}

export function postAssistant(payload = {}, config = {}) {
  return http.post('/intelligence/assistant', payload, config)
}

export function getAssistantDiagnostics(params = {}, config = {}) {
  return http.get('/intelligence/assistant/diagnostics', { ...config, params })
}

export default http
