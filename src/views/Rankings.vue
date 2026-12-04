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
import { useRoute, useRouter } from 'vue-router'
import { getApiErrorMessage, getRankings } from '../api/http'

// ==========================================
// 1. 页面状态
// ==========================================

const route = useRoute()
const router = useRouter()

const loading = ref(false)
const error = ref('')

const rankingData = ref(null)
const activeBoard = ref('overall')

const selectedModel = ref(null)
const selectedCohortId = ref('')

// Benchmark 测试组检索条件
const benchmarkKeyword = ref('')
const benchmarkPublisher = ref('')
const benchmarkAxis = ref('')
const appliedBenchmarkFilters = ref({ keyword: '', publisher: '', axis: '' })

const radarEl = ref(null)
let radarChart = null

const boardOptions = [
  { label: '综合排行榜', value: 'overall' },
  { label: '开源权重', value: 'open_weights' },
  { label: '闭源权重', value: 'closed_weights' },
  { label: '覆盖不足模型', value: 'insufficient_coverage' },
  { label: 'Benchmark 单项榜', value: 'benchmark' }
]

// ==========================================
// 2. 数据字段映射
// ==========================================

const axisLabels = {
  preference: '对话偏好',
  agent_terminal: 'Agent 终端任务',
  math_reasoning: '数学推理',
  factual_qa: '事实问答'
}

const axisColors = {
  preference: '#4388ff',
  agent_terminal: '#20d6c5',
  math_reasoning: '#a78bfa',
  factual_qa: '#f0b45a'
}

function axisLabel(axis) {
  return axisLabels[axis] || axis || '未知维度'
}

function formatScore(value) {
  if (value === null || value === undefined || value === '') {
    return '--'
  }

  const number = Number(value)

  return Number.isFinite(number)
    ? number.toFixed(2)
    : '--'
}

function formatRawScore(value) {
  if (value === null || value === undefined) {
    return '--'
  }

  return Number(value).toLocaleString('en-US', {
    maximumFractionDigits: 3
  })
}

function formatNumber(value) {
  if (value === null || value === undefined || value === '') return '--'
  const number = Number(value)
  return Number.isFinite(number) ? number.toLocaleString('en-US') : '--'
}

function formatCoverage(value) {
  if (value === null || value === undefined) {
    return '--'
  }

  return `${(Number(value) * 100).toFixed(0)}%`
}

function formatDate(value) {
  return value || '未提供'
}

function weightLabel(status) {
  const labels = {
    open_weights: '开放权重',
    closed_weights: '闭源权重',
    unknown: '状态未核实'
  }

  return labels[status] || '未知'
}

function weightColor(status) {
  if (status === 'open_weights') return 'success'
  if (status === 'closed_weights') return 'info'
  return 'warning'
}

function scoreColor(score) {
  if (score >= 80) return '#20d6c5'
  if (score >= 50) return '#4388ff'
  return '#f0b45a'
}

function effortLabel(value) {
  const labels = {
    high: 'High',
    max: 'Max',
    medium: 'Medium',
    low: 'Low'
  }

  return labels[value] || value || '未注明'
}

// ==========================================
// 3. 排行榜数据计算
// ==========================================

const boards = computed(() =>
  rankingData.value?.boards || {}
)

const currentBoard = computed(() =>
  boards.value[activeBoard.value] || []
)

const sortedModels = computed(() =>
  [...currentBoard.value].sort(
    (a, b) => Number(a.rank || 999) - Number(b.rank || 999)
  )
)

const overallCount = computed(() =>
  boards.value.overall?.length || 0
)

const openCount = computed(() =>
  boards.value.open_weights?.length || 0
)

const closedCount = computed(() =>
  boards.value.closed_weights?.length || 0
)

const insufficientModels = computed(() =>
  boards.value.insufficient_coverage || []
)

const insufficientCount = computed(() =>
  insufficientModels.value.length
)

const benchmarkCohorts = computed(() =>
  rankingData.value?.benchmark_cohorts || []
)

const coverage = computed(() =>
  rankingData.value?.coverage || {}
)

const policy = computed(() =>
  rankingData.value?.policy || {}
)

