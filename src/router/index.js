
import { createRouter, createWebHistory } from 'vue-router'

import Dashboard from '../views/Dashboard.vue'
import Releases from '../views/Releases.vue'
import Rankings from '../views/Rankings.vue'
import Pricing from '../views/Pricing.vue'
import Assistant from '../views/Assistant.vue'

const routes = [
  {
    path: '/',
    name: 'dashboard',
    component: Dashboard,
    meta: { title: '数据总览' }
  },
  {
    path: '/releases',
    name: 'releases',
    component: Releases,
    meta: { title: '发布情报' }
  },
  { path: '/text-mining', redirect: '/' },
  { path: '/experiments', redirect: '/' },
  {
    path: '/rankings',
    name: 'rankings',
    component: Rankings,
    meta: { title: '模型排行榜' }
  },
  {
    path: '/pricing',
    name: 'pricing',
    component: Pricing,
    meta: { title: '价格与竞争分析' }
  },
  {
    path: '/assistant',
    name: 'assistant',
    component: Assistant,
    meta: {
        title: 'AI 模型选型助手'
    }
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

export default router
