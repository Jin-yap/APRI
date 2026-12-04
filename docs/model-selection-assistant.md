# APRI 模型选型助手

首版原型沿用 A 的 SQLite、模型目录和选型数据，以及 B 已有的四维综合榜。新增自然语言入口、场景化筛选、月度 API 估算和权重诊断。C 可先用演示页和实际请求样例并行开发。

## 本机运行

在 `project/` 目录操作。Python 需要 3.10 或更新版本。使用同一个演示库导入 A 的联调快照和编程样本。

```text
python -m pip install -r requirements.txt
python -m apri_ingest --db runtime/assistant-demo.sqlite3 seed ../handoff-data/public-update-sample-2026-11-26.json
python -m apri_ingest --db runtime/assistant-demo.sqlite3 seed data/intelligence/arena-coding-sample-2026-11-22.json
python -m apri_ingest --db runtime/assistant-demo.sqlite3 serve
```

在 Ollama 下载并启动 `qwen3.5:9b` 后，打开 [模型选型助手](http://127.0.0.1:8765/selection-assistant)。默认连接本机 `127.0.0.1:11434`，可通过 `APRI_OLLAMA_URL` 和 `APRI_OLLAMA_MODEL` 修改。Ollama 无法连接或输出结构校验失败时，程序使用规则处理明确的场景、用量和预算。只做本机前端联调时可把环境变量 `APRI_ASSISTANT_MODE` 设为 `rules`。

复现本文报价时，在页面把核算日设为 2026-11-28。

## 一次选型怎么走

```mermaid
flowchart LR
    C[用户当前消息和上一轮状态] --> I[本机模型解析与规则核对]
    I --> V{用途与计费条件够用吗}
    V -- 缺条件 --> Q[生成追问]
    V -- 够用 --> A[读 A 的模型目录和选型视图]
    A --> E[按场景读取可比评测]
    A --> P[按有效报价和月用量算成本]
    E --> F[按硬条件筛选与排序]
    P --> F
    F --> R[回复、候选、原始证据和新状态]
```

模型只从当前消息识别动作和条件。每个更新携带原文字段证据，数字需要可从证据核对。程序校验枚举、数值、币种和地区，负责查询、计算、排除候选及生成回复。助手没有数据库写入口。历史对话由前端保存，后端回传下一轮所需的需求、待补条件，以及上一轮的型号 ID。

支持推荐、指定型号对比、比较前两名、解释推荐和只算月费。可改预算、计费口径、用量、开放权重和优先级，并区分未填写预算与显式为零。币种变更后旧预算需要确认。按请求计费分档的报价需要单次输入及输出长度；如果只给了月度总量，遇相关报价时会要求补充代表性请求。指定最低上下文长度时，只使用所选报价条件中已核验的窗口值。

## 计费和评价口径

- 月度用量可用输入及输出 Token 总量，或用调用次数乘单次输入及输出。可额外填其中多少输入命中缓存。计费输入拆成未缓存和缓存命中两部分。月费等于各类月用量乘其每百万 Token 费率之和。输入总量包含缓存命中量，输出填实际计费 Token。缓存写入、包月额度、税费、自部署和外部工具费用目前另算。
- 只在同币种、地区、计费档和核算日比较官方直连报价。维护期和生效日沿用 A 的逻辑。促销、特定服务条件、聚合商报价和冲突费率目前仅可在原选型数据中核对。缺少限额、费率或专项评测时通过排除原因提示。
- 通用模式复用原四维权重及门槛。数学、终端 Agent、事实问答、对话和编程分别读取相应评测维度，保留测试档位。编程数据映射 Arena Text 的风格控制 Coding 分组，和对话偏好分别统计。专项允许从一个合格评测方得到暂定比较，同组至少两个模型，评测版本、档位和口径仍需一致。
- 推荐先按预算及硬条件过滤，再按场景分和同一批候选内的成本分合成排序。沿用 balanced、quality、budget 三档质量占比 65%、85%、30%。场景分为组内相对尺度。小样本的 0 或 100 表示所在组的下限或上限，不代表绝对能力。返回原始分、组大小、已知区间、票数、测试档位及来源。
- 编程演示选用 2026-11-22 官网明确展示的 Gemini 4 Carbon 和 Gemini 4 Argon 两条整数分。它们都是 High 档，展示分分别为 1567 与 1554。未从页面推断票数或区间。正式评测可接入同一 Arena 数据集更多已匹配型号。仓库修复是另一个目标，可将同一运行环境的 SWE-bench Verified 结果作为后续单独来源。 [Arena 编程榜](https://arena.ai/leaderboard/chat/text/coding) · [Arena 数据集说明](https://arena.ai/blog/arena-leaderboard-dataset) · [SWE-bench 官方榜](https://www.swebench.com/)

## 实测与限制

A 的 19 个目录型号中，7 个型号与档位配置进入原综合榜。对话、终端 Agent、数学、事实问答和编程分别有 11、2、11、10、2 个可形成同组对照的型号。终端 Agent 虽匹配了 13 个型号，多数对应不同 Agent、档位或配置，因此收敛到 2 个真正可对比的型号。完整覆盖和排除口径由诊断接口返回。

固定现有候选和原始观测，用团队权重、等权以及逐维权重乘 0.8 或 1.2 后归一化，共做 10 组对照。Claude Fable 5.2 Max 与 Gemini 4 Carbon High 始终并列第 1，Kimi K3 Max、GPT-6.2 Astra Max 的名次在第 3–4 名之间变化。这个结果验证了样本对权重扰动的敏感性，实际还受到来源、覆盖和测试统计误差影响。演示继续使用原权重，便于与 v1 对比。

本机 Ollama 和 Flask 接口跑通五轮对话。模型把“找出仓库的回归问题并补上测试”识别为编程。补充每月 1 万次请求、每次输入 1000（其中 200 命中缓存）和计费输出 250 后，两条报价均为 41.20 USD/月。比较、追问来源、将预算下调至 40 USD 均按预期返回；补用量一轮使用规则回退。另在离线集成测试中验证 10M 输入加 2.5M 输出时，Gemini 4 Carbon 的核算日从 11 月 28 日改至 12 月 1 日，月费由 45 到 90 USD。页面验证覆盖追问、候选卡和证据展开。单次演示用于验收链路，意图识别仍需更多不同说法的人工样本评估。 [Ollama 结构化输出](https://docs.ollama.com/capabilities/structured-outputs)

- [给 C 的接口说明](model-selection-assistant-api.md)
- [五轮实测接口数据](../../handoff-data/b-assistant-demo-2026-11-28.json)
- [权重与覆盖诊断输出](../../handoff-data/b-assistant-diagnostics-2026-11-28.json)