const matchedModelCount = computed(() =>
  coverage.value.matched_model_count ?? 0
)

const unmatchedModelCount = computed(() =>
  coverage.value.unmatched_model_count ?? 0
)

const matchedBenchmarkCount = computed(() =>
  coverage.value.matched_benchmarks ?? 0
)

const evaluatedWithoutPrices = computed(() =>
  coverage.value.evaluated_without_prices || []
)

const modelsWithoutBenchmarks = computed(() =>
  coverage.value.models_without_benchmarks || []
)

const unverifiedWeights = computed(() =>
  coverage.value.unverified_weights || []
)

const excludedCount = computed(() =>
  rankingData.value?.excluded_benchmarks?.length || 0
)

// ==========================================
// 4. Benchmark 测试组
// ==========================================

const selectedCohort = computed(() =>
  benchmarkCohorts.value.find(
    item => item.id === selectedCohortId.value
  ) || null
)

const benchmarkRows = computed(() => {
  if (!selectedCohort.value) return []

  return [...(selectedCohort.value.items || [])]
    .sort((a, b) =>
      Number(a.rank || 999) - Number(b.rank || 999)
    )
})

const benchmarkPublishers = computed(() =>
  [...new Set(benchmarkCohorts.value.map(item => item.publisher || item.config?.source_id).filter(Boolean))]
    .sort((a, b) => String(a).localeCompare(String(b)))
)

const benchmarkAxes = computed(() =>
  [...new Set(benchmarkCohorts.value.map(item => item.config?.axis).filter(Boolean))]
    .sort((a, b) => String(a).localeCompare(String(b)))
)

const filteredCohorts = computed(() => {
  const filters = appliedBenchmarkFilters.value
  const keyword = filters.keyword.trim().toLowerCase()
  return benchmarkCohorts.value.filter(item => {
    const config = item.config || {}
    const haystack = [item.id, config.benchmark, config.benchmark_version, config.effort, config.leaderboard_date, item.publisher, config.source_id]
      .filter(Boolean).join(' ').toLowerCase()
    const publisher = item.publisher || config.source_id || ''
    return (!keyword || haystack.includes(keyword)) &&
      (!filters.publisher || publisher === filters.publisher) &&
      (!filters.axis || config.axis === filters.axis)
  })
})

function searchBenchmarkCohorts() {
  appliedBenchmarkFilters.value = {
    keyword: benchmarkKeyword.value,
    publisher: benchmarkPublisher.value,
    axis: benchmarkAxis.value
  }
  if (!filteredCohorts.value.some(item => item.id === selectedCohortId.value)) {
    selectedCohortId.value = filteredCohorts.value[0]?.id || ''
  }
}

function resetBenchmarkCohorts() {
  benchmarkKeyword.value = ''
  benchmarkPublisher.value = ''
  benchmarkAxis.value = ''
  appliedBenchmarkFilters.value = { keyword: '', publisher: '', axis: '' }
  selectedCohortId.value = benchmarkCohorts.value[0]?.id || ''
}

function selectCohort(row) {
  selectedCohortId.value = row.id
}

// ==========================================
// 5. 未进入综合榜的原因
// ==========================================

function getInsufficientReasons(model) {
  const reasons = []

  const minAxes = Number(policy.value.min_axes ?? 2)
  const minCoverage = Number(
    policy.value.min_weight_coverage ?? 0.4
  )
  const minPublishers = Number(
    policy.value.min_independent_publishers ?? 2
  )

  const axisCount = Number(model.axis_count || 0)
  const weightCoverage = Number(model.weight_coverage || 0)
  const publisherCount = Number(model.publisher_count || 0)

  if (axisCount < minAxes) {
    reasons.push(
      `评测维度不足：${axisCount}/${minAxes}`
    )
  }

  if (weightCoverage < minCoverage) {
    reasons.push(
      `权重覆盖率不足：${formatCoverage(weightCoverage)}`
    )
  }

  if (publisherCount < minPublishers) {
    reasons.push(
      `独立发布方不足：${publisherCount}/${minPublishers}`
    )
  }

  if (model.weights?.status === 'unknown') {
    reasons.push('权重开放状态未核实')
  }

  if (!reasons.length) {
    reasons.push('未满足其他综合排名条件')
  }

  return reasons
}

