<script setup>
import {
  ref,
  computed,
  nextTick,
  onMounted,
  onBeforeUnmount
} from 'vue'

import {
  Promotion,
  QuestionFilled,
  DocumentChecked
} from '@element-plus/icons-vue'

import {
  getApiErrorMessage,
  postAssistant,
  getAssistantDiagnostics
} from '../api/http'

// ==========================================
// 1. 页面基础状态
// ==========================================

const AS_OF = '2026-11-28'

const sending = ref(false)
const diagnosticsLoading = ref(false)

const error = ref('')
const diagnosticsError = ref('')

const messageInput = ref('')

// B 模块返回的连续对话状态
const assistantState = ref(null)

// 最新一轮助手结果
const latestResponse = ref(null)

// 历史消息
const messages = ref([
  {
    id: 1,
    role: 'assistant',
    content: '你好！我是 APRI AI 模型选型助手。',
    time: new Date().toLocaleTimeString()
  },
  {
    id: 2,
    role: 'assistant',
    content: '你可以告诉我模型的使用场景、预算、部署地区和 Token 用量。我会结合实际评测数据和官方报价，为你筛选合适的模型。',
    time: new Date().toLocaleTimeString()
  }
])

// 诊断数据
const diagnostics = ref(null)

// 聊天窗口
const chatContainer = ref(null)
const inputEl = ref(null)

// ==========================================
// 2. 示例问题
// ==========================================

const examples = [
  {
    label: '编程开发',
    icon: '⌘',
    text: '我需要一个适合编程开发的模型，能够找出仓库中的回归问题并补充测试，预算每月最多50美元。'
  },
  {
    label: '数学推理',
    icon: '∑',
    text: '我需要一个数学推理能力强的模型，主要用于复杂数学问题分析，预算每月50美元。'
  },
  {
    label: '比较前两名',
    icon: '⇄',
    text: '比较前两名模型，分析它们的性能、价格和评测证据。'
  },
  {
    label: '解释推荐理由',
    icon: '✳',
    text: '为什么推荐排名第一的模型？请解释具体依据。'
  }
]

// ==========================================
// 3. 对话状态计算
// ==========================================

const requirements = computed(() =>
  assistantState.value?.requirements || {}
)

const awaitingFields = computed(() =>
  assistantState.value?.awaiting || []
)

const lastModelIds = computed(() =>
  assistantState.value?.last_model_ids || []
)

const targetModelIds = computed(() =>
  assistantState.value?.target_model_ids || []
)

const isWaitingForInformation = computed(() =>
  awaitingFields.value.length > 0
)

// ==========================================
// 4. 最新推荐结果
// ==========================================

const recommendedModels = computed(() =>
  latestResponse.value?.items || []
)

const recommendationCount = computed(() =>
  recommendedModels.value.length
)

const responseQuestions = computed(() =>
  latestResponse.value?.questions || []
)

const responseWarnings = computed(() =>
  latestResponse.value?.warnings || []
)

const excludedModels = computed(() =>
  latestResponse.value?.excluded || {}
)

const monthlyCostTotal = computed(() =>
  recommendedModels.value.reduce(
    (sum, item) =>
      sum + Number(item.monthly_cost?.amount || 0),
    0
  )
)

const bestModel = computed(() =>
  [...recommendedModels.value].sort(
    (a, b) => Number(b.rank || 999) - Number(a.rank || 999)
  ).sort(
    (a, b) => Number(a.rank || 999) - Number(b.rank || 999)
  )[0] || null
)

// ==========================================
// 5. 评测覆盖诊断
// ==========================================

const coverageByAxis = computed(() => {
  const data = diagnostics.value?.coverage_by_axis || {}

  return Object.entries(data).map(([key, value]) => ({
    key,
    ...value
  }))
})

const rankRanges = computed(() =>
  diagnostics.value?.rank_ranges || []
)

const weightScenarios = computed(() =>
  diagnostics.value?.weight_scenarios || []
)

const catalogModels = computed(() =>
  diagnostics.value?.catalog_models || 0
)

const overallRankedCount = computed(() =>
  diagnostics.value?.overall_ranked_configurations || 0
)

const methodology = computed(() =>
  diagnostics.value?.methodology || ''
)

// ==========================================
// 6. 格式化工具
// ==========================================

function formatMoney(amount, currency = 'USD') {
  if (amount === null || amount === undefined) {
    return '--'
  }

  const symbol = currency === 'CNY'
    ? '¥'
    : currency === 'USD'
      ? '$'
      : `${currency} `

  return symbol + Number(amount).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  })
}

