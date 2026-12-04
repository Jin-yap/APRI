
<script setup>
import {
  ref,
  computed,
  onMounted,
  onBeforeUnmount,
  nextTick,
  watch
} from 'vue'

import * as echarts from 'echarts'
import { useRoute } from 'vue-router'
import { TrophyBase } from '@element-plus/icons-vue'

import {
  getApiErrorMessage,
  getRankings,
  getRecommendations
} from '../api/http'

// ==========================================
// 1. 页面状态
// ==========================================

const route = useRoute()

// 两个独立 Loading 状态
const loading = ref(false)
const recommendationLoading = ref(false)

const error = ref('')
const recommendationError = ref('')

const rankingData = ref(null)
const recommendationData = ref(null)

// 查询条件
const currency = ref('USD')
const region = ref('unspecified')
const maxCost = ref(1)
const useCase = ref('balanced')
const activePricingTab = ref('api')
const subscriptionBudget = ref(100)
const selectedProvider = ref('all') // 保留兼容旧逻辑，当前页面不提供服务商筛选
const cnyUsdRate = ref(null)
const fxDate = ref('')
const fxError = ref('')

// Token 成本计算器
const inputTokens = ref(100000)
const outputTokens = ref(20000)
const cachedTokens = ref(0)

// 价格详情
const selectedPrice = ref(null)
const detailVisible = ref(false)

// ECharts DOM
const priceChartEl = ref(null)
const scatterChartEl = ref(null)

let priceChart = null
let scatterChart = null
let resizeHandler = null

// ==========================================
// 2. 基础选项
// ==========================================

const currencySymbols = {
  USD: '$',
  CNY: '¥'
}

const currencyOptions = [
  { label: '美元 USD', value: 'USD' },
  { label: '人民币 CNY', value: 'CNY' }
]

const regionOptions = [
  { label: '不限定地区', value: 'unspecified' },
  { label: '中国大陆', value: 'CN' },
  { label: '美国', value: 'US' },
  { label: '全球', value: 'global' }
]

const useCaseOptions = [
  { label: '综合均衡', value: 'balanced' },
  { label: '编程开发', value: 'coding' },
  { label: '数学推理', value: 'math_reasoning' },
  { label: '事实问答', value: 'factual_qa' },
  { label: 'Agent 任务', value: 'agent_terminal' }
]

// ==========================================
// 3. Rankings API 数据
// ==========================================

const priceGroups = computed(() =>
  rankingData.value?.costs?.api || []
)

const subscriptionGroups = computed(() =>
  rankingData.value?.costs?.subscriptions || []
)

const referencePrices = computed(() =>
  rankingData.value?.costs?.reference_only || []
)

const excludedPrices = computed(() =>
  rankingData.value?.costs?.excluded || []
)

// 展平 API 价格记录
const allPrices = computed(() => {
  const result = []

  priceGroups.value.forEach(group => {
    ;(group.items || []).forEach(item => {
      result.push({
        ...item,

        group_currency: group.currency,
        group_region: group.region,
        group_market: group.market,
        group_tier: group.tier,
        group_mode: group.mode,
        group_channel: group.channel,
        group_deployment: group.deployment,
        group_service_tier: group.service_tier,
        group_provider: group.provider,
        group_source_id: group.source_id
      })
    })
  })

  return result
})

// 当前币种的报价
const filteredPrices = computed(() => {
  return allPrices.value.filter(item => {
    const sameCurrency = (item.currency || item.group_currency) === currency.value
    const provider = providerFromSource(item.evidence?.source_id || item.group_source_id)
    return sameCurrency
  })
})

const providerOptions = computed(() => [{ label: '全部服务商', value: 'all' }, ...Array.from(new Set(allPrices.value.map(item => providerFromSource(item.evidence?.source_id || item.group_source_id)))).filter(Boolean).map(value => ({ label: value, value }))])

const filteredSubscriptions = computed(() => subscriptions.value.filter(item => {
  const price = Number(item.price)
  const code = item.currency || item.group_currency
  const usd = code === 'CNY' ? (cnyUsdRate.value ? price * cnyUsdRate.value : null) : price
  return usd === null || !Number.isFinite(usd) || usd <= Number(subscriptionBudget.value)
}))

function formatSubscriptionPrice(item) {
  const code = item.currency || item.group_currency || 'USD'
  if (code === 'CNY') {
    if (!cnyUsdRate.value) return `¥${Number(item.price).toFixed(2)}（汇率待获取）`
    return formatMoney(Number(item.price) * cnyUsdRate.value, 'USD')
  }
  return formatMoney(item.price, code)
}

// 标准计费档位
const usdPrices = computed(() => {
  if (!cnyUsdRate.value) return filteredPrices.value.filter(item => (item.currency || item.group_currency) === 'USD')
  return allPrices.value
    .filter(item => ['USD', 'CNY'].includes(item.currency || item.group_currency))
    .map(item => {
      const code = item.currency || item.group_currency
      if (code !== 'CNY') return { ...item, display_currency: 'USD', display_meter: item.meter }
      const meter = item.meter ? Object.fromEntries(Object.entries(item.meter).map(([key, value]) => [key, Number(value) * cnyUsdRate.value])) : null
      return { ...item, display_currency: 'USD', display_meter: meter, converted_from: 'CNY' }
    })
})

