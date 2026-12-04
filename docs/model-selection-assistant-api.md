# 给 C 的联调约定

前端先接一个同源 POST 和一个 GET。已提供可直接运行的 [演示页](http://127.0.0.1:8765/selection-assistant)、[真实多轮 JSON](../../handoff-data/b-assistant-demo-2026-11-28.json) 和 [诊断 JSON](../../handoff-data/b-assistant-diagnostics-2026-11-28.json)。

## 发送消息

`POST /api/v1/intelligence/assistant`，请求头为 `Content-Type: application/json`。

```json
{
  "message": "我想做编程，月预算最多 50 美元",
  "state": null,
  "as_of": "2026-11-28"
}
```

- `message` 为必填，1–1200 字符。
- `as_of` 可选，留空可省略该字段，按北京时间当天核算。用户固定核算日时，后续轮次继续传该日期。切换日期会重取适用报价。
- 首轮 `state` 传 `null` 或省略。后续保留上一轮返回的整个 `state`，原样送回。每个会话各保存一份；“新会话”清空状态。支持用表单预设 `state.requirements`，枚举及单位见下表。
- 同源部署时用相对路径。C 独立端口开发可把 `/api/v1/intelligence/` 通过开发代理转给 Flask，由代理保持同源调用语义。服务校验浏览器的 `Origin`。

## 处理回复

| 字段 | 用法 |
| --- | --- |
| `schema_version` | 当前为整数 1。 |
| `status` | `clarification_needed` 渲染追问，`ok` 渲染候选，`partial` 同时显示候选和缺口，`insufficient_data` 显示原因，`unsupported` 显示可支持的范围。 |
| `answer` | 可直接展示的中文回复。 |
| `questions[]` | 每项含 `field`、`text`。可生成输入提示，下一轮继续自然语言对话。 |
| `items[]` | 最多 5 项，按推荐分排序或按月费升序。 |
| `usage` | 无法核算时为 null，完整时包含月度各类 Token 和已知的代表性请求。 |
| `warnings[]` | 含 `code`、`text`，展示费率口径、评测限制。 |
| `excluded` | 由排除原因到数量的映射。 |
| `unavailable` | 指名比较时，无法展示的型号 ID 到排除原因的映射。 |
| `tools` / `interpretation` | 工具阶段名称及意图解析方式。后者为 `local_llm`、`rules`、`rules_fallback`，可选在调试时展示。 |

单项的 `model_id` 用于关联现有详情页，`id` 区分型号与评测档位。保留 `rank`、`tested_effort`、`quality_score`、`cost_score` 与 `benchmark_evidence[]`。月费在 `monthly_cost.amount`，币种在 `monthly_cost.currency`。费率和报价链接在 `monthly_cost.meter_per_million` 及 `monthly_cost.evidence.source_url`。评测链接由 `benchmark_evidence[].benchmarks[].evidence.source_url` 提供，原分、区间和组规模在相同的 benchmark item。纯算费请求的 `quality_score` 为 null，`benchmark_evidence` 为空。

成功处理或业务数据不足均使用 HTTP 200。请求字段不合法为 400，浏览器非同源调用为 403，请求体超过 16 KiB 为 413，数据库不可用为 503。操作无数据库写入。推荐页面以 `status` 和结构化字段决定呈现，不从 `answer` 正则提取型号和价格。

### 条件字段

| 条件 | 单位或枚举 |
| --- | --- |
| `scenario` | `general`、`coding`、`math`、`agent`、`factual`、`chat` |
| `preference` | `balanced`、`quality`、`budget` |
| `weights_status` | `any`、`open_weights`、`closed_weights` |
| `currency`、`region`、`tier` | 三字母大写币种，A 价目对应地区标识（`unspecified` 表示来源未注明），计费档默认 `standard` |
| `budget` | 当前选定币种的月度上限，非负数字 |
| `requests_per_month` | 每月请求次数，正整数 |
| `input_tokens_per_request`、`output_tokens_per_request`、`cached_input_tokens_per_request` | 单次请求的总输入、计费输出、缓存命中输入，非负整数 |
| `monthly_input_tokens`、`monthly_output_tokens`、`monthly_cached_input_tokens` | 相同定义的月度总量。填写月度总量时可另填单次输入和输出，以匹配带长度限制的报价。 |
| `minimum_context_tokens` | 所需已核验的最小上下文窗口，非负整数 |

当报价按一段代表性输入长度筛选费率时，前端可以提示这个口径适合请求规模相近的工作量。跨多档位的混合流量可拆成几次测算。输入和输出数字可能比旧接口的大，请保持 JSON 数值类型。

## 读取覆盖与稳定性

`GET /api/v1/intelligence/assistant/diagnostics?as_of=2026-11-28`。用 `coverage_by_axis`、`weight_scenarios`、`rank_ranges` 分别展示专项覆盖、权重变化和名次范围。核算日控制报价；评测为当前入库且有效的数据快照。
