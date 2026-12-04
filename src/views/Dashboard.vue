
<script setup>
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import * as echarts from 'echarts'
import { getApiErrorMessage, getSummary, getReleases, getReviewQueue } from '../api/http'

const router = useRouter()

// ===============================
// 1. 页面状态
// ===============================

const loading = ref(false)
const error = ref('')
const summary = ref(null)
const releases = ref([])
const allReleases = ref([])
const reviewQueue = ref([])
const reviewQueueTotal = ref(0)
const reviewQueueError = ref('')
const selectedVendor = ref('')

// 正确绑定 Vue 模板 DOM ref
const vendorChartEl = ref(null)
const eventChartEl = ref(null)
const trendChartEl = ref(null)
const assetsChartEl = ref(null)

const charts = {
  vendor: null,
  event: null,
  trend: null,
  assets: null
}

const chartElements = {
  vendor: vendorChartEl,
  event: eventChartEl,
  trend: trendChartEl,
  assets: assetsChartEl
}

let resizeHandler = null

// ===============================
// 2. 数据字段与标签
// ===============================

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

const referenceLabels = {
  agent_config: 'Agent 配置',
  api_price: 'API 价格',
  benchmark_result: 'Benchmark 评测',
  subscription: '套餐'
}

const filteredVendorReleases = computed(() =>
  selectedVendor.value
    ? allReleases.value.filter(row => getVendor(row) === selectedVendor.value)
    : allReleases.value
)

const filteredRecentReleases = computed(() =>
  [...filteredVendorReleases.value]
    .sort((a, b) => (getDate(b) || '').localeCompare(getDate(a) || ''))
    .slice(0, 5)
)

const referenceColors = [
  '#4388ff',
  '#20d6c5',
  '#a78bfa',
  '#f0b45a'
]

function eventLabel(type) {
  return eventLabels[type] || type || '未分类'
}

function getVendor(row) {
  return row?.data?.vendor || '未知厂商'
}

function getDate(row) {
  return row?.data?.published_on ||
    row?.data?.effective_on ||
    null
}

function formatNumber(value) {
  return Number(value || 0).toLocaleString('zh-CN')
}

// ===============================
// 3. 统计卡片数据
// ===============================

const vendorCount = computed(() => {
  return summary.value?.vendors?.length ?? 0
})

const eventTypeCount = computed(() => {
  return summary.value?.event_types?.length ?? 0
})

const referenceCount = computed(() => {
  const reference = summary.value?.reference || {}

  return Object.values(reference).reduce(
    (total, value) => total + Number(value || 0),
    0
  )
})

const reviewCount = computed(() => Number(summary.value?.review?.needs_review ?? reviewQueueTotal.value ?? 0))

const benchmarkCount = computed(() => Number(summary.value?.reference?.benchmark_result || 0))
const apiPriceCount = computed(() => Number(summary.value?.reference?.api_price || 0))
const subscriptionCount = computed(() => Number(summary.value?.reference?.subscription || 0))

// ===============================
// 4. ECharts 通用配置
// ===============================

const baseTextStyle = {
  color: '#9eacc1',
  fontFamily: 'Inter, Microsoft YaHei, sans-serif'
}

function getBaseOption() {
  return {
    backgroundColor: 'transparent',
    animation: true,
    animationDuration: 700,
    textStyle: baseTextStyle
  }
}

function showEmpty(chart, message) {
  if (!chart) return

  chart.clear()

  chart.setOption({
    backgroundColor: 'transparent',
    title: {
      text: message,
      left: 'center',
      top: 'middle',
      textStyle: {
        color: '#71849e',
        fontSize: 13,
        fontWeight: 400
      }
    }
  })
}

function setChart(key, option) {
  const element = chartElements[key].value

  if (!element) {
    console.warn(`图表容器不存在：${key}`)
    return
  }

  if (!charts[key]) {
    charts[key] = echarts.init(element, 'dark')
  }

  charts[key].setOption(option, true)
}

// ===============================
// 5. 厂商发布分布
// ===============================

function selectVendor(vendor) {
  selectedVendor.value = selectedVendor.value === vendor ? '' : vendor
  nextTick(() => updateCharts())
}