const rankedApiPrices = computed(() => [...usdPrices.value].map(item => {
  const rec = recommendedItems.value.find(candidate => candidate.model_id === item.model_id || candidate.price?.provider_model === item.provider_model)
  const cost = calculateCost(item.display_meter || item.meter)
  return { ...item, qualityRank: rec?.rank ?? null, qualityScore: rec?.quality_score ?? null, scenarioCost: cost }
}).sort((a, b) => {
  if (a.qualityScore != null && b.qualityScore != null && Number(a.qualityScore) !== Number(b.qualityScore)) return Number(b.qualityScore) - Number(a.qualityScore)
  if (a.qualityScore != null && b.qualityScore == null) return -1
  if (a.qualityScore == null && b.qualityScore != null) return 1
  return (a.scenarioCost ?? Infinity) - (b.scenarioCost ?? Infinity)
}))

async function loadDailyFx() {
  try {
    const response = await fetch('https://api.frankfurter.app/latest?from=CNY&to=USD', { cache: 'no-store' })
    if (!response.ok) throw new Error(`汇率服务返回 ${response.status}`)
    const data = await response.json()
    const rate = Number(data?.rates?.USD)
    if (!Number.isFinite(rate) || rate <= 0) throw new Error('汇率数据格式无效')
    cnyUsdRate.value = rate
    fxDate.value = data.date || ''
    fxError.value = ''
  } catch (error) {
    fxError.value = '当日人民币汇率暂不可用；人民币报价暂不转换。'
    console.warn('[Pricing] CNY/USD FX unavailable', error)
  }
}

const standardPrices = computed(() => {
  return usdPrices.value.filter(item => {
    const tier = item.tier || item.original_tier || item.group_tier

    return tier === 'standard'
  }).map(item => ({ ...item, meter: item.display_meter || item.meter, currency: 'USD' }))
})

// ==========================================
// 4. Recommendations API 数据
// ==========================================

const recommendedItems = computed(() => {
  const rows = recommendationData.value?.items || []
  return rows
})

const recommendationExcluded = computed(() =>
  recommendationData.value?.excluded || {}
)

const recommendationCount = computed(() =>
  recommendedItems.value.length
)

const missingQuoteCount = computed(() =>
  recommendationExcluded.value.missing_or_ambiguous_quote || 0
)

const overBudgetCount = computed(() =>
  recommendationExcluded.value.over_budget || 0
)

const bestRecommendation = computed(() =>
  [...recommendedItems.value].sort(
    (a, b) => Number(b.score || 0) - Number(a.score || 0)
  )[0] || null
)

// ==========================================
// 5. 订阅套餐
// ==========================================

// 注意：订阅套餐独立于 API 币种筛选。
// 这样 USD 页面也可以展示 CNY 套餐。
const subscriptions = computed(() => {
  const result = []

  subscriptionGroups.value.forEach(group => {
    ;(group.items || []).forEach(item => {
      result.push({
        ...item,

        group_provider: group.provider,
        group_currency: group.currency,
        group_region: group.region,
        group_quota_unit: group.quota_unit,
        group_source_id: group.source_id,
        group_offer: group.offer
      })
    })
  })

  return result
})

// ==========================================
// 6. 格式化工具
// ==========================================

function formatMoney(value, code = currency.value) {
  if (value === null || value === undefined || value === '') {
    return '--'
  }

  const amount = Number(value)

  if (!Number.isFinite(amount)) return '--'

  const prefix = currencySymbols[code] || `${code} `

  return prefix + amount.toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 4
  })
}

function formatRate(value) {
  if (value === null || value === undefined || value === '') {
    return '--'
  }

  const number = Number(value)

  return Number.isFinite(number)
    ? number.toLocaleString('en-US', {
        maximumFractionDigits: 4
      })
    : '--'
}

function formatDate(value) {
  return value || '未提供'
}

function formatTokens(value) {
  return Number(value || 0).toLocaleString('en-US')
}

function formatNumber(value) {
  return Number(value || 0).toLocaleString('zh-CN')
}

function formatScore(value) {
  if (value === null || value === undefined) return '--'

  const number = Number(value)

  return Number.isFinite(number) ? number.toFixed(2) : '--'
}

function providerFromSource(source) {
  const map = {
    openai_pricing: 'OpenAI',
    google_pricing: 'Google',
    anthropic_pricing: 'Anthropic',
    deepseek_pricing: 'DeepSeek',
    deepseek_usd_pricing: 'DeepSeek',
    zhipu_pricing: 'Z.ai',
    kimi_pricing: 'Moonshot AI',
    kimi_k31_pricing: 'Moonshot AI',
    bailian_pricing: 'Alibaba Cloud',
    bailian_plan: 'Alibaba Cloud',
    bailian_coding_plan: 'Alibaba Cloud'
  }

  return map[source] || source || '未知来源'
}