function formatScore(value) {
  if (value === null || value === undefined) {
    return '--'
  }

  return Number(value).toFixed(2)
}

function formatPercent(value) {
  if (value === null || value === undefined) {
    return '--'
  }

  return `${(Number(value) * 100).toFixed(1)}%`
}

function formatTokens(value) {
  if (value === null || value === undefined) {
    return '--'
  }

  return Number(value).toLocaleString('en-US')
}

function formatTime(value) {
  return value || ''
}

function interpretationLabel(value) {
  const labels = {
    local_llm: '本地模型解释',
    rules_fallback: '规则回退',
    rules: '规则引擎'
  }

  return labels[value] || value || '未提供'
}

function statusLabel(value) {
  const labels = {
    ok: '推荐成功',
    clarification_needed: '等待补充信息',
    insufficient_data: '数据不足',
    no_candidate: '没有合适候选'
  }

  return labels[value] || value || '处理中'
}

function axisLabel(value) {
  const labels = {
    coding: '编程开发',
    agent_terminal: 'Agent 任务',
    factual_qa: '事实问答',
    math_reasoning: '数学推理',
    preference: '对话偏好'
  }

  return labels[value] || value || '其他'
}

function weightStatusLabel(value) {
  const labels = {
    open_weights: '开放权重',
    closed_weights: '闭源权重',
    unknown: '未核实'
  }

  return labels[value] || '未知'
}

// ==========================================
// 7. 聊天滚动
// ==========================================

async function scrollToBottom() {
  await nextTick()

  if (chatContainer.value) {
    chatContainer.value.scrollTop =
      chatContainer.value.scrollHeight
  }
}

// ==========================================
// 8. 加载诊断数据
// ==========================================

async function loadDiagnostics() {
  if (diagnosticsLoading.value) return

  diagnosticsLoading.value = true
  diagnosticsError.value = ''

  try {
    const response = await getAssistantDiagnostics({
      as_of: AS_OF
    })

    diagnostics.value = response.data

    console.log(
      '[Assistant] 诊断数据加载成功',
      response.data
    )

  } catch (err) {
    console.error(
      '[Assistant] 诊断数据加载失败',
      err
    )

    diagnosticsError.value = getApiErrorMessage(err, '评测诊断数据暂时无法加载')

  } finally {
    diagnosticsLoading.value = false
  }
}

// ==========================================
// 9. 发送对话
// ==========================================


async function sendMessage(text = null) {
  const message = String(
    text ?? messageInput.value
  ).trim()

  if (!message || sending.value) return

  error.value = ''
  sending.value = true

  // 1. 保存发送前的对话状态
  const previousState = assistantState.value

  console.log('[Assistant] 发送前状态：', previousState)

  messages.value.push({
    id: Date.now(),
    role: 'user',
    content: message,
    time: new Date().toLocaleTimeString()
  })

  messageInput.value = ''

  await scrollToBottom()

  try {
    // 2. 将上一轮 state 原样传回 B 模块
    const payload = {
      message,
      state: previousState,
      as_of: AS_OF
    }

    console.log('[Assistant] 实际发送 Payload：', payload)

    const response = await postAssistant(payload)

    const result = response.data

    console.log('[Assistant] 接口完整响应：', result)

    // 3. 保存 B 模块返回的新 state
    if (result.state) {
      assistantState.value = result.state

      console.log(
        '[Assistant] 新 state 已保存：',
        assistantState.value
      )

    } else {
      console.warn('[Assistant] 本轮没有返回 state')
    }

    // 4. 更新推荐结果
    latestResponse.value = result

    // 5. 保存助手回复
    messages.value.push({
      id: Date.now() + 1,
      role: 'assistant',
      content: result.answer || '本轮请求已完成。',
      time: new Date().toLocaleTimeString(),
      status: result.status,
      interpretation: result.interpretation
    })

    await scrollToBottom()

  } catch (err) {
    console.error('[Assistant] 对话请求失败：', err)

    error.value = getApiErrorMessage(err, '助手请求失败，请检查后端服务。')

    messages.value.push({
      id: Date.now() + 2,
      role: 'assistant',
      content: `请求暂时失败：${error.value}`,
      time: new Date().toLocaleTimeString(),
      failed: true
    })

    await scrollToBottom()

  } finally {
    sending.value = false

    console.log(
      '[Assistant] Sending 状态已关闭：',
      sending.value
    )
  }
}

// ==========================================
// 10. 新建会话
// ==========================================

