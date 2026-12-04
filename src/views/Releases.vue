
<script setup>
import { ArrowRight, Link } from '@element-plus/icons-vue'
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { getApiErrorMessage, getSummary, getReleases, getReleaseDetail, getReviewQueue, getRankings } from '../api/http'

const route = useRoute()

const activeIntelTab = ref('records')
const reviewLoading = ref(false)
const reviewItems = ref([])
const reviewTotal = ref(0)
const reviewKeyword = ref('')
const reviewStatus = ref('needs_review')
const rankingSnapshot = ref(null)
const evaluationKind = ref('all')
const evaluationDetailVisible = ref(false)
const selectedEvaluation = ref(null)
const dateSortOrder = ref('descending')
const evaluationKeyword = ref('')
const loading = ref(false)
const detailLoading = ref(false)
const error = ref('')

const summary = ref(null)
const releases = ref([])
const total = ref(0)

const evaluationRows = computed(() => {
  const snapshot = rankingSnapshot.value || {}
  const rows = []
  ;(snapshot.benchmark_cohorts || []).forEach(cohort => {
    ;(cohort.items || []).forEach(item => rows.push({
      kind: 'benchmark', kindLabel: '评测',
      title: item.model_name || item.model_id || '未命名模型',
      provider: cohort.publisher || cohort.config?.source_id || '--',
      category: cohort.config?.benchmark || '--',
      date: cohort.config?.leaderboard_date || '--',
      value: item.raw_score ?? item.score ?? '--',
      unit: cohort.config?.score_unit || '--',
      cohort: cohort.id, detail: { cohort, item },
      sourceUrl: item.evidence?.source_url || cohort.config?.source_url || ''
    }))
  })
  ;(snapshot.costs?.api || []).forEach(group => (group.items || []).forEach(item => rows.push({
    kind: 'api_price', kindLabel: 'API 价格',
    title: item.model_name || item.model_id || '未命名模型',
    provider: item.provider || group.provider || group.source_id || '--',
    category: `${group.currency || item.currency || '--'} · ${group.tier || item.tier || '--'}`,
    date: item.effective_on || item.observed_at || '--',
    value: item.input ?? item.input_price ?? '--', unit: '输入单价',
    cohort: item.id || '', detail: { group, item }, sourceUrl: item.evidence?.source_url || ''
  })))
  ;(snapshot.costs?.subscriptions || []).forEach(group => (group.items || []).forEach(item => rows.push({
    kind: 'subscription', kindLabel: '套餐',
    title: item.plan || item.offer || item.name || '未命名套餐',
    provider: item.provider || group.provider || '--',
    category: `${item.billing_period || '周期未注明'} · ${item.currency || group.currency || '--'}`,
    date: item.effective_on || item.observed_at || '--',
    value: item.price ?? '--', unit: item.currency || group.currency || '',
    cohort: item.id || '', detail: { group, item }, sourceUrl: item.evidence?.source_url || ''
  })))
  // Agent 配置计数由 Summary reference 提供；若无逐条记录，则不伪造记录行。
  const agentConfigs = snapshot.agent_config_records || snapshot.agent_configs || snapshot.costs?.agent_config || []
  if (Array.isArray(agentConfigs)) agentConfigs.forEach(item => rows.push({
    kind: 'agent_config', kindLabel: 'Agent 配置',
    title: item.name || item.model_name || item.config_name || item.id || 'Agent 配置记录',
    provider: item.provider || item.vendor || item.source_id || '--',
    category: item.config_type || item.agent_type || item.tier || '--',
    date: item.effective_on || item.observed_at || item.updated_at || '--',
    value: item.status || item.version || '--', unit: '',
    cohort: item.id || '', detail: item, sourceUrl: item.source_url || item.evidence?.source_url || ''
  }))
  const q = evaluationKeyword.value.trim().toLowerCase()
  return rows.filter(row => (evaluationKind.value === 'all' || row.kind === evaluationKind.value) &&
    (!q || `${row.title} ${row.provider} ${row.category}`.toLowerCase().includes(q)))
})

function openEvaluationDetail(row) {
  selectedEvaluation.value = row
  evaluationDetailVisible.value = true
}