function tierLabel(value) {
  const labels = {
    standard: '标准',
    standard_paid: '标准付费',
    batch: '批量',
    batch_paid: '批量付费',
    fast: '快速',
    ultrafast: '超快速',
    peak: '高峰',
    off_peak: '低峰',
    flex_paid: '弹性付费',
    priority_paid: '优先付费',
    published_api_rate: '公开 API 价格',
    contributor_paid: '贡献者付费'
  }

  return labels[value] || value || '未注明'
}

// ==========================================
// 7. 核心统计
// ==========================================

const apiPriceCount = computed(() =>
  allPrices.value.length
)

const currentCurrencyPriceCount = computed(() =>
  filteredPrices.value.length
)

const subscriptionCount = computed(() =>
  subscriptions.value.length
)

const apiProviderCount = computed(() =>
  new Set(
    filteredPrices.value.map(item =>
      providerFromSource(
        item.evidence?.source_id || item.group_source_id
      )
    )
  ).size
)

const crosscheckCount = computed(() =>
  rankingData.value?.price_crosschecks?.length || 0
)

const crosscheckMatchCount = computed(() =>
  (rankingData.value?.price_crosschecks || [])
    .filter(item =>
      Object.keys(item.differences || {}).length === 0
    ).length
)

const referencePriceCount = computed(() =>
  referencePrices.value.length
)

const excludedPriceCount = computed(() =>
  excludedPrices.value.length
)

// ==========================================
// 8. Token 成本计算器
// ==========================================

function calculateCost(meter) {
  if (!meter) return null

  const inputRate = Number(meter.uncached_input)
  const outputRate = Number(meter.output)

  const cachedRate = Number(meter.cached_input)

  if (
    !Number.isFinite(inputRate) ||
    !Number.isFinite(outputRate)
  ) {
    return null
  }

  const totalInput = Math.max(
    0,
    Number(inputTokens.value) || 0
  )

  const cachedInput = Math.min(
    totalInput,
    Math.max(0, Number(cachedTokens.value) || 0)
  )

  const normalInput = totalInput - cachedInput

  const output = Math.max(
    0,
    Number(outputTokens.value) || 0
  )

  const effectiveCachedRate = Number.isFinite(cachedRate)
    ? cachedRate
    : inputRate

  return (
    normalInput * inputRate +
    cachedInput * effectiveCachedRate +
    output * outputRate
  ) / 1000000
}

const calculatorResults = computed(() => {
  return standardPrices.value
    .map(item => ({
      ...item,
      estimatedCost: calculateCost(item.meter)
    }))
    .filter(item => item.estimatedCost !== null)
    .sort((a, b) => a.estimatedCost - b.estimatedCost)
})

const cheapestModel = computed(() =>
  calculatorResults.value[0] || null
)

const averageCost = computed(() => {
  if (!calculatorResults.value.length) return null

  return calculatorResults.value.reduce(
    (sum, item) => sum + item.estimatedCost,
    0
  ) / calculatorResults.value.length
})

// ==========================================
// 9. 加载 Rankings API
// ==========================================

async function loadRankingData() {
  console.log('[Pricing] Rankings 请求开始')

  const response = await getRankings({
    as_of: '2026-11-26'
  })

  if (response.status !== 200) {
    throw new Error('Rankings API 返回异常')
  }

  rankingData.value = response.data

  console.log('[Pricing] Rankings 请求成功', {
    status: response.status,
    apiPrices: allPrices.value.length,
    subscriptions: subscriptions.value.length
  })

  return response.data
}

// ==========================================
// 10. 加载 Recommendations API
// ==========================================


async function loadRecommendations() {
  if (recommendationLoading.value) {
    console.log('[Pricing] 推荐请求正在执行')
    return
  }

  recommendationLoading.value = true
  recommendationError.value = ''

  console.log('[Pricing] Recommendations 请求开始')

  try {
    const params = {
      as_of: '2026-11-26',
      currency: currency.value,
      region: region.value,
      max_cost: Number(maxCost.value)
    }

    console.log('[Pricing] 推荐查询参数：', params)

    const response = await getRecommendations(params)

    recommendationData.value = response.data

    console.log('[Pricing] 推荐接口返回成功：', {
      status: response.status,
      count: response.data?.items?.length || 0,
      excluded: response.data?.excluded
    })

    await nextTick()
    buildScatterChart()

    return response.data

  } catch (err) {
    console.error('[Pricing] Recommendations 请求失败：', err)

    recommendationError.value =
      err.response?.data?.error ||
      err.message ||
      '模型推荐加载失败'

    throw err

  } finally {
    recommendationLoading.value = false

    console.log(
      '[Pricing] Recommendation Loading 已关闭：',
      recommendationLoading.value
    )
  }
}

// ==========================================
// 11. 加载全部页面数据
// ==========================================