function buildVendorChart() {
  const counts = {}

  allReleases.value.forEach(row => {
    const vendor = getVendor(row)
    counts[vendor] = (counts[vendor] || 0) + 1
  })

  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1])

  if (!entries.length) {
    showEmpty(charts.vendor, '暂无厂商发布数据')
    return
  }

  setChart('vendor', {
    ...getBaseOption(),
    tooltip: {
      trigger: 'item',
      backgroundColor: '#17253b',
      borderColor: '#34445d',
      textStyle: { color: '#ffffff', fontSize: 13 },
      formatter: params => `${params.name}<br/>发布事件：${params.value} 条<br/>占比：${params.percent}%`
    },
    legend: {
      type: 'scroll',
      orient: 'vertical',
      right: 8,
      top: 'middle',
      itemWidth: 11,
      itemHeight: 11,
      itemGap: 12,
      textStyle: { color: '#b8c5d8', fontSize: 12 }
    },
    series: [{
      name: '厂商发布分布',
      type: 'pie',
      radius: ['43%', '72%'],
      center: ['37%', '49%'],
      selectedMode: 'single',
      selectedOffset: 9,
      minShowLabelAngle: 8,
      avoidLabelOverlap: true,
      itemStyle: {
        borderColor: '#121f33',
        borderWidth: 3,
        borderRadius: 5,
        opacity: 0.92
      },
      label: {
        show: true,
        color: '#d8e4f4',
        fontSize: 11,
        formatter: params => params.percent >= 9 ? `${params.percent}%` : ''
      },
      labelLine: { lineStyle: { color: '#647995' } },
      data: entries.map(([name, value]) => ({
        name,
        value,
        selected: selectedVendor.value === name,
        itemStyle: selectedVendor.value && selectedVendor.value !== name
          ? { opacity: 0.28 }
          : { opacity: 0.95 }
      })),
      color: ['#4388ff', '#20d6c5', '#a78bfa', '#f0b45a', '#f4779d', '#5bcae8', '#8bcf77', '#e08b54', '#8c9db5']
    }]
  })

  charts.vendor.off('click')
  charts.vendor.on('click', params => {
    if (params?.name) selectVendor(params.name)
  })
}

// ===============================
// 6. 事件类型分布
// ===============================

function buildEventChart() {
  const counts = {}
  filteredVendorReleases.value.forEach(row => {
    const type = row?.data?.event_type || 'unknown'
    counts[type] = (counts[type] || 0) + 1
  })

  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1])
  if (!entries.length) {
    showEmpty(charts.event, '暂无事件分类数据')
    return
  }

  setChart('event', {
    ...getBaseOption(),
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      backgroundColor: '#17253b',
      borderColor: '#34445d',
      textStyle: { color: '#ffffff', fontSize: 13 },
      formatter: params => `${params[0].name}<br/>事件数量：${params[0].value} 条`
    },
    grid: { left: 105, right: 35, top: 18, bottom: 22 },
    xAxis: {
      type: 'value',
      minInterval: 1,
      axisLabel: { color: '#9eacc1', fontSize: 12 },
      splitLine: { lineStyle: { color: '#263850' } }
    },
    yAxis: {
      type: 'category',
      inverse: true,
      data: entries.map(item => eventLabel(item[0])),
      axisLabel: { color: '#c2cee0', fontSize: 12 },
      axisLine: { show: false },
      axisTick: { show: false }
    },
    series: [{
      name: '事件数量',
      type: 'bar',
      barWidth: 17,
      data: entries.map(item => item[1]),
      itemStyle: {
        borderRadius: [0, 6, 6, 0],
        color: new echarts.graphic.LinearGradient(0, 0, 1, 0, [
          { offset: 0, color: '#286ce0' },
          { offset: 1, color: '#20d6c5' }
        ])
      },
      label: { show: true, position: 'right', color: '#d8e4f4', fontSize: 11 }
    }]
  })
}

// ===============================
// 7. 产品发布趋势
// ===============================

