# 模块 B · 事件抽取与模型选型

事件抽取读取 A 的 v1 原始记录快照，负责分类、提取字段和定位证据。榜单读取 A 的 v1 选型数据，对已确认身份的模型和报价做比较。C 可以消费 JSON 导出或查询新增的 Flask 接口。

```mermaid
flowchart LR
    A[A 采集 source_entry] --> B[规则初筛与模型抽取]
    B --> V[校验字段及原文位置]
    V --> H[A 审核队列]
    H --> R[确认的 release_event]
    R --> C[C 列表与详情]
    D[A 选型数据] --> S[B 综合榜单与成本比较]
    S --> C
```

## 抽取和审核

六种事件为 `product_release` 产品发布、`version_update` 版本更新、`feature_update` 功能更新、`model_release` 模型发布、`pricing_change` 计费变动和 `api_update` API 更新。案例、教程、研究、没有产品落地的合作和单纯下线公告标为 `non_release`。一条文本提取一项主事件。以 `release_channel` 区分原厂宣布、第三方平台上架及权重公开。多模型同文发布时，审核员可以补充精确模型 ID。

输入沿用 A 的 `source_entry`。若提供 `data.body` 或 `data.text`，B 优先读取该字段，否则读取 `data.excerpt`。实验使用官方标题和简短摘要。公布日沿用 `published_on`，只在原文明确给出唯一 ISO 生效日期时填写，否则保留 `effective_on=null`。

- 规则在标题上匹配关键词和已知型号，可离线运行。
- 直接 LLM 读取相同输入，要求 JSON，输出保留作对照。
- 混合方法先筛掉少量明确非发布标题，余下条目使用规则提示和受 Schema 约束的 LLM。程序核对原文，缺证据的候选交人工复核。

`items[].evidence` 的 `field` 为 `title` 或选用的 `text`，`start` 和 `end` 为从 0 起算、右端不包含的 Unicode 字符位置。产品名及版本只在文本支持时保留在混合方案。模型 ID 采用标准名或目录 ID 的唯一精确匹配。已知事件建议要求相同来源、同证据 URL 和公布日，并核对相同标题、定位符或明确匹配的模型与事件类型。遇到多个目标保留待审。

`disposition` 表示 `new_event`、`known_event_update`、`irrelevant` 或 `needs_review`。B 的 `status=needs_review` 表示尚未人工确认。`confidence` 表示证据支持程度，`issues` 列出异常。通过核对后，A/C 可在审核看板或同源 `POST /api/v1/review/<source_entry_id>` 提交 `review_proposal`，同时填写审核员自己的 `reason`。A 校验证据哈希，过期证据返回 409。B 保留抽取结果，正式事件由 A 的审核事务写入。A 现有审核接口接收标题、摘要、类别和模型 ID。C 若需额外展示 B 的版本、发布渠道和完整证据区间，可以通过 `source_entry_id` 与已审核证据关联。

```text
python -m apri_intelligence extract runtime/b-input.json --method rules --out runtime/b-rules.json
python -m apri_intelligence extract runtime/b-input.json --method hybrid --out runtime/b-hybrid.json
python -m apri_intelligence evaluate --split test --out runtime/b-test-results.json --batch-size 6 --retry-llm-with-schema --progress
python -m apri_intelligence rescore ../handoff-data/b-test-results.json --out runtime/b-metrics-check.json
```

混合抽取和完整的三组实验需要本机 Ollama。默认 `http://127.0.0.1:11434` 和 `qwen3.5:9b`，可用 `--endpoint`、`--model` 或环境变量 `APRI_OLLAMA_URL`、`APRI_OLLAMA_MODEL` 调整。`--retry-llm-with-schema` 只重跑直接 LLM 的技术失败条目，保留首次有效预测。直接 LLM 也可加 `--structured-baseline` 从第一轮就约束返回格式。程序只请求回环地址，连接和格式失败会明确记入结果。

## 榜单和成本推荐

```text
python -m apri_ingest --db runtime/b-handoff.sqlite3 selection --as-of 2026-11-26 --out runtime/b-selection.json
python -m apri_intelligence rank runtime/b-selection.json --out runtime/b-rankings.json
python -m apri_intelligence recommend runtime/b-rankings.json --currency USD --region unspecified --max-cost 1 --out runtime/b-recommendations.json
```

`GET /api/v1/intelligence/rankings` 支持 `as_of`。返回 `boards.overall`、`open_weights`、`closed_weights`、`by_effort` 和 `insufficient_coverage`。未核实权重状态的型号不归入开放或闭源分榜。相同模型不同测试档位各列一行。

`benchmark_cohorts` 按来源、题集、版本、档位、Agent 与配置、单位及数据版本分组。保留原分、区间、样本量及出处。组内至少两个模型且档位明确时按中位秩折算 0–100 的样本内百分位。相同维度先按发布方平均，遇同机构同题集的多个配置时从综合分省略该项。四维权重为对话偏好 30%、终端任务 30%、数学 25%、事实问答 15%。综合榜至少覆盖两个维度、两个独立评测方及 40% 权重，按已观测权重计算加权均值。不同覆盖组合和档位的综合分受对照样本影响，阅读时应同时看覆盖、组大小和单项原分。可修改 `data/intelligence/ranking-policy.json` 查看其他权重。价格核算日仅作用于报价，评测使用 A 保存的有效快照。

`costs.api` 按币种、地区、渠道、计费档、部署和时段等条件分组。默认每项价格估算对应 10 万未缓存输入和 2 万计费输出 Token。普通档通过配置中的对应关系对齐。存在冲突、附加限制或身份未确认的报价进入参考或排除清单。具体适用条件及原费率随单条报价返回。套餐按供应商、币种、地区、额度单位和优惠条件分组。折算每千厂商单位，积分、请求、Token 均保留自己单位。

`GET /api/v1/intelligence/recommendations` 支持 `as_of`、必需的 `currency`、`region`，可选 `tier`（默认为 standard）、`max_cost`、`weights_status` 及 `use_case`（balanced、quality、budget）。`region=unspecified` 只匹配未公布地区的报价。服务筛选指定预算内、兼容且身份匹配的直连报价，与综合分按标准模型 ID 对齐。每条给出配置、覆盖、成本、来源和质量成本分项。评测档位与 API 计费档需分别看待。缺可靠候选时状态为 `insufficient_comparable_data`。