const keyword = ref('')
const selectedVendor = ref('')
const selectedType = ref('')
const page = ref(1)
const pageSize = ref(10)

const drawerVisible = ref(false)
const selectedEvent = ref(null)
const evidence = ref([])

const vendorOptions = computed(() =>
  (summary.value?.vendors || []).map(value => ({
    label: value,
    value
  }))
)

const eventOptions = computed(() =>
  (summary.value?.event_types || []).map(value => ({
    label: eventLabel(value),
    value
  }))
)

const eventLabels = {
  api_availability: 'API 上线',
  api_update: 'API 更新',
  feature_update: '功能更新',
  model_deprecation: '模型停用',
  model_release: '模型发布',
  model_update: '模型更新',
  price_change: '价格调整',
  product_release: '产品发布',
  weights_available: '开放权重'
}

function eventLabel(type) {
  return eventLabels[type] || type || '未分类'
}

function vendorClass(vendor) {
  const key = String(vendor || '').toLowerCase()
  if (key.includes('google')) return 'vendor-google'
  if (key.includes('openai')) return 'vendor-openai'
  if (key.includes('anthropic')) return 'vendor-anthropic'
  if (key.includes('alibaba')) return 'vendor-alibaba'
  if (key.includes('deepseek')) return 'vendor-deepseek'
  if (key.includes('moonshot') || key.includes('kimi')) return 'vendor-moonshot'
  return 'vendor-default'
}

function eventColor(type) {
  const colors = {
    model_release: 'primary',
    product_release: 'success',
    api_update: 'info',
    api_availability: 'success',
    feature_update: 'warning',
    price_change: 'danger',
    model_deprecation: 'danger',
    model_update: 'primary',
    weights_available: 'success'
  }

  return colors[type] || 'info'
}

function eventData(row) {
  return row?.data || {}
}

function eventDate(row) {
  const data = eventData(row)
  return data.published_on || data.effective_on || '未知'
}

async function loadSummary() {
  const response = await getSummary()
  summary.value = response.data
}

async function loadReleases() {
  loading.value = true
  error.value = ''

  try {
    const response = await getReleases({
      page: page.value,
      per_page: pageSize.value,
      q: keyword.value.trim(),
      vendor: selectedVendor.value,
      event_type: selectedType.value,
      sort_by: 'published_on',
      sort_order: dateSortOrder.value
    })

    releases.value = response.data.items || []
    total.value = response.data.total || 0

  } catch (err) {
    console.error(err)
    error.value = getApiErrorMessage(err, '发布事件加载失败，请检查后端服务。')
  } finally {
    loading.value = false
  }
}

function toggleDateSort() {
  dateSortOrder.value = dateSortOrder.value === 'ascending' ? 'descending' : 'ascending'
  loadReleases()
}

async function searchReleases() {
  page.value = 1
  await loadReleases()
}

async function resetFilters() {
  keyword.value = ''
  selectedVendor.value = ''
  selectedType.value = ''
  dateSortOrder.value = 'descending'
  page.value = 1
  await loadReleases()
}

async function changePage(nextPage) {
  page.value = nextPage
  await loadReleases()
}

async function changePageSize(size) {
  pageSize.value = size
  page.value = 1
  await loadReleases()
}

async function openDetail(row) {
  drawerVisible.value = true
  detailLoading.value = true
  selectedEvent.value = null
  evidence.value = []

  try {
    const response = await getReleaseDetail(row.id)

    selectedEvent.value = response.data.event
    evidence.value = response.data.evidence || []

  } catch (err) {
    console.error(err)
    error.value = getApiErrorMessage(err, '无法获取发布事件详情。')
    drawerVisible.value = false
  } finally {
    detailLoading.value = false
  }
}


async function loadReviewQueue() {
  reviewLoading.value = true
  try {
    const response = await getReviewQueue({ page: 1, per_page: 50, q: reviewKeyword.value.trim(), status: reviewStatus.value })
    const data = response.data || {}
    reviewItems.value = data.items || data.results || data.records || []
    reviewTotal.value = Number(data.total ?? data.pagination?.total ?? reviewItems.value.length)
  } catch (err) {
    error.value = getApiErrorMessage(err, '审核队列加载失败')
  } finally { reviewLoading.value = false }
}