function buildTrendChart() {
  const counts = {}

  filteredVendorReleases.value.forEach(row => {
    const date = getDate(row)
    if (!date) return
    const month = String(date).slice(0, 7)
    if (!/^\d{4}-\d{2}$/.test(month)) return
    counts[month] = (counts[month] || 0) + 1
  })

  const entries = Object.entries(counts)
    .sort((a, b) => a[0].localeCompare(b[0]))

  if (!entries.length) {
    showEmpty(charts.trend, '暂无发布日期数据')
    return
  }

  setChart('trend', {
    ...getBaseOption(),

    tooltip: {
      trigger: 'axis',
      backgroundColor: '#17253b',
      borderColor: '#34445d',
      textStyle: { color: '#ffffff' },
      formatter: params => {
        const item = params[0]
        return `${item.axisValue.slice(0, 4)}年${item.axisValue.slice(5, 7)}月<br/>发布事件：${item.value} 条`
      }
    },

    grid: {
      left: 50,
      right: 30,
      top: 25,
      bottom: 45
    },

    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: entries.map(item => item[0]),

      axisLabel: {
        color: '#a9bbd2',
        fontSize: 12,
        rotate: 0,
        interval: 0,
        formatter: value => `${value.slice(0, 4)}年${value.slice(5, 7)}月`
      },

      axisLine: {
        lineStyle: { color: '#34445d' }
      }
    },

    yAxis: {
      type: 'value',
      minInterval: 1,

      axisLabel: {
        color: '#8493aa',
        fontSize: 10
      },

      splitLine: {
        lineStyle: { color: '#26364d' }
      }
    },

    series: [{
      name: '发布事件',
      type: 'line',
      smooth: true,
      data: entries.map(item => item[1]),

      symbol: 'circle',
      symbolSize: 7,

      lineStyle: {
        width: 3,
        color: '#20d6c5',
        shadowBlur: 10,
        shadowColor: '#20d6c555'
      },

      itemStyle: {
        color: '#20d6c5',
        borderColor: '#121f33',
        borderWidth: 2
      },

      areaStyle: {
        color: new echarts.graphic.LinearGradient(
          0, 0, 0, 1,
          [
            { offset: 0, color: '#20d6c545' },
            { offset: 1, color: '#20d6c500' }
          ]
        )
      }
    }]
  })
}

// ===============================
// 8. 数据资产构成
// ===============================

function buildAssetsChart() {
  let entries = []
  let seriesName = '数据资产'

  if (selectedVendor.value) {
    // 聚焦厂商时，第四张图同步切换为该厂商发布来源构成。
    const sourceCounts = {}

    filteredVendorReleases.value.forEach(row => {
      const rawSource = row?.data?.source_url || row?.source_url ||
        row?.data?.source_id || row?.source_id || ''
      let source = '来源未注明'

      if (rawSource) {
        try {
          source = String(rawSource).startsWith('http')
            ? new URL(rawSource).hostname.replace(/^www\./, '')
            : String(rawSource)
        } catch {
          source = String(rawSource)
        }
      }

      sourceCounts[source] = (sourceCounts[source] || 0) + 1
    })

    entries = Object.entries(sourceCounts).sort((a, b) => b[1] - a[1])
    seriesName = `${selectedVendor.value} 发布来源`
  } else {
    const reference = summary.value?.reference || {}
    entries = Object.entries(reference)
      .filter(([, value]) => Number(value) > 0)
      .map(([key, value]) => [referenceLabels[key] || key, Number(value)])
  }

  if (!entries.length) {
    showEmpty(charts.assets, '暂无可展示的数据')
    return
  }

  setChart('assets', {
    ...getBaseOption(),
    tooltip: {
      trigger: 'item',
      backgroundColor: '#17253b',
      borderColor: '#34445d',
      textStyle: { color: '#ffffff', fontSize: 12 },
      formatter: params => `${params.name}<br/>记录数量：${params.value}<br/>占比：${params.percent}%`
    },
    legend: {
      type: 'scroll',
      orient: 'vertical',
      right: 5,
      top: 'center',
      textStyle: { color: '#b3c1d4', fontSize: 12 },
      itemWidth: 10,
      itemHeight: 10,
      itemGap: 12
    },
    series: [{
      name: seriesName,
      type: 'pie',
      radius: ['43%', '72%'],
      center: ['37%', '49%'],
      itemStyle: { borderColor: '#121f33', borderWidth: 3 },
      label: {
        show: true,
        position: 'inside',
        color: '#ffffff',
        fontSize: 11,
        formatter: '{c}'
      },
      data: entries.map(([name, value]) => ({ name, value: Number(value) })),
      color: referenceColors
    }]
  })
}

// ===============================
// 9. 更新全部图表
// ===============================

async function updateCharts() {
  await nextTick()

  buildVendorChart()
  buildEventChart()
  buildTrendChart()
  buildAssetsChart()

  Object.values(charts).forEach(chart => {
    chart?.resize()
  })
}

// ===============================
// 10. 加载真实后端数据
// ===============================