async function loadPricing() {
  if (loading.value) {
    console.log('[Pricing] 页面刷新正在执行，跳过重复请求')
    return
  }

  loading.value = true
  error.value = ''

  console.log('[Pricing] 页面数据加载开始')

  try {
    // 两个请求独立执行，互不阻塞状态管理
    const results = await Promise.allSettled([
      loadRankingData(),
      loadRecommendations()
    ])

    const rankingResult = results[0]
    const recommendationResult = results[1]

    if (rankingResult.status === 'rejected') {
      throw rankingResult.reason
    }

    if (recommendationResult.status === 'rejected') {
      console.warn(
        '[Pricing] 推荐接口失败，但价格数据已经加载成功'
      )
    }

    await nextTick()

    buildCharts()

    console.log('[Pricing] 页面数据加载完成')

  } catch (err) {
    console.error('[Pricing] 页面加载失败：', err)

    error.value = getApiErrorMessage(err, '价格数据加载失败，请检查 Flask 服务。')

  } finally {
    loading.value = false

    console.log(
      '[Pricing] 页面 Loading 已关闭：',
      loading.value
    )
  }
}

// ==========================================
// 12. 重新获取推荐
// ==========================================

async function refreshRecommendations() {
  if (recommendationLoading.value) return

  try {
    await loadRecommendations()

  } catch (err) {
    console.error('[Pricing] 推荐刷新失败：', err)
  }
}

// ==========================================
// 13. 修改币种
// ==========================================

function changeCurrency(value) {
  currency.value = value

  console.log('[Pricing] 币种切换：', value)

  nextTick(() => {
    buildPriceChart()
  })

  refreshRecommendations()
}

// ==========================================
// 14. API 价格柱状图
// ==========================================

function buildPriceChart() {
  if (!priceChartEl.value) return

  if (priceChart) {
    priceChart.dispose()
    priceChart = null
  }

  const items = standardPrices.value
    .filter(item =>
      item.meter &&
      Number.isFinite(Number(item.meter.uncached_input)) &&
      Number.isFinite(Number(item.meter.output))
    )
    .slice(0, 15)

  priceChart = echarts.init(priceChartEl.value, 'dark')

  if (!items.length) {
    priceChart.setOption({
      title: {
        text: '当前币种暂无可比较的标准价格',
        left: 'center',
        top: 'middle',
        textStyle: {
          color: '#8192ab',
          fontSize: 13
        }
      }
    })

    return
  }

  priceChart.setOption({
    backgroundColor: 'transparent',

    tooltip: {
      trigger: 'axis',
      axisPointer: {
        type: 'shadow'
      },
      backgroundColor: '#17253b',
      borderColor: '#34445d',
      textStyle: {
        color: '#ffffff'
      }
    },

    legend: {
      top: 0,
      textStyle: {
        color: '#9eacc1'
      }
    },

    grid: {
      left: 125,
      right: 40,
      top: 45,
      bottom: 25
    },

    xAxis: {
      type: 'value',
      name: `${currency.value} / 1M Tokens`,
      nameTextStyle: {
        color: '#8192ab'
      },
      axisLabel: {
        color: '#8192ab'
      },
      splitLine: {
        lineStyle: {
          color: '#263850'
        }
      }
    },

    yAxis: {
      type: 'category',
      data: items.map(item =>
        item.model_name || item.model_id
      ),
      axisLabel: {
        color: '#b7c7dc',
        fontSize: 10
      },
      axisLine: {
        show: false
      },
      axisTick: {
        show: false
      }
    },

    series: [
      {
        name: '输入价格',
        type: 'bar',
        barWidth: 10,
        data: items.map(item =>
          item.meter.uncached_input
        ),
        itemStyle: {
          color: '#4388ff',
          borderRadius: [0, 4, 4, 0]
        }
      },
      {
        name: '输出价格',
        type: 'bar',
        barWidth: 10,
        data: items.map(item =>
          item.meter.output
        ),
        itemStyle: {
          color: '#20d6c5',
          borderRadius: [0, 4, 4, 0]
        }
      }
    ]
  })
}

// ==========================================
// 15. 性能与成本散点图
// ==========================================