// ==========================================
// 6. Benchmark 单项榜统计
// ==========================================

const benchmarkSummary = computed(() => {
  const cohort = selectedCohort.value

  if (!cohort) {
    return {
      population: 0,
      comparable: false,
      publisher: '--'
    }
  }

  return {
    population: cohort.population || 0,
    comparable: Boolean(cohort.used_for_aggregation),
    publisher: cohort.publisher || cohort.config?.source_id || '--'
  }
})

// ==========================================
// 7. 加载排行榜数据
// ==========================================

async function loadRankings() {
  if (loading.value) return

  loading.value = true
  error.value = ''

  try {
    const response = await getRankings({
      as_of: '2026-11-26'
    })

    rankingData.value = response.data

    const first = response.data.boards?.overall?.[0]
    const requestedModelId = typeof route.query.model === 'string'
      ? route.query.model
      : ''

    const requestedModel = requestedModelId
      ? Object.values(response.data.boards || {})
          .flatMap(rows => Array.isArray(rows) ? rows : [])
          .find(model => model.model_id === requestedModelId || model.id === requestedModelId)
      : null

    if (requestedModel) {
      const matchingBoard = Object.entries(response.data.boards || {})
        .find(([, rows]) => Array.isArray(rows) && rows.some(model =>
          model.model_id === requestedModelId || model.id === requestedModelId
        ))
      activeBoard.value = matchingBoard?.[0] || 'overall'
    } else {
      activeBoard.value = 'overall'
    }

    selectedModel.value = requestedModel || first || null

    selectedCohortId.value =
      response.data.benchmark_cohorts?.[0]?.id || ''

    await nextTick()

    buildRadar()

  } catch (err) {
    console.error('排行榜加载失败：', err)

    error.value = getApiErrorMessage(err, '排行榜数据加载失败，请检查 Flask 服务。')

  } finally {
    loading.value = false
  }
}

// ==========================================
// 8. 切换排行榜
// ==========================================

function switchBoard(value) {
  activeBoard.value = value

  if (value === 'benchmark') {
    if (!selectedCohortId.value) {
      selectedCohortId.value =
        benchmarkCohorts.value[0]?.id || ''
    }

    return
  }

  const rows = boards.value[value] || []

  selectedModel.value = rows[0] || null

  nextTick(buildRadar)
}

// ==========================================
// 9. 选择模型
// ==========================================

function selectModel(model) {
  selectedModel.value = model

  nextTick(buildRadar)
}

// ==========================================
// 10. 模型能力雷达图
// ==========================================

function buildRadar() {
  if (!radarEl.value) return

  if (radarChart) {
    radarChart.dispose()
    radarChart = null
  }

  const axes = selectedModel.value?.axes || []

  if (!axes.length) return

  radarChart = echarts.init(radarEl.value, 'dark')

  radarChart.setOption({
    backgroundColor: 'transparent',

    tooltip: {
      trigger: 'item',
      backgroundColor: '#17253b',
      borderColor: '#34445d',
      textStyle: {
        color: '#ffffff'
      },
      formatter: params => {
        return axes.map((axis, index) =>
          `${axisLabel(axis.axis)}：${formatScore(params.value[index])}`
        ).join('<br/>')
      }
    },

    radar: {
      center: ['50%', '53%'],
      radius: '66%',

      indicator: axes.map(axis => ({
        name: axisLabel(axis.axis),
        max: 100
      })),

      axisName: {
        color: '#b6c5d9',
        fontSize: 11
      },

      splitArea: {
        areaStyle: {
          color: [
            '#17283e',
            '#15243a',
            '#182b43',
            '#17283e'
          ]
        }
      },

      splitLine: {
        lineStyle: {
          color: '#34445d'
        }
      },

      axisLine: {
        lineStyle: {
          color: '#34445d'
        }
      }
    },

    series: [{
      name: selectedModel.value.model_name,
      type: 'radar',

      data: [{
        value: axes.map(axis =>
          Math.max(0, Math.min(100, Number(axis.score) || 0))
        ),

        name: selectedModel.value.model_name,

        areaStyle: {
          color: 'rgba(67,136,255,0.24)'
        },

        lineStyle: {
          color: '#4388ff',
          width: 2
        },

        itemStyle: {
          color: '#20d6c5'
        }
      }]
    }]
  })
}