async function loadDashboard() {
  if (loading.value) return

  loading.value = true
  error.value = ''

  try {
    const [summaryResponse, firstReleasesResponse, reviewResponse] = await Promise.allSettled([
      getSummary(),
      getReleases({ page: 1, per_page: 100 }),
      getReviewQueue({ page: 1, per_page: 5, q: '', status: 'needs_review' })
    ])

    if (summaryResponse.status === 'rejected') throw summaryResponse.reason
    if (firstReleasesResponse.status === 'rejected') throw firstReleasesResponse.reason

    summary.value = summaryResponse.value.data
    if (reviewResponse.status === 'fulfilled') {
      const reviewData = reviewResponse.value.data || {}
      reviewQueue.value = reviewData.items || reviewData.results || reviewData.records || []
      reviewQueueTotal.value = Number(reviewData.total ?? reviewData.pagination?.total ?? reviewData.meta?.total ?? reviewQueue.value.length)
      reviewQueueError.value = ''
    } else {
      reviewQueue.value = []
      reviewQueueError.value = getApiErrorMessage(reviewResponse.reason, '审核队列暂不可用')
    }

    // 先读取第一页，再根据后端分页元数据补齐，避免趋势图只统计部分记录。
    const firstPage = firstReleasesResponse.value.data || {}
    const collected = [...(firstPage.items || [])]
    const pagination = firstPage.pagination || firstPage.meta || firstPage.page_info || {}
    const total = Number(pagination.total ?? firstPage.total ?? collected.length)
    const pageSize = Number(pagination.per_page ?? 100) || 100
    const totalPages = Number(pagination.pages ?? pagination.total_pages ?? Math.ceil(total / pageSize))

    for (let page = 2; page <= Math.min(totalPages, 20); page += 1) {
      const pageResponse = await getReleases({ page, per_page: pageSize })
      collected.push(...(pageResponse.data?.items || []))
    }

    // 按记录 ID 去重，避免分页边界重复造成趋势总数虚高。
    const unique = new Map()
    collected.forEach((row, index) => {
      unique.set(row.id || row.data?.id || `row-${index}`, row)
    })
    allReleases.value = [...unique.values()]

    releases.value = [...allReleases.value]
      .sort((a, b) => {
        return (getDate(b) || '').localeCompare(
          getDate(a) || ''
        )
      })
      .slice(0, 5)

    await updateCharts()

  } catch (err) {
    console.error('Dashboard 加载失败：', err)

    error.value = getApiErrorMessage(err, '数据加载失败，请检查 Flask 后端是否正常运行。')

  } finally {
    loading.value = false
  }
}

function openReleaseFromDashboard(row) {
  if (!row?.id) return
  router.push({
    path: '/releases',
    query: { q: row.data?.title || '', focus: row.id }
  })
}

// ===============================
// 11. 生命周期与窗口适配
// ===============================

onMounted(async () => {
  await loadDashboard()

  resizeHandler = () => {
    Object.values(charts).forEach(chart => {
      chart?.resize()
    })
  }

  window.addEventListener('resize', resizeHandler)
})

onBeforeUnmount(() => {
  if (resizeHandler) {
    window.removeEventListener('resize', resizeHandler)
  }

  Object.values(charts).forEach(chart => {
    chart?.dispose()
  })
})
</script>

