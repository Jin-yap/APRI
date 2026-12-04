# 数据交接约定 v1

输入和输出均是 UTF-8 JSON。根对象包含 `schema_version`、`sources` 和 `records`。快照可以额外包含 `as_of_date`、`timezone` 或采集说明。每条记录独立带来源，因此可以增量交换。

## 每条记录的共同字段

| 字段 | 含义 |
|---|---|
| `id` | 稳定记录 ID。发布事件和订阅原始条目各有自己的 ID；两者可由后续分类层建立关联。 |
| `kind` | 记录类型，见下表。 |
| `source_id` | 对应 `sources[].id`。 |
| `source_url` | 可核对的原始 HTTPS 证据链接。文档没有条目深链时配合 `data.locator` 使用。 |
| `observed_at` | 采集或人工核对时间。快照使用北京时间日期，在线采集使用含时区的 UTC 时间。 |
| `data` | 按类型定义的字段。未知值使用 null。 |

| 记录类型 | 重点字段 |
|---|---|
| `source_entry` | `title`、`excerpt`、`published_on`、可选 `updated_on`、`locator`。这是供下游判断的原始索引记录，短摘录可作为预览，分类需要正文时再按原链接在许可范围内核对。 |
| `release_event` | `vendor`、`event_type`、`title`、`summary`、`published_on`、`model_ids`。可附 `effective_on`、带时区的 `effective_at`、`scheduled_retirement_on`、`model_version`、`locator`。计划日期与生效日期各自保留。 |
| `benchmark_result` | `model`、`benchmark`、`score`、`evaluated_on`、`effort`，可附区间、票数和名次。按原评测配置存储。 |
| `api_price` | `model_id`、`currency`、`price_unit`、`meter`、`conditions`。时段和价格生效边界在条件里，同一个模型可有多条记录。 |
| `subscription` | `provider`、`plan`、`currency`、`billing_period`、`price`、`quota`、`conditions`。不同厂商的 Credits、积分和 Token 保持各自单位。 |
| `price_change` | `offer_id`、`previous_price_id`、`new_price_id`、`currency`、`changes`。每条记录指向两个独立的价格版本。 |
| `agent_config` | `tool`、`setting`、`efforts`、`conditions`。文档支持能力和实际测试结果独立。 |

## 下游对接

- B 将采集的条目判断为新事件、已知事件更新或无关记录。将官网发布、平台上架与权重公开分别记录。同一模型的别名与解析到的快照应可追溯。
- B 匹配评测时同时确认模型和推理档位。不同来源的标签不一致时保留核对状态。Fable 5.2 的备用模型设置属于配置的一部分。
- C 先读 JSON 完成真实数据列表。价格页面根据地区、币种、计划和日期选择记录，保留用于折算的任务假设，展示原始费用和来源链接。
- 数据层按内容记录不同版本。重复导入同一记录不会增加当前记录数量，旧观测也不会覆盖更新后的内容。

## 审核队列

`python -m apri_ingest review` 从当前库导出独立的 `runtime/review-queue.json`。原数据文件继续用原来的 v1 格式。审核文件的根对象包含 `schema_version`、`scope`、`counts` 和 `items`。使用 `--pending-only` 只输出待审条目，`counts` 依然反映全库。

每个条目包括来源链接、标题、短摘录、发布日期、观测时间、原始 ID 和证据校验值。C 可用 `release_event_id` 关联到原始导出的正式事件。

| 状态 | 原因和处理 |
|---|---|
| `linked` | `reviewed_evidence`。已找到核对过的关联，可通过 `release_event_id` 和 `reviewed_on` 追溯。 |
| `needs_review` | `unreviewed` 表示尚无关联，`evidence_changed` 表示原有证据发生变化。此时 `release_event_id` 为 null。 |
| `excluded` | `manually_excluded`。审核决定为排除，来源和理由仍可查询。 |

B 核对一条已收录事件后，可把该条目的 `source_entry_id`、`source_url`、`published_on` 和 `evidence_sha256` 连同正式 `release_event_id`、复核日期 `reviewed_on` 加入 `data/reviewed-evidence.json`。同一原始条目当前对应一个正式事件。采集时刻变化不影响状态，标题、短摘录、定位信息、发布日期或来源链接变化会触发重新核对。审核队列里的短摘录保存在运行环境。

看板也支持将决定写入本地 SQLite `review_decisions`。`source_entry_id` 与 `evidence_sha256` 唯一标识本次审核的证据。相同决定重复提交会返回已保存结果，证据有变化时保留旧决定并重新进入待审。新增正式事件和保存决定在同一个事务中完成。人工记录包含 `action`、`review_note` 和 `reviewed_at`。