function buildScatterChart() {
  if (!scatterChartEl.value) return

  if (scatterChart) {
    scatterChart.dispose()
    scatterChart = null
  }

  const items = recommendedItems.value.filter(item =>
    Number.isFinite(Number(item.quality_score)) &&
    Number.isFinite(Number(item.price?.amount))
  )

  scatterChart = echarts.init(scatterChartEl.value, 'dark')

  if (!items.length) {
    scatterChart.setOption({
      backgroundColor: 'transparent',
      title: {
        text: '当前条件下暂无可比较的推荐模型',
        left: 'center',
        top: 'middle',
        textStyle: {
          color: '#8192ab',
          fontSize: 13
        }
      }
    })
    return
  }

  const costs = items.map(item =>
    Number(item.price.amount)
  )

  const minCost = Math.min(...costs)
  const maxCost = Math.max(...costs)

  // 根据实际成本动态确定纵轴范围
  const padding = Math.max(
    (maxCost - minCost) * 0.25,
    Math.abs(maxCost) * 0.12,
    0.01
  )

  const yMin = Math.max(0, minCost - padding)
  const yMax = maxCost + padding

  scatterChart.setOption({
    backgroundColor: 'transparent',

    tooltip: {
      trigger: 'item',
      backgroundColor: '#17253b',
      borderColor: '#34445d',
      textStyle: {
        color: '#ffffff'
      },
      formatter: params => {
        const item = params.data.item

        return `
          <strong>${item.model_name}</strong><br/>
          质量得分：${formatScore(item.quality_score)}<br/>
          质量覆盖率：${formatRate(
            Number(item.quality_coverage || 0) * 100
          )}%<br/>
          预估成本：${formatMoney(
            item.price.amount,
            item.price.currency
          )}<br/>
          综合得分：${formatScore(item.score)}
        `
      }
    },

    grid: {
      left: 75,
      right: 45,
      top: 65,
      bottom: 65,
      containLabel: true
    },

    xAxis: {
      type: 'value',
      name: '质量得分',
      min: 0,
      max: 120,
      nameLocation: 'end',
      nameTextStyle: {
        color: '#8192ab',
        padding: [12, 0, 0, 0]
      },
      axisLabel: {
        color: '#8192ab'
      },
      splitLine: {
        lineStyle: {
          color: '#263850'
        }
      }
    },

    yAxis: {
      type: 'value',
      name: `预估成本 (${currency.value})`,
      min: yMin,
      max: yMax,
      nameLocation: 'end',
      nameGap: 18,
      nameTextStyle: {
        color: '#8192ab'
      },
      axisLabel: {
        color: '#8192ab',
        formatter: value => Number(value).toFixed(2)
      },
      splitLine: {
        lineStyle: {
          color: '#263850'
        }
      }
    },

    series: [{
      name: '模型',
      type: 'scatter',

      symbolSize: 18,

      data: items.map((item, index) => ({
        value: [
          Number(item.quality_score),
          Number(item.price.amount)
        ],

        item,

        label: {
            show: true,
            position: index === 0
                ? 'top'
                : index === items.length - 1
                ? 'left'
                : 'top',
            distance: 10,
            color: '#c6d4e8',
            fontSize: 10,
            formatter: params => params.data.item.model_name
            }
      })),

      itemStyle: {
        color: '#4388ff',
        borderColor: '#20d6c5',
        borderWidth: 2
      },

      emphasis: {
        scale: 1.3
      }
    }]
  })
}

// ==========================================
// 16. 更新图表
// ==========================================

function buildCharts() {
  buildPriceChart()
  buildScatterChart()
}

// ==========================================
// 17. 价格详情抽屉
// ==========================================

async function openPriceDetail(item) {
  if (!item) return

  console.log('[Pricing] 点击价格详情：', item)

  selectedPrice.value = item

  await nextTick()

  detailVisible.value = true

  console.log('[Pricing] 详情抽屉状态：', detailVisible.value)
}

function openSource(url) {
  if (!url) return

  window.open(
    url,
    '_blank',
    'noopener,noreferrer'
  )
}

async function focusPriceForRoute(modelId) {
  if (!modelId || !allPrices.value.length) return
  const target = allPrices.value.find(item =>
    item.model_id === modelId ||
    item.provider_model === modelId ||
    item.model_name === modelId
  )
  if (target) await openPriceDetail(target)
}

watch(() => route.query.model, modelId => {
  if (typeof modelId === 'string') focusPriceForRoute(modelId)
})

// ==========================================
// 18. 生命周期
// ==========================================

onMounted(async () => {
  console.log('[Pricing] 页面已挂载')

  await nextTick()

  await Promise.allSettled([loadDailyFx(), loadPricing()])

  await focusPriceForRoute(typeof route.query.model === 'string' ? route.query.model : '')

  resizeHandler = () => {
    priceChart?.resize()
    scatterChart?.resize()
  }

  window.addEventListener('resize', resizeHandler)
})

onBeforeUnmount(() => {
  console.log('[Pricing] 页面卸载')

  if (resizeHandler) {
    window.removeEventListener('resize', resizeHandler)
  }

  priceChart?.dispose()
  scatterChart?.dispose()

  priceChart = null
  scatterChart = null
})
</script>