function newConversation() {
  assistantState.value = null
  latestResponse.value = null

  messageInput.value = ''
  error.value = ''

  messages.value = [
    {
      id: Date.now(),
      role: 'assistant',
      content: '已开启新的选型会话。请告诉我你的模型使用需求。',
      time: new Date().toLocaleTimeString()
    }
  ]

  nextTick(() => {
    inputEl.value?.focus()
  })
}

// ==========================================
// 11. 快捷问题
// ==========================================

function useExample(example) {
  sendMessage(example.text)
}

// ==========================================
// 12. 证据链接
// ==========================================

function openSource(url) {
  if (!url) return

  window.open(
    url,
    '_blank',
    'noopener,noreferrer'
  )
}

// ==========================================
// 13. 获取推荐模型的评测证据
// ==========================================

function getModelBenchmarks(model) {
  return (model.benchmark_evidence || []).flatMap(axis =>
    (axis.benchmarks || []).map(item => ({
      ...item,
      axis: axis.axis,
      axisScore: axis.score,
      weight: axis.weight
    }))
  )
}

// ==========================================
// 14. 生命周期
// ==========================================

onMounted(async () => {
  console.log('[Assistant] 页面已挂载')

  await loadDiagnostics()

  await nextTick()

  inputEl.value?.focus()
})

onBeforeUnmount(() => {
  console.log('[Assistant] 页面已卸载')
})
</script>