async function loadEvaluationPricing() {
  try { const response = await getRankings({ as_of: '2026-11-26' }); rankingSnapshot.value = response.data }
  catch (err) { error.value = getApiErrorMessage(err, '评测与价格摘要加载失败') }
}

function selectIntelTab(tab) {
  activeIntelTab.value = tab
  if (tab === 'review') loadReviewQueue()
  if (tab === 'evaluation') loadEvaluationPricing()
}

function openSource(url) {
  if (!url) return
  window.open(url, '_blank', 'noopener,noreferrer')
}

onMounted(async () => {
  try {
    // 支持从全局搜索或其他页面带条件进入发布监测页
    keyword.value = typeof route.query.q === 'string' ? route.query.q : ''
    await loadSummary()
    await loadReleases()

    const focusId = route.query.focus
    if (typeof focusId === 'string') {
      const target = releases.value.find(item => String(item.id) === focusId)
      if (target) await openDetail(target)
    }
  } catch (err) {
    console.error(err)
    error.value = '初始化失败，请检查 Flask 服务。'
  }
})

watch(
  () => [route.query.q, route.query.focus],
  async ([query, focusId]) => {
    if (typeof query === 'string' && keyword.value !== query) {
      keyword.value = query
      page.value = 1
      await loadReleases()
    }

    if (typeof focusId === 'string') {
      const target = releases.value.find(item => String(item.id) === focusId)
      if (target) await openDetail(target)
    }
  }
)
</script>

