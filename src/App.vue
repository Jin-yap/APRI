<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Search, Close, ArrowRight } from '@element-plus/icons-vue'
import { getApiErrorMessage, getRankings, getReleases, getSummary } from './api/http'

const route = useRoute()
const router = useRouter()

const menus = [
  { icon: '▦', name: '数据总览', path: '/', key: 'dashboard' },
  { icon: '◷', name: '发布情报', path: '/releases', key: 'releases' },
  { icon: '♜', name: '模型排行榜', path: '/rankings', key: 'rankings' },
  { icon: '↗', name: '价格与竞争分析', path: '/pricing', key: 'pricing' },
  { icon: '✳', name: 'AI 模型选型助手', path: '/assistant', key: 'assistant' }
]

const pageTitle = computed(() => route.meta.title || '功能开发中')
const serviceStatus = ref('checking')
const serviceStatusText = computed(() => ({
  checking: '检查服务中',
  online: '服务运行中',
  offline: '服务未连接'
}[serviceStatus.value]))

const globalQuery = ref('')
const searchLoading = ref(false)
const searchOpen = ref(false)
const searchError = ref('')
const releaseResults = ref([])
const modelResults = ref([])
const hasSearched = ref(false)

function handleGlobalPointer(event) {
  const target = event.target
  if (!target?.closest?.('.global-search-wrap')) searchOpen.value = false
}

function navigate(item) {
  const resolved = router.resolve(item.path)
  if (resolved.matched.length) router.push(item.path)
}

async function checkService() {
  try {
    await getSummary({ timeout: 8000 })
    serviceStatus.value = 'online'
  } catch {
    serviceStatus.value = 'offline'
  }
}

async function runGlobalSearch() {
  const query = globalQuery.value.trim()
  if (!query || searchLoading.value) return

  searchLoading.value = true
  searchOpen.value = true
  searchError.value = ''
  hasSearched.value = true
  releaseResults.value = []
  modelResults.value = []

  const [releaseResult, rankingResult] = await Promise.allSettled([
    getReleases({ page: 1, per_page: 6, q: query }),
    getRankings({ as_of: '2026-11-26' })
  ])

  if (releaseResult.status === 'fulfilled') {
    releaseResults.value = releaseResult.value.data?.items || []
  }

  if (rankingResult.status === 'fulfilled') {
    const boards = rankingResult.value.data?.boards || {}
    const seen = new Set()
    modelResults.value = Object.values(boards)
      .flatMap(rows => Array.isArray(rows) ? rows : [])
      .filter(model => {
        const id = model.model_id || model.id
        if (!id || seen.has(id)) return false
        seen.add(id)
        const haystack = `${model.model_name || ''} ${model.model_id || ''}`.toLowerCase()
        return haystack.includes(query.toLowerCase())
      })
      .slice(0, 6)
  }

  if (releaseResult.status === 'rejected' && rankingResult.status === 'rejected') {
    searchError.value = getApiErrorMessage(releaseResult.reason, '搜索服务暂时不可用。')
  }

  searchLoading.value = false
}

function openReleaseResult(item) {
  const id = item.id || item.event_id
  router.push({
    path: '/releases',
    query: {
      q: globalQuery.value.trim(),
      ...(id ? { focus: id } : {})
    }
  })
  searchOpen.value = false
}

function openModelResult(model) {
  router.push({
    path: '/rankings',
    query: { model: model.model_id || model.id }
  })
  searchOpen.value = false
}

function closeSearch() {
  searchOpen.value = false
}

onMounted(() => {
  checkService()
  document.addEventListener('click', handleGlobalPointer)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', handleGlobalPointer)
})
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-logo">A</div>
        <div>
          <div class="brand-name">APRI</div>
          <div class="brand-subtitle">INTELLIGENCE PLATFORM</div>
        </div>
      </div>

      <div class="workspace-label">WORKSPACE</div>

      <nav class="sidebar-nav" aria-label="主导航">
        <button
          v-for="item in menus"
          :key="item.key"
          type="button"
          class="nav-item"
          :class="{ active: route.path === item.path }"
          :aria-current="route.path === item.path ? 'page' : undefined"
          @click="navigate(item)"
        >
          <span class="nav-icon">{{ item.icon }}</span>
          <span>{{ item.name }}</span>
          <span v-if="route.path === item.path" class="active-mark"></span>
        </button>
      </nav>

      <div class="sidebar-bottom">
        <span class="online-status" :class="`status-${serviceStatus}`"></span>
        <div>
          <div class="online-title">本地数据服务</div>
          <div class="online-subtitle">LOCAL ENVIRONMENT</div>
        </div>
      </div>
    </aside>

    <main class="main-area">
      <header class="topbar">
        <div class="breadcrumb">
          <span>APRI</span>
          <span class="breadcrumb-separator">/</span>
          {{ pageTitle }}
        </div>

        <div class="topbar-tools">
          <div class="global-search-wrap">
            <el-input
              v-model="globalQuery"
              class="global-search-input"
              placeholder="搜索模型、厂商或发布事件"
              clearable
              @keyup.enter="runGlobalSearch"
              @focus="searchOpen = hasSearched"
            >
              <template #prefix><el-icon><Search /></el-icon></template>
              <template #append>
                <el-button :loading="searchLoading" @click="runGlobalSearch">搜索</el-button>
              </template>
            </el-input>

            <div v-if="searchOpen" class="global-search-results">
              <div class="global-search-heading">
                <strong>全局搜索结果</strong>
                <el-button text circle size="small" @click="closeSearch">
                  <el-icon><Close /></el-icon>
                </el-button>
              </div>

              <div v-if="searchLoading" class="global-search-empty">正在搜索数据...</div>
              <div v-else-if="searchError" class="global-search-error">{{ searchError }}</div>
              <template v-else>
                <div v-if="releaseResults.length" class="global-search-group">
                  <span class="global-search-label">发布事件</span>
                  <button
                    v-for="item in releaseResults"
                    :key="item.id"
                    type="button"
                    class="global-search-result"
                    @click="openReleaseResult(item)"
                  >
                    <span>
                      <strong>{{ item.data?.title || item.title || '未命名事件' }}</strong>
                      <small>{{ item.data?.vendor || item.vendor || '未知厂商' }}</small>
                    </span>
                    <el-icon><ArrowRight /></el-icon>
                  </button>
                </div>

                <div v-if="modelResults.length" class="global-search-group">
                  <span class="global-search-label">模型</span>
                  <button
                    v-for="model in modelResults"
                    :key="model.model_id || model.id"
                    type="button"
                    class="global-search-result"
                    @click="openModelResult(model)"
                  >
                    <span>
                      <strong>{{ model.model_name }}</strong>
                      <small>{{ model.model_id }} · Rank {{ model.rank ?? '--' }}</small>
                    </span>
                    <el-icon><ArrowRight /></el-icon>
                  </button>
                </div>

                <div
                  v-if="!releaseResults.length && !modelResults.length"
                  class="global-search-empty"
                >没有找到匹配结果。可以尝试模型名称、厂商名称或发布标题。
                </div>
              </template>
            </div>
          </div>

          <div class="service-status">
            <span class="online-status" :class="`status-${serviceStatus}`"></span>
            {{ serviceStatusText }}
          </div>
          <div class="topbar-divider"></div>
          <div class="user-avatar">C</div>
        </div>
      </header>

      <router-view />
    </main>
  </div>
</template>