<template>
  <div class="pricing-page">

    <!-- ================================= -->
    <!-- 页面标题 -->
    <!-- ================================= -->

    <div class="pricing-header">

      <div>
        <div class="eyebrow">AI PRICING INTELLIGENCE</div>

        <h1>价格与竞争分析</h1>

        <p>
          分析模型 API 定价、调用成本、性能表现与订阅套餐。
        </p>
      </div>

      <el-button
        type="primary"
        :loading="loading"
        :disabled="loading"
        @click="loadPricing"
      >
        刷新
      </el-button>

    </div>

    <!-- 页面错误 -->

    <el-alert
      v-if="error"
      :title="error"
      type="error"
      show-icon
      :closable="true"
      class="pricing-error"
    />

    <!-- 推荐错误 -->

    <el-alert
      v-if="recommendationError"
      :title="recommendationError"
      type="warning"
      show-icon
      :closable="true"
      class="pricing-error"
    />

    <section class="panel pricing-control">

      <div class="panel-heading">
        <div>
          <h3>预算内模型推荐</h3>
          <p>Pricing analysis configuration</p>
        </div>

        <span class="panel-index">01</span>
      </div>

      <div class="pricing-controls">

        <div class="pricing-currency-note">
          <label>统一展示币种</label>
          <strong>USD · 美元</strong>
          <small>人民币报价按最新可用汇率折算</small>
        </div>

        <div>
          <label>套餐价格上限（USD）</label>
          <el-input-number v-model="subscriptionBudget" :min="0" :max="100000" :step="5" :precision="2" style="width:100%" />
        </div>

        <div>
          <label>使用场景</label>

          <el-select v-model="useCase">
            <el-option
              v-for="item in useCaseOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </div>

        <div>
          <label>API 预算上限（USD / 月）</label>

          <el-input-number
            v-model="maxCost"
            :min="0.01"
            :max="100000"
            :step="0.5"
            :precision="2"
            style="width: 100%"
          />
        </div>

        <div class="pricing-control-action">
          <el-button
            type="primary"
            :loading="recommendationLoading"
            :disabled="recommendationLoading"
            @click="refreshRecommendations"
          >
            获取推荐
          </el-button>
        </div>

      </div>

    </section>


    <nav class="pricing-mode-tabs" aria-label="价格分析内容">
      <button type="button" class="pricing-mode-button" :class="{active:activePricingTab==='api'}" @click="activePricingTab='api'">API 成本</button>
      <button type="button" class="pricing-mode-button" :class="{active:activePricingTab==='subscription'}" @click="activePricingTab='subscription'">订阅套餐比较</button>
    </nav>

    <div v-if="activePricingTab === 'api'" class="pricing-tab-content">
    <!-- 数据口径说明 -->

    <el-alert
      :title="`价格以官方报价快照为准。人民币报价按${fxDate || '当日'} CNY/USD 汇率转换为美元；${fxError || '不同计费档位分别展示。'}`"
      type="info"
      show-icon
      :closable="false"
      class="pricing-notice"
    />

    <!-- ================================= -->
    <!-- 价格分析条件 -->
    <!-- ================================= -->

    <!-- Token 使用量设置：与 API 价格明细合并计算 -->
    <section class="panel token-calculator token-usage-controls">
      <div class="panel-heading"><div><h3>API 调用成本计算条件</h3><p>Token usage scenario for per-model cost comparison</p></div><span class="panel-index">04</span></div>
      <div class="token-input-grid">
        <div><label>输入 Token</label><el-input-number v-model="inputTokens" :min="0" :max="1000000000" :step="10000" style="width:100%" /></div>
        <div><label>输出 Token</label><el-input-number v-model="outputTokens" :min="0" :max="1000000000" :step="10000" style="width:100%" /></div>
        <div><label>缓存输入 Token</label><el-input-number v-model="cachedTokens" :min="0" :max="inputTokens" :step="10000" style="width:100%" /></div>
      </div>
      <div class="table-footnote">下方每个模型的场景调用成本会根据以上 Token 用量及其官方输入、输出和缓存单价实时计算。</div>
    </section>

    <!-- ================================= -->
    <!-- API 价格明细 -->
    <!-- ================================= -->

    <section class="panel api-pricing-panel">

      <div class="panel-heading">
        <div>
          <h3>API 价格明细</h3>
          <p>Official API pricing records</p>
        </div>

        <el-tag type="success">
          {{ rankedApiPrices.length }} 条
        </el-tag>
      </div>

      <el-table
        :data="rankedApiPrices"
        v-loading="loading"
        class="dark-table"
        empty-text="当前币种暂无价格数据"
        stripe
      >

        <el-table-column label="模型名称" min-width="180">
          <template #default="{ row }">
            <div class="pricing-model-name">
              <strong>
                {{ row.model_name || row.model_id }}
              </strong>

              <small>{{ row.model_id }}</small>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="输入价格" width="120">
          <template #default="{ row }">
            {{ formatRate(row.display_meter?.uncached_input ?? row.meter?.uncached_input) }}
          </template>
        </el-table-column>

        <el-table-column label="输出价格" width="120">
          <template #default="{ row }">
            {{ formatRate(row.display_meter?.output ?? row.meter?.output) }}
          </template>
        </el-table-column>

        <el-table-column label="缓存输入" width="120">
          <template #default="{ row }">
            {{ formatRate(row.display_meter?.cached_input ?? row.meter?.cached_input) }}
          </template>
        </el-table-column>

        <el-table-column label="计费档位" width="125">
          <template #default="{ row }">
            {{ tierLabel(row.tier || row.group_tier) }}
          </template>
        </el-table-column>

        <el-table-column label="API 调用成本（USD）" min-width="165">
          <template #default="{ row }">
            <strong class="scenario-cost-value">{{ formatMoney(row.scenarioCost, 'USD') }}</strong>
          </template>
        </el-table-column>
        <el-table-column label="质量 / 排名" min-width="135">
          <template #default="{ row }">
            <span>{{ row.qualityRank ? `Rank #${row.qualityRank}` : (row.qualityScore != null ? formatScore(row.qualityScore) : '--') }}</span>
          </template>
        </el-table-column>

        <el-table-column label="详情" width="95" fixed="right">
          <template #default="{ row }">

            <el-button
              link
              type="primary"
              @click.stop="openPriceDetail(row)"
            >
              查看详情
            </el-button>

          </template>
        </el-table-column>

      </el-table>

      <div class="table-footnote">
        输入、输出及缓存单价统一按 USD / 1M Tokens 展示；API 调用成本按上方实际 Token 用量逐模型计算，并非固定的 1 美元。人民币报价按 {{ fxDate || '最新可用' }} 汇率换算。排序优先参考质量得分，其次参考场景成本。<span v-if="fxError">{{ fxError }}</span>
      </div>

    </section>

    <!-- ================================= -->
    <!-- 订阅套餐比较 -->
    <!-- ================================= -->

    </div>

    <section v-if="activePricingTab === 'subscription'" id="subscription-section" class="panel subscription-panel">

      <div class="panel-heading">
        <div>
          <h3>订阅套餐比较</h3>
          <p>Subscription plans comparison</p>
        </div>


      </div>

      <el-table
        :data="filteredSubscriptions"
        class="dark-table"
        empty-text="暂无订阅套餐"
      >

        <el-table-column label="服务商" min-width="135">
          <template #default="{ row }">
            {{ row.provider || row.group_provider }}
          </template>
        </el-table-column>

        <el-table-column label="套餐名称" min-width="185">
          <template #default="{ row }">
            <strong>
              {{ row.plan || row.offer || '未命名套餐' }}
            </strong>
          </template>
        </el-table-column>

        <el-table-column label="套餐价格" width="135">
          <template #default="{ row }">
            {{ formatSubscriptionPrice(row) }}
          </template>
        </el-table-column>

        <el-table-column label="关联模型排名" min-width="130">
          <template #default="{ row }">
            {{ recommendationData?.items?.find(item => item.model_id === (row.model_id || row.provider_model))?.rank ? `Rank #${recommendationData.items.find(item => item.model_id === (row.model_id || row.provider_model)).rank}` : '暂无关联评测' }}
          </template>
        </el-table-column>
        <el-table-column label="API 场景成本" min-width="130">
          <template #default="{ row }">
            {{ row.model_id && allPrices.find(price => price.model_id === row.model_id) ? formatMoney(calculateCost(allPrices.find(price => price.model_id === row.model_id).meter), allPrices.find(price => price.model_id === row.model_id).currency) : '暂无对应 API 报价' }}
          </template>
        </el-table-column>

        <el-table-column label="计费周期" width="115">
          <template #default="{ row }">
            {{ row.billing_period || '未注明' }}
          </template>
        </el-table-column>

        <el-table-column label="额度" min-width="180">
          <template #default="{ row }">

            <span v-if="row.quota">

              {{
                Object.entries(row.quota)
                  .filter(([key]) => key !== 'unit')
                  .map(([key, value]) => `${key}: ${formatNumber(value)}`)
                  .join(' · ')
              }}

              {{ row.quota.unit || row.quota_unit || '' }}

            </span>

            <span v-else>未提供</span>

          </template>
        </el-table-column>


        <el-table-column label="价格来源" width="100">
          <template #default="{ row }">

            <el-button
              v-if="row.evidence?.source_url"
              link
              type="primary"
              @click.stop="openSource(row.evidence.source_url)"
            >
              查看来源
            </el-button>

            <span v-else>--</span>

          </template>
        </el-table-column>

      </el-table>

      <div class="table-footnote">
        订阅费用与 API 按 Token 计费属于不同体系。只有套餐记录能明确关联到具体模型时，才展示对应评测排名及 API 场景成本；未建立关联的记录显示“暂无关联评测”，不推测模型对应关系。
      </div>

    </section>

    <!-- ================================= -->
    <!-- API 价格详情抽屉 -->
    <!-- ================================= -->

    <el-drawer
      v-model="detailVisible"
      title="API 报价详情"
      size="520px"
      class="price-detail-drawer"
      :append-to-body="true"
      :z-index="3000"
      destroy-on-close
    >

      <template v-if="selectedPrice">

        <div class="price-detail-content">

          <div class="detail-eyebrow">
            OFFICIAL PRICING RECORD
          </div>

          <h2>
            {{ selectedPrice.model_name || selectedPrice.model_id }}
          </h2>

          <div class="price-detail-tags">

            <el-tag type="success">
              {{ selectedPrice.currency || selectedPrice.group_currency }}
            </el-tag>

            <el-tag type="info">
              {{ tierLabel(selectedPrice.tier || selectedPrice.group_tier) }}
            </el-tag>

          </div>

          <div class="price-detail-section">

            <h3>计费价格</h3>

            <div class="price-detail-grid">

              <div>
                <span>输入价格</span>
                <strong>
                  {{ formatRate(selectedPrice.meter?.uncached_input) }}
                </strong>
              </div>

              <div>
                <span>输出价格</span>
                <strong>
                  {{ formatRate(selectedPrice.meter?.output) }}
                </strong>
              </div>

              <div>
                <span>缓存输入价格</span>
                <strong>
                  {{ formatRate(selectedPrice.meter?.cached_input) }}
                </strong>
              </div>

              <div>
                <span>价格单位</span>
                <strong>每百万 Token</strong>
              </div>

              <div>
                <span>30 分钟缓存写入</span>
                <strong>
                  {{ formatRate(selectedPrice.meter?.cache_write_30m) }}
                </strong>
              </div>

              <div>
                <span>12 小时缓存写入</span>
                <strong>
                  {{ formatRate(selectedPrice.meter?.cache_write_12h) }}
                </strong>
              </div>

            </div>

          </div>

          <div class="price-detail-section">

            <h3>报价基础信息</h3>

            <div class="price-info-row">
              <span>模型 ID</span>
              <strong>{{ selectedPrice.model_id }}</strong>
            </div>

            <div class="price-info-row">
              <span>服务地区</span>
              <strong>
                {{ selectedPrice.region || selectedPrice.group_region || '未限定' }}
              </strong>
            </div>

            <div class="price-info-row">
              <span>报价渠道</span>
              <strong>
                {{ selectedPrice.channel || selectedPrice.group_channel || '--' }}
              </strong>
            </div>

            <div class="price-info-row">
              <span>首次观察日期</span>
              <strong>
                {{ formatDate(selectedPrice.effective_range?.observed_on) }}
              </strong>
            </div>

            <div class="price-info-row">
              <span>生效日期</span>
              <strong>
                {{ formatDate(selectedPrice.effective_range?.active_from) }}
              </strong>
            </div>

            <div class="price-info-row">
              <span>结束日期</span>
              <strong>
                {{
                  formatDate(
                    selectedPrice.conditions?.effective_through ||
                    selectedPrice.effective_range?.effective_through
                  )
                }}
              </strong>
            </div>

            <div class="price-info-row">
              <span>上下文窗口</span>
              <strong>
                {{
                  formatTokens(
                    selectedPrice.conditions?.context_window_tokens ||
                    selectedPrice.conditions?.context_max_tokens
                  ) || '未提供'
                }}
              </strong>
            </div>

          </div>

          <div class="price-detail-section">

            <h3>价格来源证据</h3>

            <div class="price-info-row">
              <span>来源机构</span>
              <strong>
                {{
                  providerFromSource(
                    selectedPrice.evidence?.source_id ||
                    selectedPrice.group_source_id
                  )
                }}
              </strong>
            </div>

            <div class="price-info-row">
              <span>记录 ID</span>
              <strong class="record-id">
                {{ selectedPrice.evidence?.record_id || '--' }}
              </strong>
            </div>

            <div class="price-info-row">
              <span>观察时间</span>
              <strong>
                {{ selectedPrice.evidence?.observed_at || '--' }}
              </strong>
            </div>

            <el-button
              v-if="selectedPrice.evidence?.source_url"
              type="primary"
              plain
              @click="openSource(selectedPrice.evidence.source_url)"
            >
              打开官方报价来源
            </el-button>

            <el-button
              v-if="selectedPrice.conditions?.pricing_conditions_url"
              link
              type="primary"
              @click="openSource(
                selectedPrice.conditions.pricing_conditions_url
              )"
            >
              查看计费条件
            </el-button>

          </div>

        </div>

      </template>

    </el-drawer>

    <!-- ================================= -->
    <!-- 页脚 -->
    <!-- ================================= -->

    <div class="dashboard-footer">
      APRI PRICING INTELLIGENCE
      <span>·</span>
      COST & COMPETITIVE ANALYTICS
    </div>

  </div>