// ==========================================
// 11. 评测维度信息
// ==========================================

const selectedAxes = computed(() =>
  selectedModel.value?.axes || []
)

function getBenchmarkCount(model) {
  return (model.axes || []).reduce(
    (total, axis) =>
      total + (axis.benchmarks?.length || 0),
    0
  )
}

// ==========================================
// 12. 官方来源
// ==========================================

function openEvidence(url) {
  if (!url) return

  window.open(
    url,
    '_blank',
    'noopener,noreferrer'
  )
}

function openWeightSource(model) {
  openEvidence(model.weights?.source_url)
}

// ==========================================
// 13. 窗口尺寸变化
// ==========================================

let resizeHandler = null

function goToPricing(model = selectedModel.value) {
  if (!model) return
  router.push({
    path: '/pricing',
    query: { model: model.model_id || model.id }
  })
}

watch(() => route.query.model, async modelId => {
  if (!modelId || !rankingData.value) return
  const targetId = String(modelId)
  const match = Object.entries(boards.value).find(([, rows]) =>
    Array.isArray(rows) && rows.some(model =>
      model.model_id === targetId || model.id === targetId
    )
  )
  if (!match) return
  activeBoard.value = match[0]
  selectedModel.value = match[1].find(model =>
    model.model_id === targetId || model.id === targetId
  ) || null
  await nextTick()
  buildRadar()
  document.querySelector('.ranking-detail-grid')?.scrollIntoView({
    behavior: 'smooth',
    block: 'start'
  })
})

onMounted(async () => {
  await loadRankings()

  resizeHandler = () => {
    radarChart?.resize()
  }

  window.addEventListener('resize', resizeHandler)
})

onBeforeUnmount(() => {
  if (resizeHandler) {
    window.removeEventListener('resize', resizeHandler)
  }

  radarChart?.dispose()
  radarChart = null
})
</script>