<template>
  <div class="dashboard" :class="{ 'dashboard-focus-mode': selectedVendor }">

    <!-- 页面标题 -->
    <div class="page-title-row">
      <div>
        <div class="eyebrow">INTELLIGENCE OVERVIEW</div>

        <h1>数据总览</h1>

        <p>
          全面掌握 AI 模型生态、产品发布与行业动态。
        </p>
      </div>

      <el-button
        type="primary"
        :loading="loading"
        @click="loadDashboard"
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
      :closable="false"
      class="dashboard-error"
    />

    <!-- 核心指标 -->
    <div class="section-title">
      <span class="section-dot"></span>
      核心数据指标
      <span class="section-en">KEY METRICS</span>
    </div>

    <div class="metrics-grid">

      <div class="metric-card metric-blue">
        <div class="metric-heading">
          <span>正式发布事件</span>
          <div class="metric-icon">◷</div>
        </div>

        <div class="metric-number">
          {{ summary ? formatNumber(summary.releases) : '--' }}
        </div>

        <div class="metric-foot">
          已入库的正式发布事件
        </div>

        <div class="metric-line"></div>
      </div>

      <div class="metric-card metric-cyan">
        <div class="metric-heading">
          <span>监测厂商</span>
          <div class="metric-icon">◈</div>
        </div>

        <div class="metric-number">
          {{ summary ? formatNumber(vendorCount) : '--' }}
        </div>

        <div class="metric-foot">
          已登记的厂商数量
        </div>

        <div class="metric-line"></div>
      </div>

      <div class="metric-card metric-purple">
        <div class="metric-heading">
          <span>事件类别</span>
          <div class="metric-icon">▤</div>
        </div>

        <div class="metric-number">
          {{ summary ? formatNumber(eventTypeCount) : '--' }}
        </div>

        <div class="metric-foot">
          系统识别的事件类别
        </div>

        <div class="metric-line"></div>
      </div>

      <div class="metric-card metric-amber">
        <div class="metric-heading">
          <span>参考数据记录</span>
          <div class="metric-icon">▦</div>
        </div>

        <div class="metric-number">
          {{ summary ? formatNumber(referenceCount) : '--' }}
        </div>

        <div class="metric-foot">
          评测、价格、套餐与配置
        </div>

        <div class="metric-line"></div>
      </div>

    </div>

    <!-- 图表区域 -->
    <div class="section-title chart-section-title">
      <span class="section-dot"></span>
      竞争情报分析
      <span class="section-en">INTELLIGENCE ANALYTICS</span>
    </div>

    <div class="charts-grid">

      <!-- 图表 1 -->
      <section class="panel chart-panel vendor-focus-panel">

        <div class="panel-heading">
          <div>
            <h3>厂商发布分布</h3>
            <p>Release distribution by vendor</p>
          </div>

          <span class="panel-index">01</span>
        </div>

        <div
          ref="vendorChartEl"
          class="chart-container"
        ></div>
        <div v-if="selectedVendor" class="vendor-focus-caption">
          正在聚焦：<strong>{{ selectedVendor }}</strong>
          <el-button link type="primary" @click="selectVendor(selectedVendor)">清除筛选</el-button>
        </div>

      </section>

      <!-- 图表 2 -->
      <section class="panel chart-panel">

        <div class="panel-heading">
          <div>
            <h3>事件类型分布</h3>
            <p>Event classification analysis</p>
          </div>

          <span class="panel-index">02</span>
        </div>

        <div
          ref="eventChartEl"
          class="chart-container"
        ></div>

      </section>

      <!-- 图表 3 -->
      <section class="panel chart-panel">

        <div class="panel-heading">
          <div>
            <h3>产品发布趋势</h3>
            <p>Release activity over time</p>
          </div>

          <span class="panel-index">03</span>
        </div>

        <div
          ref="trendChartEl"
          class="chart-container trend-chart"
        ></div>

      </section>

      <!-- 图表 4 -->
      <section class="panel chart-panel">

        <div class="panel-heading">
          <div>
            <h3>{{ selectedVendor ? `${selectedVendor} 发布来源构成` : '数据资产构成' }}</h3>
            <p>{{ selectedVendor ? 'Source distribution for selected vendor' : 'Reference data composition' }}</p>
          </div>

          <span class="panel-index">04</span>
        </div>

        <div
          ref="assetsChartEl"
          class="chart-container"
        ></div>

      </section>

    </div>

    <!-- 最近发布 -->
    <section class="panel release-panel">

      <div class="panel-heading release-heading release-heading-centered">
        <div>
          <h3>最近发布动态</h3>
          <p>Latest verified release events</p>
        </div>
        <span class="panel-index">05</span>
      </div>

      <el-table
        :data="filteredRecentReleases"
        v-loading="loading"
        class="dark-table dashboard-clickable-table"
        empty-text="暂无发布事件"
        @row-click="openReleaseFromDashboard"
      >

        <el-table-column
          label="厂商"
          min-width="135"
        >
          <template #default="{ row }">
            <span class="vendor-label">
              {{ getVendor(row) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column
          label="发布标题"
          min-width="300"
        >
          <template #default="{ row }">
            <span class="release-title">
              {{ row.data?.title || '无标题' }}
            </span>
          </template>
        </el-table-column>

        <el-table-column
          label="事件类型"
          min-width="140"
        >
          <template #default="{ row }">
            <el-tag type="info" effect="plain">
              {{ eventLabel(row.data?.event_type) }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column
          label="发布日期"
          width="145"
        >
          <template #default="{ row }">
            {{ getDate(row) || '未知' }}
          </template>
        </el-table-column>

      </el-table>

    </section>

    <!-- 页脚 -->
    <div class="dashboard-footer">
      APRI INTELLIGENCE PLATFORM
      <span>·</span>
      DATA MONITORING & ANALYTICS
    </div>

  </div>
</template>

<style scoped>
.metrics-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}@media(max-width:1050px){.metrics-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:600px){.metrics-grid{grid-template-columns:1fr}}
</style>