## 本地预览接口

运行 `python -m apri_ingest serve` 后，网页通过以下只读接口查询和采集命令共用的 SQLite 数据。

| GET 路径 | 返回内容和筛选参数 |
|---|---|
| `/api/v1/summary` | 发布记录数、厂商和事件类型、审核状态计数、参考数据分类型计数。 |
| `/api/v1/releases` | 正式事件列表，支持 `vendor`、`event_type` 和 `q`。 |
| `/api/v1/releases/{event_id}` | `event` 返回正式事件，`evidence` 返回已核对的采集条目。 |
| `/api/v1/review` | 审核条目列表，`status` 可选 `linked`、`needs_review` 或 `excluded`，支持 `q`。 |
| `/api/v1/reference` | 原始参考记录，`kind` 可选 `benchmark_result`、`api_price`、`subscription` 或 `agent_config`，支持 `q`。 |
| `/api/v1/benchmark-review` | 待确认模型匹配的评测记录。可用 `source_id` 筛选来源、`q` 搜索模型名。 |
| `/api/v1/pricing-history` | 价格、套餐和变更的分页历史。支持 `kind`、`source_id`、`q`。 |
| `/api/v1/pricing-review` | 未解决的价格或套餐候选，可用 `source_id` 筛选。 |
| `/api/v1/model-candidates` | 当前来源的模型匹配与待审候选。支持 `status`、`source_id`、`candidate_id`、`q`。 |
| `/api/v1/model-catalog` | 初始目录与当前 SQLite 审核结果组成的有效目录。 |
| `/api/v1/model-review-history` | 模型审核操作历史，支持 `candidate_id`。 |
| `/api/v1/selection` | 标准模型、评测、价格与套餐数据和覆盖情况，接受价格核算日期 `as_of`。 |

列表接口统一返回 `items`、`total`、`page` 和 `per_page`。页码从 1 开始，默认每页 15 条，最多每页 100 条。错误响应含 `error` 字段。参考记录保留原始评测算法、推理档位、货币和计费单位。榜单与成本折算可在这些字段上另行计算。

以 `serve --allow-review` 启动时，本机看板可对 `/api/v1/review/{source_entry_id}` 发送同源 POST。请求包含 `action`、`reason` 和 `evidence_sha256`。`link` 要求 `release_event_id`。`create` 要求 `event` 中的 `title`、`summary` 和 `event_type`，可选 `model_ids`。`exclude` 只记录决定。过时证据使用 HTTP 409。X 线索仅可排除或关联有厂商来源的既有发布。

## 模型选型数据

- `models` 以标准 `model_id` 标识模型变体。权重状态为 `open_weights`、`closed_weights` 或 `unverified`，并附出处。开放权重记录附厂商许可证名称，可据此制定开源榜口径。
- `benchmark_results` 保留测评分数、票数、区间、评测日期、实测档位及机构原标签。按来源、公布的模型名称和档位匹配。`axis` 为评测维度，`score_unit` 区分 Arena 评级与百分比。Terminal-Bench 的 `harness` 为实际使用的 Agent，榜单的模型发布日期保存为 `model_release_on`。Epoch AI 保留原始比例、百分比点标准误差和数据包行 ID。`source_license_differs` 提示机构标签与厂商许可证不一致。未标注的测试档位保持 null。
- `benchmark_cross_source` 按标准模型列出来源、独立发布方和在多个发布方出现的档位名称。同一发布方的两套题目各有记录，独立发布方数记为一个。同名档位下仍应核对工具和运行配置。署名与数据来源见 `benchmark_attribution`。
- `api_prices` 以供应商、API 名和已知版本匹配，保留原始计费表。价格日期用于计算 `example_cost`，时间窗口之外不返回金额。评测和发布仍按已保存的当前快照交付。每档价格都保留渠道和有效条件。
- `subscriptions` 保留原额度与周期。示例费用按厂商额度单位计算，适用于同一计量口径。年付折算月价保存在 `conditions.quoted_monthly_equivalent`，待核验的账单金额保留 null。
- `coverage` 明确指出未匹配的记录、缺测评或缺报价的模型，以及许可待核验的模型。人工核对时先检查此字段。

## 自动评测记录