<template>
  <div class="rankings-page">

    <!-- ============================= -->
    <!-- 页面标题 -->
    <!-- ============================= -->

    <div class="ranking-header">
      <div>
        <div class="eyebrow">AI MODEL INTELLIGENCE</div>

        <h1>模型排行榜</h1>

        <p>
          基于多来源 Benchmark 评测，分析不同大模型的综合竞争力。
        </p>
      </div>

      <el-button
        type="primary"
        :loading="loading"
        @click="loadRankings"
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
      class="ranking-error"
    />

    <!-- 数据口径说明 -->

    <el-alert
      v-if="rankingData"
      title="本榜单采用样本相对比较方法。仅在相同测试配置内归一化，综合榜按照评测维度权重计算。"
      type="info"
      show-icon
      :closable="false"
      class="ranking-notice"
    />

    <!-- ============================= -->
    <!-- 统计卡片 -->
    <!-- ============================= -->

    <div class="ranking-stats">
      <div class="ranking-stat"><span>标准模型目录</span><strong>{{ coverage.models ?? '--' }}</strong><small>Standard model catalog</small></div>
      <div class="ranking-stat"><span>已匹配 Benchmark</span><strong class="cyan-text">{{ matchedBenchmarkCount }}</strong><small>Matched evaluation records</small></div>
      <div class="ranking-stat"><span>Benchmark 测试组</span><strong class="purple-text">{{ benchmarkCohorts.length }}</strong><small>Available test cohorts</small></div>
      <div class="ranking-stat"><span>缺少评测数据</span><strong class="orange-text">{{ modelsWithoutBenchmarks.length }}</strong><small>Models without benchmarks</small></div>
    </div>

    <!-- ============================= -->
    <!-- 排行榜主体 -->
    <!-- ============================= -->

    <section class="panel ranking-board">

      <div class="panel-heading ranking-board-heading">

        <div>
          <h3>模型竞争力排行榜</h3>
          <p>Model performance and benchmark comparison</p>
        </div>

        <el-tag type="info" effect="dark">
          数据日期：{{ rankingData?.as_of || '--' }}
        </el-tag>

      </div>

      <!-- 五个标签 -->

      <div class="board-tabs">

        <button
          v-for="item in boardOptions"
          :key="item.value"
          :class="{ active: activeBoard === item.value }"
          @click="switchBoard(item.value)"
        >
          {{ item.label }}

          <span v-if="item.value === 'overall'">
            {{ overallCount }}
          </span>

          <span v-if="item.value === 'open_weights'">
            {{ openCount }}
          </span>

          <span v-if="item.value === 'closed_weights'">
            {{ closedCount }}
          </span>

          <span v-if="item.value === 'insufficient_coverage'">
            {{ insufficientCount }}
          </span>

          <span v-if="item.value === 'benchmark'">
            {{ benchmarkCohorts.length }}
          </span>

        </button>

      </div>

      <!-- ============================= -->
      <!-- A. 综合榜及覆盖不足榜 -->
      <!-- ============================= -->

      <template v-if="activeBoard !== 'benchmark'">

        <div class="ranking-table-wrap">

          <el-table
            :data="sortedModels"
            v-loading="loading"
            class="dark-table ranking-centered-table"
            highlight-current-row
            @row-click="selectModel"
            empty-text="当前榜单没有模型记录"
          >

            <el-table-column label="排名" width="85">
              <template #default="{ row }">
                <span
                  class="rank-number"
                  :class="{
                    'top-rank': row.rank && row.rank <= 3
                  }"
                >
                  {{
                    row.rank
                      ? String(row.rank).padStart(2, '0')
                      : '--'
                  }}
                </span>
              </template>
            </el-table-column>

            <el-table-column label="模型名称" min-width="205">
              <template #default="{ row }">

                <div class="ranking-model">
                  <strong>{{ row.model_name }}</strong>
                  <small>{{ row.model_id }}</small>
                </div>

              </template>
            </el-table-column>

            <el-table-column
              v-if="activeBoard === 'insufficient_coverage'"
              label="未入榜原因"
              min-width="230"
              align="center"
            >
              <template #default="{ row }">
                <div class="reason-tags">
                  <el-tag
                    v-for="reason in getInsufficientReasons(row)"
                    :key="reason"
                    type="warning"
                    effect="dark"
                  >{{ reason }}</el-tag>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="权重覆盖率" width="120">
              <template #default="{ row }">
                {{ formatCoverage(row.weight_coverage) }}
              </template>
            </el-table-column>

            <el-table-column label="评测维度" width="95">
              <template #default="{ row }">
                {{ row.axis_count }}
              </template>
            </el-table-column>

            <el-table-column label="独立发布方" width="110">
              <template #default="{ row }">
                {{ row.publisher_count }}
              </template>
            </el-table-column>

            <el-table-column label="推理档位" width="100">
              <template #default="{ row }">
                {{ effortLabel(row.tested_effort) }}
              </template>
            </el-table-column>

            <el-table-column label="权重类型" width="115">
              <template #default="{ row }">

                <el-tag :type="weightColor(row.weights?.status)">
                  {{ weightLabel(row.weights?.status) }}
                </el-tag>

              </template>
            </el-table-column>

            <el-table-column label="模型来源" width="90">
              <template #default="{ row }">

                <el-button
                  v-if="row.weights?.source_url"
                  link
                  type="primary"
                  @click.stop="openWeightSource(row)"
                >
                  查看
                </el-button>

                <span v-else>--</span>

              </template>
            </el-table-column>

          </el-table>

        </div>

        <div class="ranking-footnote">
          当前展示 {{ sortedModels.length }} 条模型配置记录。
          同一模型在不同推理档位下可能对应不同排名记录。
        </div>

        <!-- 覆盖不足原因 -->

        <div
          v-if="activeBoard === 'insufficient_coverage'"
          class="insufficient-explanation"
        >

          <h4>为什么这些模型没有进入综合排行榜？</h4>

          <p>
            以下模型仍然保留其已有的评测结果，但没有满足综合排名所需的覆盖条件。
            它们不代表性能较差。
          </p>

          <div
            v-for="model in sortedModels"
            :key="model.id"
            class="reason-row"
          >

            <div class="reason-model-header">

              <div>
                <strong>{{ model.model_name }}</strong>
                <small>
                  {{ model.model_id }} ·
                  {{ effortLabel(model.tested_effort) }}
                </small>
              </div>

              <el-tag type="warning">
                未进入综合榜
              </el-tag>

            </div>

            <div class="reason-metrics">
              <span>覆盖率：{{ formatCoverage(model.weight_coverage) }}</span>
              <span>评测维度：{{ model.axis_count }}</span>
              <span>独立发布方：{{ model.publisher_count }}</span>
            </div>

            <div class="reason-tags">

              <el-tag
                v-for="reason in getInsufficientReasons(model)"
                :key="reason"
                type="warning"
                effect="dark"
              >
                {{ reason }}
              </el-tag>

            </div>

            <div class="reason-axis-list">

              <div
                v-for="axis in model.axes || []"
                :key="axis.axis"
              >
                <span>{{ axisLabel(axis.axis) }}</span>
                <strong>{{ formatScore(axis.score) }}</strong>
              </div>

            </div>

          </div>

        </div>

        <!-- 模型能力和证据详情 -->

        <div class="ranking-detail-grid">

          <section class="panel model-detail">

            <div class="panel-heading">
              <div>
                <h3>模型能力分析</h3>
                <p>Model capability profile</p>
              </div>
              <span class="panel-index">01</span>
            </div>

            <template v-if="selectedModel">

              <div class="selected-model-heading">

                <div>
                  <h2>{{ selectedModel.model_name }}</h2>
                  <span>
                    {{ selectedModel.model_id }}
                    · {{ effortLabel(selectedModel.tested_effort) }}
                  </span>
                </div>

                <el-button
                  size="small"
                  type="primary"
                  plain
                  @click="goToPricing(selectedModel)"
                >
                  查看价格
                </el-button>

              </div>

              <div
                v-if="selectedAxes.length"
                ref="radarEl"
                class="ranking-radar"
              ></div>

              <el-empty
                v-else
                description="该模型暂时没有可展示的评测维度"
              />

              <div class="model-profile-metrics">

                <div>
                  <span>权重覆盖率</span>
                  <strong>
                    {{ formatCoverage(selectedModel.weight_coverage) }}
                  </strong>
                </div>

                <div>
                  <span>评测维度</span>
                  <strong>{{ selectedModel.axis_count }}</strong>
                </div>

                <div>
                  <span>独立发布方</span>
                  <strong>{{ selectedModel.publisher_count }}</strong>
                </div>

              </div>

            </template>

            <el-empty
              v-else
              description="请选择模型查看能力分析"
            />

          </section>

          <section class="panel benchmark-detail">

            <div class="panel-heading">
              <div>
                <h3>评测维度与证据</h3>
                <p>{{ selectedModel?.rank ? `综合排行榜 Rank ${selectedModel.rank}` : (selectedModel ? '未进入综合榜 · 评测证据' : '请选择模型查看评测证据') }}</p>
              </div>
              <span class="panel-index">02</span>
            </div>

            <template v-if="selectedModel">

              <div
                v-for="axis in selectedAxes"
                :key="axis.axis"
                class="benchmark-axis"
              >

                <div class="benchmark-axis-heading">
                  <strong>{{ axisLabel(axis.axis) }}</strong>
                  <span>{{ formatScore(axis.score) }}</span>
                </div>

                <el-progress
                  :percentage="Math.max(
                    0,
                    Math.min(100, Number(axis.score) || 0)
                  )"
                  :show-text="false"
                  :stroke-width="7"
                  :color="axisColors[axis.axis] || '#4388ff'"
                />

                <div
                  v-for="benchmark in axis.benchmarks || []"
                  :key="benchmark.cohort_id"
                  class="benchmark-source"
                >

                  <div>
                    <strong>{{ benchmark.benchmark }}</strong>

                    <small>
                      {{ benchmark.publisher }}
                      · {{ benchmark.harness || '未指定 Harness' }}
                    </small>

                    <small>
                      测试组：{{ benchmark.cohort_id }}
                    </small>

                  </div>

                  <el-button
                    v-if="benchmark.evidence?.source_url"
                    link
                    type="primary"
                    @click="openEvidence(benchmark.evidence.source_url)"
                  >
                    来源
                  </el-button>

                </div>

              </div>

            </template>

            <el-empty
              v-else
              description="请选择模型查看评测证据"
            />

          </section>

        </div>

      </template>

      <!-- ============================= -->
      <!-- B. Benchmark 单项排行榜 -->
      <!-- ============================= -->

      <template v-else>

        <section class="panel benchmark-search-panel">
          <div class="panel-heading">
            <div>
              <h3>Benchmark 测试组检索</h3>
              <p>Benchmark cohort discovery and filtering</p>
            </div>
            <span class="benchmark-result-count">共 {{ filteredCohorts.length }} 个测试组</span>
          </div>

          <div class="benchmark-filter-grid">
            <div class="benchmark-filter-field keyword-field">
              <label>关键词搜索</label>
              <el-input
                v-model="benchmarkKeyword"
                clearable
                placeholder="输入 Benchmark 名称、版本或测试组 ID"
                @keyup.enter="searchBenchmarkCohorts"
              />
            </div>
            <div class="benchmark-filter-field">
              <label>数据发布方</label>
              <el-select v-model="benchmarkPublisher" clearable placeholder="全部发布方" style="width:100%">
                <el-option v-for="publisher in benchmarkPublishers" :key="publisher" :label="publisher" :value="publisher" />
              </el-select>
            </div>
            <div class="benchmark-filter-field">
              <label>评测维度</label>
              <el-select v-model="benchmarkAxis" clearable placeholder="全部维度" style="width:100%">
                <el-option v-for="axis in benchmarkAxes" :key="axis" :label="axisLabel(axis)" :value="axis" />
              </el-select>
            </div>
            <div class="benchmark-filter-actions">
              <el-button type="primary" @click="searchBenchmarkCohorts">查询</el-button>
              <el-button @click="resetBenchmarkCohorts">重置</el-button>
            </div>
          </div>
        </section>

        <section class="panel benchmark-cohort-panel">
          <div class="panel-heading">
            <div>
              <h3>Benchmark 测试组列表</h3>
              <p>选择测试组查看该组内模型的单项排名</p>
            </div>
            <span class="benchmark-result-count">{{ filteredCohorts.length }} RESULTS</span>
          </div>

          <el-table
            :data="filteredCohorts"
            class="dark-table ranking-centered-table cohort-table"
            highlight-current-row
            :current-row-key="selectedCohortId"
            row-key="id"
            @row-click="selectCohort"
            empty-text="没有符合条件的 Benchmark 测试组"
          >
            <el-table-column label="Benchmark 测试组" min-width="290">
              <template #default="{ row }">
                <div class="ranking-model">
                  <strong>{{ row.config?.benchmark || row.id }}</strong>
                  <small>{{ row.id }}<template v-if="row.config?.benchmark_version"> · {{ row.config.benchmark_version }}</template></small>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="评测维度" min-width="130">
              <template #default="{ row }">{{ axisLabel(row.config?.axis) }}</template>
            </el-table-column>
            <el-table-column label="数据发布方" min-width="140">
              <template #default="{ row }">{{ row.publisher || row.config?.source_id || '--' }}</template>
            </el-table-column>
            <el-table-column label="推理档位" width="110">
              <template #default="{ row }">{{ effortLabel(row.config?.effort) }}</template>
            </el-table-column>
            <el-table-column label="测试日期" width="135">
              <template #default="{ row }">{{ formatDate(row.config?.leaderboard_date) }}</template>
            </el-table-column>
            <el-table-column label="模型数量" width="105">
              <template #default="{ row }">{{ (row.items || []).length }}</template>
            </el-table-column>
            <el-table-column label="排名用途" width="130">
              <template #default="{ row }">
                <el-tag :type="row.used_for_aggregation ? 'success' : 'info'">
                  {{ row.used_for_aggregation ? '参与综合评分' : '单项比较' }}
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
        </section>

        <section v-if="selectedCohort" class="panel benchmark-model-panel">
          <div class="panel-heading">
            <div>
              <h3>单项排名结果</h3>
              <p>{{ selectedCohort.config?.benchmark || selectedCohort.id }} · {{ axisLabel(selectedCohort.config?.axis) }} · {{ effortLabel(selectedCohort.config?.effort) }}</p>
            </div>
            <el-tag type="info">{{ benchmarkRows.length }} 个模型</el-tag>
          </div>

        <!-- 单项排名表格 -->

        <div class="ranking-table-wrap">

          <el-table
            :data="benchmarkRows"
            class="dark-table ranking-centered-table"
            v-loading="loading"
            empty-text="该测试组没有可展示的模型记录"
          >

            <el-table-column label="单项排名" width="105">
              <template #default="{ row }">
                <span class="rank-number top-rank">
                  {{ row.rank ?? '--' }}
                </span>
              </template>
            </el-table-column>

            <el-table-column label="模型名称" min-width="220">
              <template #default="{ row }">

                <div class="ranking-model">
                  <strong>{{ row.model_name }}</strong>
                  <small>
                    {{ row.source_model_name || row.model_id }}
                  </small>
                </div>

              </template>
            </el-table-column>

            <el-table-column label="原始分数" width="145">
              <template #default="{ row }">
                <span class="ranking-score">
                  {{ formatRawScore(row.raw_score) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column label="归一化分数" width="135">
              <template #default="{ row }">
                <span
                  v-if="row.normalized_score !== null &&
                    row.normalized_score !== undefined"
                  class="ranking-score"
                >
                  {{ formatScore(row.normalized_score) }}
                </span>
                <span v-else>不可比较</span>
              </template>
            </el-table-column>

            <el-table-column label="推理档位" width="110">
              <template #default="{ row }">
                {{ effortLabel(row.tested_effort) }}
              </template>
            </el-table-column>

            <el-table-column label="评测日期" width="125">
              <template #default="{ row }">
                {{ formatDate(row.evaluated_on) }}
              </template>
            </el-table-column>

            <el-table-column label="投票数量" width="115">
              <template #default="{ row }">
                {{
                  row.votes !== null && row.votes !== undefined
                    ? formatNumber(row.votes)
                    : '--'
                }}
              </template>
            </el-table-column>

            <el-table-column label="证据来源" width="100">
              <template #default="{ row }">

                <el-button
                  v-if="row.evidence?.source_url"
                  link
                  type="primary"
                  @click="openEvidence(row.evidence.source_url)"
                >
                  查看来源
                </el-button>

                <span v-else>--</span>

              </template>
            </el-table-column>

          </el-table>

        </div>

        </section>

      </template>

    </section>

    <!-- ============================= -->
  </div>
</template>

<style scoped>
.ranking-centered-table :deep(.el-table__header th),.ranking-centered-table :deep(.el-table__body td){text-align:center}.ranking-centered-table :deep(.el-table__body td:nth-child(2)){text-align:left}.benchmark-filter-grid{display:grid;grid-template-columns:minmax(260px,1.6fr) minmax(170px,1fr) minmax(170px,1fr) auto;gap:14px;align-items:end}.benchmark-filter-field{display:flex;flex-direction:column;gap:8px;min-width:0}.benchmark-filter-field label{font-size:13px;color:#8eafd5}.benchmark-filter-actions{display:flex;gap:8px;align-items:center}.benchmark-result-count{color:#20d6c5;font-size:13px;white-space:nowrap}.benchmark-search-panel,.benchmark-cohort-panel,.benchmark-model-panel{margin-top:16px}.benchmark-cohort-panel .el-table{cursor:pointer}.benchmark-model-panel .ranking-table-wrap{margin-top:12px}@media(max-width:1000px){.benchmark-filter-grid{grid-template-columns:1fr 1fr}.benchmark-filter-actions{grid-column:1/-1;justify-content:flex-end}}@media(max-width:620px){.benchmark-filter-grid{grid-template-columns:1fr}.benchmark-filter-actions{grid-column:auto}}
</style>