</template>

<style scoped>
.pricing-mode-tabs{display:flex;gap:10px;margin:18px 0;border-bottom:1px solid #29405c}.pricing-mode-tabs button{background:#17283e;border:1px solid #304a69;color:#a9c0dc;border-radius:8px;padding:10px 18px;cursor:pointer}.pricing-mode-tabs button.active{background:#214c7e;border-color:#4388ff;color:#fff}.pricing-page .pricing-stats{display:none!important}
</style>

<style scoped>
.pricing-mode-tabs{display:flex;gap:10px;margin:18px 0;border-bottom:1px solid #29405c}.pricing-mode-tabs .pricing-mode-button{background:#17283e;border:1px solid #304a69;color:#a9c0dc;border-radius:7px;padding:9px 16px;font-size:14px;line-height:1.4;cursor:pointer}.pricing-mode-tabs .pricing-mode-button.active{background:#214c7e;border-color:#4388ff;color:#fff}.pricing-tab-content{min-width:0}
</style>

<style>
.pricing-currency-note{display:flex;flex-direction:column;justify-content:center;gap:6px;min-height:68px}.pricing-currency-note strong{font-size:16px;color:#e7f0ff}.pricing-currency-note small{font-size:11px;color:#8fa8c7}.scenario-cost-value{color:#20d6c5;font-weight:700}
</style>