- `data.score` 和 `data.raw_score` 保存发布方的原值。Arena 评级使用 `elo`。Agent Arena 的 IPS 使用 `ips`，分项指数使用 `index`，同时保留发布的原始分项。Terminal-Bench 的成功率使用 `percent`，Epoch AI 自动采集的比例使用 `fraction`，Artificial Analysis 指数使用 `index`。已有人工快照继续按各自记录的单位解释。跨机构比较应按原始量纲、评测和版本分组。
- `benchmark_version` 为成绩对应的评测版本。`benchmark_ingestion.dataset_revision` 为最近一次验证该成绩的数据版本，Arena 使用官方提交 SHA，其余来源使用收到的数据文件摘要。机构没有发布独立版本或测试时间时保留空值。`leaderboard`、`dataset_config`、`effort` 和 `harness` 用于区分评测口径和测试配置。
- `benchmark_ingestion.status` 可为 `active`、`inactive` 或 `seed_history`。只有完整成功更新才能让消失的记录失效。失效记录和历版成绩仍可追溯。默认选型接口、参考数据接口和导出只返回有效成绩及尚未由实时来源覆盖的种子数据。带 `--include-inactive-benchmarks` 的导出还包含失效数据和已被实时数据覆盖的种子成绩。
- `benchmark-history` 的 `run_id` 可关联 SQLite 的 `benchmark_run_files` 与 `benchmark_changes`。前者用 SHA-256 指向 `benchmark_raw_blobs.body_zlib`，可无损还原响应或选定 CSV 的字节。后者保存新增、修改、失效或恢复的记录 ID。每次成功更新的输入、成绩和变更在同一事务写入。更新失败保留上次成功的数据。
- 待审核队列按当前模型目录精确匹配模型名和档位。未匹配成绩保留原数据并带有 `needs_review` 状态，选型导出中的 `model_id` 为空。核验后添加目录别名即可匹配普通未登记结果。同一公开榜单出现无法区分的同名成绩时，保留各条原分和证据指纹，待来源提供可区分的型号或配置后再匹配。

### 验收记录 · 2026-11-26

离线测试共 40 项，通过了四个来源的解析、分页及完整性检查，并覆盖数据库回滚、并发旧结果保护、历史版本、失效与恢复、独立调度及待审核接口。

| 联网来源 | 验证结果 |
| --- | --- |
| Arena.ai | 提交 `62968a5a5be5cdfafef2b0fcab3a66fcd5f53190`，26 个子集、32,394 条成绩。8 条有身份歧义的成绩进入待审。 |
| Terminal-Bench | 覆盖 2.0、2.1、3.0、4.0、4.1，合计 300 条成绩。 |
| Epoch AI | FrontierMath 和 SimpleQA Verified 官方包的六个 CSV 共 512 条成绩。 |
| Artificial Analysis | 官方授权接口返回 HTTP 403，成功入库待账号或网络环境允许后核验。 |

三家公开数据源的第二次实采将 33,206 条结果全部标记为未变化。验证库通过 SQLite 完整性及外键检查，40 个已保存的原始文件内容通过 SHA-256 校验。参考数据、选型和待审接口均能读取真实数据。可用独立数据库复跑以下命令。

```text
python -m unittest discover -s tests -v
python -m apri_ingest --db runtime/benchmark-verification.sqlite3 seed
python -m apri_ingest --db runtime/benchmark-verification.sqlite3 benchmark-update --source all
python -m apri_ingest --db runtime/benchmark-verification.sqlite3 benchmark-history
python -m apri_ingest --db runtime/benchmark-verification.sqlite3 benchmark-update --source all --due
```

## 自动价格与套餐记录

- `conditions.effective_from`、`effective_through` 和 `effective_at` 存放厂商公布的生效日、截止日或时间点。没有公布生效日时，`price_monitor.active_from` 以首次观测的北京时间日期为准，`effective_date_basis` 标记为 `first_observed`。原始采集时间在 `observed_at`，资料推导日期在 `price_monitor.observed_on`。选型按日期查询，具体小时与续费边界见该条款的时间点和适用条件。
- `price_monitor.offer_id` 由来源、渠道、产品、币种、计费单位和适用维度共同确定。同一报价的复采只记录运行，变价或条款变更追加新版本。采购地区、部署范围、服务级别、峰谷档和输入长度条件不会共用一个报价。变更记录中的每个计费项含 `old`、`new`、`absolute` 和 `percent`，原价为零时百分比为空。
- `data.meter` 的输入、输出、缓存命中和按 TTL 区别的缓存写入保持独立。按小时计费的缓存存储使用 `conditions.cache_storage_per_million_token_hour`。套餐保留账单周期、实际报价、额度及单位、地区和公开适用模型。仅公布相对额度的套餐保留原文口径，供应商算力折算保持为空。
- 字段缺失、同一适用条件的报价冲突、无法解析的促销，以及从完整页面消失的报价进入待审核。之前的有效价格继续可查，明确到期的报价按到期日退出选型。学到更明确的同类报价时，采集器自动关闭相应旧待审项。
- 选型中的 `api_prices` 是官方渠道，`aggregator_api_prices` 是聚合报价。`price_crosschecks` 保留明确匹配的同币种报价差异。OpenRouter 目录是路由平台自身的公布价格，具体供应商、地区和缓存条款可能不同。只在支持的上下文范围内计算示例成本，费率分档直接传给下游。
- `GET /api/v1/selection?as_of=YYYY-MM-DD&price_history=true` 或 CLI 的 `--include-price-history` 可返回历史版本。普通查询保留尚无实采报价替代的种子记录。`pricing-runs` 记录每次请求结果、最后成功时间和内容 SHA-256。