<template>
  <div class="releases-page">

    <!-- 标题区域 -->
    <div class="release-page-header">
      <div>
        <div class="eyebrow">AI RELEASE MONITORING</div>
        <h1>大模型情报发布</h1>
        <p>集中查看发布记录、审核队列，以及模型评测与价格信息。</p>
      </div>

      <el-button
        type="primary"
        :loading="loading"
        @click="loadReleases"
      >
        刷新
      </el-button>
    </div>

    <!-- 错误提示 -->
    <el-alert
      v-if="error"
      :title="error"
      type="error"
      show-icon
      :closable="true"
      class="release-error"
    />

    <nav class="intel-tabs" aria-label="发布情报分类">
      <button :class="{ active: activeIntelTab === 'records' }" @click="selectIntelTab('records')">发布记录</button>
      <button :class="{ active: activeIntelTab === 'review' }" @click="selectIntelTab('review')">审核队列</button>
      <button :class="{ active: activeIntelTab === 'evaluation' }" @click="selectIntelTab('evaluation')">评测与价格</button>
    </nav>

    <section v-if="activeIntelTab === 'review'" class="release-panel intel-secondary-panel">
      <div class="release-filter-header">
        <div><h3>审核队列检索</h3><p>Review queue discovery and filtering</p></div>
        <span class="total-label">共 {{ reviewTotal }} 条记录</span>
      </div>
      <div class="intel-filter-row">
        <el-input v-model="reviewKeyword" placeholder="搜索标题、模型或厂商" clearable @keyup.enter="loadReviewQueue" />
        <el-select v-model="reviewStatus" @change="loadReviewQueue"><el-option label="待审核" value="needs_review"/><el-option label="全部状态" value=""/></el-select>
        <el-button type="primary" :loading="reviewLoading" @click="loadReviewQueue">查询</el-button>
      </div>
      <el-table :data="reviewItems" v-loading="reviewLoading" class="dark-table">
        <el-table-column label="记录" min-width="260"><template #default="{row}"><strong>{{ row.data?.title || row.title || row.model_name || row.event?.title || '待审核记录' }}</strong></template></el-table-column>
        <el-table-column label="来源"><template #default="{row}">{{ row.data?.vendor || row.vendor || row.source_id || '--' }}</template></el-table-column>
        <el-table-column label="日期"><template #default="{row}">{{ row.data?.published_on || row.published_on || row.observed_at || '--' }}</template></el-table-column>
        <el-table-column label="状态"><template #default><el-tag type="warning">待审核</el-tag></template></el-table-column>
      </el-table>
      <el-empty v-if="!reviewLoading && !reviewItems.length" description="当前没有待审核记录" />
    </section>

    <section v-if="activeIntelTab === 'evaluation'" class="release-panel">
      <div class="release-filter-header"><div><h3>评测与价格检索</h3><p>Benchmark, API Pricing, Subscription & Agent Configuration</p></div><span class="total-label">共 {{ evaluationRows.length }} 条记录</span></div>
      <div class="filter-form intel-evaluation-filters">
        <div class="filter-field search-field"><label>关键词搜索</label><el-input v-model="evaluationKeyword" placeholder="搜索模型、套餐或厂商" clearable /></div>
        <div class="filter-field"><label>记录类型</label><el-select v-model="evaluationKind" style="width:100%"><el-option label="全部类型" value="all"/><el-option label="评测" value="benchmark"/><el-option label="API 价格" value="api_price"/><el-option label="套餐" value="subscription"/><el-option label="Agent 配置" value="agent_config"/></el-select></div>
        <div class="filter-actions"><el-button type="primary" @click="loadEvaluationPricing">刷新</el-button></div>
      </div>
      <div class="release-list-heading"><span>评测与价格记录</span><span>{{ evaluationRows.length }} RESULTS</span></div>
      <el-table :data="evaluationRows" class="dark-table release-record-table" empty-text="当前筛选条件下没有记录" @row-click="openEvaluationDetail">
        <el-table-column label="类型" width="115"><template #default="{row}"><el-tag :type="row.kind==='benchmark'?'success':row.kind==='api_price'?'info':'warning'" effect="plain">{{ row.kindLabel }}</el-tag></template></el-table-column>
        <el-table-column label="名称" min-width="220"><template #default="{row}"><strong>{{ row.title }}</strong></template></el-table-column>
        <el-table-column label="厂商 / 来源" min-width="150" prop="provider" />
        <el-table-column label="测试 / 计费口径" min-width="220" prop="category" />
        <el-table-column label="日期" min-width="150" prop="date" />
        <el-table-column label="记录值" min-width="130"><template #default="{row}">{{ row.value }} {{ row.unit }}</template></el-table-column>
      </el-table>
      <el-empty v-if="!rankingSnapshot" description="评测与价格数据加载中或暂不可用" />
    </section>

    <el-drawer v-model="evaluationDetailVisible" title="评测与价格详情" size="560px" destroy-on-close>
      <template v-if="selectedEvaluation"><div class="detail-content"><el-tag>{{ selectedEvaluation.kindLabel }}</el-tag><h2>{{ selectedEvaluation.title }}</h2><p>厂商 / 来源：{{ selectedEvaluation.provider }}</p><p>测试 / 计费口径：{{ selectedEvaluation.category }}</p><p>日期：{{ selectedEvaluation.date }}</p><p>记录值：{{ selectedEvaluation.value }} {{ selectedEvaluation.unit }}</p><p v-if="selectedEvaluation.cohort">记录 ID：{{ selectedEvaluation.cohort }}</p><el-link v-if="selectedEvaluation.sourceUrl" :href="selectedEvaluation.sourceUrl" target="_blank" type="primary">打开官方来源</el-link><pre class="evaluation-json">{{ JSON.stringify(selectedEvaluation.detail, null, 2) }}</pre></div></template>
    </el-drawer>

    <!-- 搜索筛选 -->
    <section v-if="activeIntelTab === 'records'" class="release-panel">

      <div class="release-filter-header">
        <div>
          <h3>发布事件检索</h3>
          <p>Release event discovery and filtering</p>
        </div>
        <span class="total-label">
          共 {{ total }} 条记录
        </span>
      </div>

      <div class="filter-form">

        <div class="filter-field search-field">
          <label>关键词搜索</label>
          <el-input
            v-model="keyword"
            placeholder="输入标题、摘要、厂商或模型 ID"
            clearable
            @keyup.enter="searchReleases"
            @clear="searchReleases"
          >
            <template #prefix>
              <span>⌕</span>
            </template>
          </el-input>
        </div>

        <div class="filter-field">
          <label>厂商</label>
          <el-select
            v-model="selectedVendor"
            placeholder="全部厂商"
            clearable
            style="width: 100%"
          >
            <el-option
              v-for="item in vendorOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </div>

        <div class="filter-field">
          <label>事件类型</label>
          <el-select
            v-model="selectedType"
            placeholder="全部类型"
            clearable
            style="width: 100%"
          >
            <el-option
              v-for="item in eventOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </div>

        <div class="filter-actions">
          <el-button type="primary" @click="searchReleases">
            查询
          </el-button>

          <el-button @click="resetFilters">
            重置
          </el-button>
        </div>

      </div>

      <!-- 列表 -->
      <div class="release-list-heading">
        <span>事件列表</span>
        <span>{{ total }} RESULTS</span>
      </div>

      <el-table
        :data="releases"
        v-loading="loading"
        class="dark-table release-record-table release-record-table-wide"
        empty-text="没有找到符合条件的发布事件"
        :default-sort="{ prop: 'published_on', order: 'descending' }"
        @sort-change="({ order }) => { dateSortOrder = order === 'ascending' ? 'ascending' : 'descending'; searchReleases() }"
        @row-click="openDetail"
      >
        <el-table-column label="厂商" min-width="170" width="18%">
          <template #default="{ row }"><strong class="vendor-name" :class="vendorClass(eventData(row).vendor)">{{ eventData(row).vendor || '未知厂商' }}</strong></template>
        </el-table-column>
        <el-table-column label="发布标题" min-width="420" width="44%">
          <template #default="{ row }"><strong>{{ eventData(row).title || '无标题' }}</strong><div class="release-table-summary">{{ eventData(row).summary || '暂无摘要信息' }}</div></template>
        </el-table-column>
        <el-table-column label="事件类型" min-width="165" width="18%">
          <template #default="{ row }"><el-tag :type="eventColor(eventData(row).event_type)" effect="plain">{{ eventLabel(eventData(row).event_type) }}</el-tag></template>
        </el-table-column>
        <el-table-column label="发布日期" prop="published_on" min-width="175" width="20%" sortable="custom">
          <template #default="{ row }">{{ eventDate(row) }}</template>
        </el-table-column>
      </el-table>

      <!-- 分页 -->
      <div class="release-pagination">
        <el-pagination
          :current-page="page"
          :page-size="pageSize"
          :page-sizes="[10, 15, 20, 30]"
          :total="total"
          layout="total, sizes, prev, pager, next, jumper"
          background
          @current-change="changePage"
          @size-change="changePageSize"
        />
      </div>

    </section>

    <!-- 详情抽屉 -->
    <el-drawer
      v-model="drawerVisible"
      title="发布事件详情"
      size="560px"
      class="release-detail-drawer"
      destroy-on-close
    >

      <div v-loading="detailLoading" class="detail-content">

        <template v-if="selectedEvent">

          <div class="detail-eyebrow">
            RELEASE INTELLIGENCE
          </div>

          <h2>{{ selectedEvent.data?.title }}</h2>

          <div class="detail-tags">
            <el-tag type="primary">
              {{ selectedEvent.data?.vendor }}
            </el-tag>

            <el-tag :type="eventColor(selectedEvent.data?.event_type)">
              {{ eventLabel(selectedEvent.data?.event_type) }}
            </el-tag>
          </div>

          <div class="detail-section">
            <h3>事件摘要</h3>
            <p>{{ selectedEvent.data?.summary || '暂无摘要信息' }}</p>
          </div>

          <div class="detail-section">
            <h3>基础信息</h3>

            <div class="detail-info-grid">
              <span>厂商</span>
              <strong>{{ selectedEvent.data?.vendor || '未知' }}</strong>

              <span>事件类型</span>
              <strong>{{ eventLabel(selectedEvent.data?.event_type) }}</strong>

              <span>发布日期</span>
              <strong>{{ selectedEvent.data?.published_on || '未提供' }}</strong>

              <span>生效日期</span>
              <strong>{{ selectedEvent.data?.effective_on || '未提供' }}</strong>

              <span>模型版本</span>
              <strong>{{ selectedEvent.data?.model_version || '未提供' }}</strong>

              <span>事件 ID</span>
              <strong class="detail-id">{{ selectedEvent.id }}</strong>
            </div>
          </div>

          <div
            v-if="selectedEvent.data?.model_ids?.length"
            class="detail-section"
          >
            <h3>涉及模型</h3>
            <div class="model-tags">
              <el-tag
                v-for="model in selectedEvent.data.model_ids"
                :key="model"
                effect="plain"
              >
                {{ model }}
              </el-tag>
            </div>
          </div>

          <div class="detail-section">
            <h3>官方来源</h3>

            <el-button
              v-if="selectedEvent.data?.locator"
              type="primary"
              plain
              @click="openSource(selectedEvent.data.locator)"
            >
              <el-icon><Link /></el-icon>
              打开官方来源
            </el-button>

            <span v-else class="muted-text">
              暂无官方来源链接
            </span>
          </div>

          <div class="detail-section">
            <div class="evidence-heading">
              <h3>已核对的采集证据</h3>
              <el-tag type="success">
                {{ evidence.length }} 条
              </el-tag>
            </div>

            <div v-if="evidence.length" class="evidence-list">

              <div
                v-for="item in evidence"
                :key="item.source_entry_id"
                class="evidence-item"
              >
                <strong>{{ item.source_id }}</strong>

                <p>发布日期：{{ item.published_on || '未知' }}</p>

                <p>核对日期：{{ item.reviewed_on || '未知' }}</p>

                <el-button
                  v-if="item.source_url"
                  link
                  type="primary"
                  @click="openSource(item.source_url)"
                >
                  查看证据原文
                </el-button>
              </div>

            </div>

            <el-empty
              v-else
              :image-size="65"
              description="当前没有已关联的采集证据"
            />

          </div>

        </template>

      </div>
    </el-drawer>

  </div>