<template>
  <div class="assistant-page">

    <!-- ================================= -->
    <!-- 页面标题 -->
    <!-- ================================= -->

    <div class="assistant-header">

      <div>
        <div class="eyebrow">
          AI MODEL SELECTION INTELLIGENCE
        </div>

        <h1>AI 模型选型助手</h1>

        <p>
          通过自然语言描述需求，结合真实评测、官方报价和预算，
          智能筛选适合你的大模型。
        </p>
      </div>

      <div class="assistant-header-actions">

        <el-tag type="success" effect="dark">
          B 模块推荐引擎
        </el-tag>

        <el-button
          plain
          @click="newConversation"
        >
          ↻ 新建会话
        </el-button>

      </div>

    </div>

    <!-- ================================= -->
    <!-- 主体左右布局 -->
    <!-- ================================= -->

    <div class="assistant-layout">

      <!-- ================================= -->
      <!-- 左侧对话区 -->
      <!-- ================================= -->

      <section class="panel assistant-chat-panel">

        <div class="assistant-panel-header">

          <div>
            <h3>选型对话</h3>
            <p>Model selection conversation</p>
          </div>

          <el-tag
            :type="sending ? 'warning' : 'success'"
          >
            {{ sending ? '正在思考' : '助手就绪' }}
          </el-tag>

        </div>

        <!-- 对话消息 -->

        <div
          ref="chatContainer"
          class="assistant-chat-messages"
        >

          <div
            v-for="message in messages"
            :key="message.id"
            class="chat-message"
            :class="message.role"
          >

            <div class="chat-avatar">

              <span v-if="message.role === 'assistant'">
                A
              </span>

              <span v-else>
                C
              </span>

            </div>

            <div class="chat-message-content">

              <div class="chat-message-meta">

                <strong>
                  {{
                    message.role === 'assistant'
                      ? 'APRI Assistant'
                      : 'You'
                  }}
                </strong>

                <small>
                  {{ formatTime(message.time) }}
                </small>

              </div>

              <div
                class="chat-bubble"
                :class="{ 'chat-failed': message.failed }"
              >
                {{ message.content }}
              </div>

              <div
                v-if="message.status"
                class="chat-message-tags"
              >

                <el-tag size="small" type="info">
                  {{ statusLabel(message.status) }}
                </el-tag>

                <el-tag
                  v-if="message.interpretation"
                  size="small"
                >
                  {{ interpretationLabel(message.interpretation) }}
                </el-tag>

              </div>

            </div>

          </div>

          <!-- 思考动画 -->

          <div
            v-if="sending"
            class="chat-message assistant"
          >

            <div class="chat-avatar">
              A
            </div>

            <div class="chat-message-content">

              <div class="chat-message-meta">
                <strong>APRI Assistant</strong>
              </div>

              <div class="chat-bubble thinking-bubble">
                <span></span>
                <span></span>
                <span></span>
                正在分析你的需求...
              </div>

            </div>

          </div>

        </div>

        <!-- 示例问题 -->

        <div class="assistant-examples">

          <div class="example-heading">
            快捷选型场景
          </div>

          <div class="example-buttons">

            <el-button
              v-for="example in examples"
              :key="example.label"
              size="small"
              plain
              :disabled="sending"
              @click="useExample(example)"
            >
              <span>{{ example.icon }}</span>
              {{ example.label }}
            </el-button>

          </div>

        </div>

        <!-- 输入区 -->

        <div class="assistant-input-area">

          <el-input
            ref="inputEl"
            v-model="messageInput"
            type="textarea"
            :rows="3"
            :maxlength="2000"
            resize="none"
            placeholder="例如：我需要一个擅长编程的模型，每月预算50美元，每次输入1000 Token，输出250 Token..."
            :disabled="sending"
            @keydown.enter.exact.prevent="sendMessage()"
          />

          <div class="assistant-input-footer">

            <div class="input-hint">
              Enter 发送 · Shift + Enter 换行
            </div>

            <el-button
              type="primary"
              :loading="sending"
              :disabled="sending || !messageInput.trim()"
              @click="sendMessage()"
            >
              发送消息
              <el-icon><Promotion /></el-icon>
            </el-button>

          </div>

          <div
            v-if="error"
            class="assistant-error"
          >
            {{ error }}
          </div>

        </div>

      </section>

      <!-- ================================= -->
      <!-- 右侧推荐结果 -->
      <!-- ================================= -->

      <div class="assistant-results-column">

        <section class="panel assistant-result-panel">

          <div class="assistant-panel-header">

            <div>
              <h3>选型结果</h3>
              <p>Model recommendation results</p>
            </div>

            <el-tag
              v-if="latestResponse"
              :type="latestResponse.status === 'ok'
                ? 'success'
                : 'warning'"
            >
              {{ statusLabel(latestResponse.status) }}
            </el-tag>

          </div>

          <!-- 尚无推荐结果 -->

          <div
            v-if="!latestResponse"
            class="assistant-empty"
          >

            <div class="assistant-empty-icon">
              ✳
            </div>

            <h3>等待选型需求</h3>

            <p>
              请在左侧描述你的使用场景和预算，
              助手将为你分析候选模型。
            </p>

            <div class="empty-features">

              <span>性能分析</span>
              <span>成本测算</span>
              <span>证据追溯</span>

            </div>

          </div>

          <!-- 推荐结果 -->

          <template v-else>

            <div class="assistant-answer">

              {{ latestResponse.answer }}

            </div>

            <!-- 当前状态 -->

            <div class="assistant-result-meta">

              <span>
                计算日期：{{ latestResponse.as_of || AS_OF }}
              </span>

              <span>
                引擎：{{ interpretationLabel(latestResponse.interpretation) }}
              </span>

            </div>

            <!-- 推荐统计 -->

            <div class="assistant-result-stats">

              <div>
                <span>候选模型</span>
                <strong>{{ recommendationCount }}</strong>
              </div>

              <div>
                <span>预算排除</span>
                <strong>
                  {{ excludedModels.over_budget || 0 }}
                </strong>
              </div>

              <div>
                <span>报价异常</span>
                <strong>
                  {{ excludedModels.missing_or_ambiguous_quote || 0 }}
                </strong>
              </div>

            </div>

            <!-- 需要补充的信息 -->

            <div
              v-if="responseQuestions.length"
              class="assistant-questions"
            >

              <h4>还需要补充的信息</h4>

              <div
                v-for="question in responseQuestions"
                :key="question.field"
                class="assistant-question"
              >
                <el-icon><QuestionFilled /></el-icon>
                {{ question.text }}
              </div>

            </div>

            <!-- 推荐模型卡片 -->

            <div
              v-for="model in recommendedModels"
              :key="model.id"
              class="recommended-model-card"
            >

              <div class="recommended-model-header">

                <div class="recommended-model-rank">
                  #{{ model.rank }}
                </div>

                <div class="recommended-model-title">

                  <h3>{{ model.model_name }}</h3>

                  <small>
                    {{ model.model_id }}
                    · {{ model.tested_effort || '未注明档位' }}
                  </small>

                </div>

                <el-tag type="success">
                  推荐
                </el-tag>

              </div>

              <!-- 评分数据 -->

              <div class="recommended-score-grid">

                <div>
                  <span>质量得分</span>
                  <strong class="score-cyan">
                    {{ formatScore(model.quality_score) }}
                  </strong>
                </div>

                <div>
                  <span>成本得分</span>
                  <strong>
                    {{ formatScore(model.cost_score) }}
                  </strong>
                </div>

                <div>
                  <span>综合得分</span>
                  <strong class="score-blue">
                    {{ formatScore(model.score) }}
                  </strong>
                </div>

                <div>
                  <span>评测覆盖率</span>
                  <strong>
                    {{ formatPercent(model.quality_coverage) }}
                  </strong>
                </div>

              </div>

              <!-- 月度成本 -->

              <div class="recommended-cost">

                <div>
                  <span>预计月度 API 成本</span>
                  <small>
                    仅基于当前请求用量估算
                  </small>
                </div>

                <strong>
                  {{
                    formatMoney(
                      model.monthly_cost?.amount,
                      model.monthly_cost?.currency
                    )
                  }}
                </strong>

              </div>

              <!-- 权重与授权 -->

              <div class="recommended-model-meta">

                <div>
                  <span>权重状态</span>
                  <el-tag
                    :type="model.weights?.status === 'open_weights'
                      ? 'success'
                      : 'info'"
                    size="small"
                  >
                    {{ weightStatusLabel(model.weights?.status) }}
                  </el-tag>
                </div>

                <div>
                  <span>价格档位</span>
                  <el-tag size="small">
                    {{ model.monthly_cost?.tier || '未注明' }}
                  </el-tag>
                </div>

              </div>

              <!-- Benchmark 证据 -->

              <div
                v-if="getModelBenchmarks(model).length"
                class="recommended-evidence"
              >

                <h4>
                  <el-icon><DocumentChecked /></el-icon>
                  评测证据
                </h4>

                <div
                  v-for="benchmark in getModelBenchmarks(model)"
                  :key="benchmark.evidence?.record_id"
                  class="recommended-evidence-row"
                >

                  <div class="evidence-info">

                    <strong>
                      {{ benchmark.benchmark }}
                    </strong>

                    <small>
                      {{ benchmark.publisher }}
                      · {{ axisLabel(benchmark.axis) }}
                    </small>

                    <small>
                      原始分数：
                      {{ benchmark.raw_score ?? '--' }}
                      {{ benchmark.score_unit || '' }}
                    </small>

                  </div>

                  <el-button
                    v-if="benchmark.evidence?.source_url"
                    link
                    type="primary"
                    @click="openSource(benchmark.evidence.source_url)"
                  >
                    来源
                  </el-button>

                </div>

              </div>

              <!-- 报价证据 -->

              <div
                v-if="model.monthly_cost?.evidence"
                class="recommended-price-evidence"
              >

                <strong>官方报价依据</strong>

                <div>
                  {{ model.monthly_cost.evidence.source_id }}
                </div>

                <el-button
                  v-if="model.monthly_cost.evidence.source_url"
                  link
                  type="primary"
                  @click="openSource(model.monthly_cost.evidence.source_url)"
                >
                  查看官方报价
                </el-button>

                <small>
                  有效日期：
                  {{ model.monthly_cost.effective_range?.active_from || '--' }}
                </small>

              </div>

            </div>

            <el-empty
              v-if="
                latestResponse.status !== 'ok' &&
                !recommendedModels.length
              "
              :image-size="75"
              description="当前条件下暂时没有足够数据支持模型推荐"
            />

            <!-- 用量信息 -->

            <div
              v-if="latestResponse.usage"
              class="assistant-usage"
            >

              <h4>用量与成本测算口径</h4>

              <div>
                每月请求次数：
                {{ formatTokens(latestResponse.usage.requests_per_month) }}
              </div>

              <div
                v-if="latestResponse.usage.tokens_per_month"
              >
                月度输入 Token：
                {{
                  formatTokens(
                    latestResponse.usage.tokens_per_month.uncached_input
                  )
                }}
              </div>

              <div
                v-if="latestResponse.usage.tokens_per_month"
              >
                月度缓存 Token：
                {{
                  formatTokens(
                    latestResponse.usage.tokens_per_month.cached_input
                  )
                }}
              </div>

              <div
                v-if="latestResponse.usage.tokens_per_month"
              >
                月度输出 Token：
                {{
                  formatTokens(
                    latestResponse.usage.tokens_per_month.output
                  )
                }}
              </div>

            </div>

            <!-- 警告说明 -->

            <div
              v-if="responseWarnings.length"
              class="assistant-warnings"
            >

              <h4>数据使用说明</h4>

              <p
                v-for="warning in responseWarnings"
                :key="warning.code"
              >
                {{ warning.text }}
              </p>

            </div>

          </template>

        </section>

      </div>

    </div>

    <!-- ================================= -->
  </div>
</template>

<style scoped>
.assistant-chat-panel,.assistant-result-panel{height:100%;min-height:620px}.assistant-results-column{height:100%;display:flex;flex-direction:column}.assistant-chat-panel{display:flex;flex-direction:column}.assistant-chat-messages{flex:1;min-height:300px}
</style>