### 价格采集验收 · 2026-11-26

两轮联网批量执行覆盖七家官方 API 定价、公开消费和开发者套餐，以及 OpenRouter 模型目录。首次写入 1,013 个官方 API 报价版本、33 个套餐报价版本和 443 个 OpenRouter 报价版本。第二轮这 1,489 个版本全部未变化。17 个来源通过到期判断，随后执行的到期模式均跳过。智谱 Coding Plan 来源仅公开积分及支持模型，三个套餐月费保留为待审核。

独立验证库记录了 20 条已公布价格切换。Gemini 4 Carbon 的标准付费输入和输出价在 2026-11-30 分别是每百万 Token 2 和 10 美元。2026-12-01 的选型查询返回 4 和 20 美元，并可同时查询两个实采版本及变动幅度。[Gemini API 官方价目](https://aistudio.google.com/docs/pricing)

50 项离线测试通过。实际验证还检查了 SQLite 完整性、重复采集去重、历史与待审接口、OpenRouter 渠道隔离及 6 项同币种对照。Windows 定时任务脚本已通过预演。

## 模型发现、目录与审核

- 候选从当前 SQLite 中的官方发布、评测和报价投影生成，采集后即可查询，已有数据库无需重新采集。候选保存来源、原名、厂商证据、型号系列、已提取的版本和大小、变体、预览标记、实测档位及部署方。发布文本只有名词提及时保留为线索。评测机构自己的 ID 存为 `publisher_model_id`，评测人提供的 API ID 声明供人工核验。
- `official_id` 按提供商作用域和已公布版本精确匹配，滚动别名必须有实际版本。`catalog_alias` 与 `reviewed_alias` 保留来源及档位作用域。只有完整名称标准化后唯一、厂商已确认且版本与部署条件兼容时才用 `normalized_name`。模糊与 Embedding 给出候选顺序，结果仍为待审。
- `model_match` 保留方式、状态、待审原因、候选 ID、版本、测试档位与部署方。聚合报价可提供明确标注的 `comparison_model_id` 用于价格参考。聚合报价保留独立供应商作用域，`comparison_model_id` 不计作已确认的实体匹配。
- `selection.coverage` 中 `matched_model_count` 按独立目录实体计。 `unmatched_model_count` 和 `rejected_model_count` 按来源作用域的不同候选计。 `evaluated_without_prices` 与 `priced_without_evaluations` 使用当前有效的官方价格。 `missing_effort_record_ids` 查评测的实测档位，`missing_model_version_record_ids` 查来源记录的版本，`unverified_weights` 列权重状态待核对的实体。
- 本机审核模式用同源 POST `/api/v1/model-candidates/{candidate_id}/review`。提交包含 `action`、`reason`、`revision`，新增还需 `model_id`，合并或设置别名需 `target_model_id`。新模型权重默认待核验，可提供有出处的 `weights`。修改、理由及前后状态和证据一起写入 SQLite，重复提交同一决定幂等，过期的审核版本返回 409。

### 实际验证 · 2026-11-26

在独立数据库采集 Google 和百炼 65 条发布条目、Epoch 512 条评测。实采发现 `qwen3.8-flash` 后完成试验审核，生效目录让选型接口自动关联了该模型的 9 条真实百炼报价。此审核只写入验证库。59 项离线测试通过，其中模型机制覆盖滚动别名、版本和部署隔离、档位区分、人工审核及历史。Embedding 请求格式、排序和响应校验通过离线测试，本机运行时未发现可用的 Ollama 服务。