</template>

<style scoped>
.intel-tabs{display:flex;gap:10px;border-bottom:1px solid var(--border-color,#29405c);margin:18px 0 22px}.intel-tabs button{background:transparent;border:0;border-bottom:3px solid transparent;color:var(--text-secondary,#9bb0ca);padding:10px 17px;font:inherit;font-size:13px;line-height:1.4;cursor:pointer}.intel-tabs button.active{color:#55a2ff;border-color:#4388ff;font-weight:700}.intel-secondary-panel{background:var(--panel-bg,#132238);border:1px solid var(--border-color,#29405c);border-radius:14px;padding:20px;margin-bottom:20px}.intel-filter-row{display:grid;grid-template-columns:minmax(240px,1fr) 180px 100px;gap:12px;margin-bottom:16px}.intel-count{padding:12px 0;color:#8fa8c7}.intel-overview-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}.intel-overview-grid article{background:#1a2b42;border-radius:10px;padding:18px;display:grid;gap:8px}.intel-overview-grid strong{font-size:28px}.intel-overview-grid small{color:#8fa8c7}.intel-shortcuts{display:flex;gap:12px;margin-top:20px}@media(max-width:760px){.intel-filter-row,.intel-overview-grid{grid-template-columns:1fr}}
</style>

<style scoped>
.vendor-name{font-weight:700}.vendor-google{color:#65a5ff}.vendor-openai{color:#20c6b6}.vendor-anthropic{color:#d6a6ff}.vendor-alibaba{color:#ffb65e}.vendor-deepseek{color:#64c7ff}.vendor-moonshot{color:#e58bd5}.vendor-default{color:#8eb8ff}.evaluation-json{white-space:pre-wrap;overflow:auto;max-height:38vh;background:#0d192a;padding:12px;border-radius:8px;color:#a9c5e5;font-size:12px}.intel-evaluation-filters{grid-template-columns:minmax(280px,1.5fr) minmax(180px,.7fr) auto}
</style>

<style>
.release-record-table-wide{width:100%}.release-record-table-wide .el-table__inner-wrapper,.release-record-table-wide .el-table__header-wrapper table,.release-record-table-wide .el-table__body-wrapper table{width:100%!important}.intel-secondary-panel .release-filter-header{margin-bottom:18px}.intel-secondary-panel .release-filter-header h3{margin:0 0 5px}.intel-secondary-panel .release-filter-header p{margin:0;color:#7894b7;font-size:12px}
</style>
