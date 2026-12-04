# 模块 B · 抽取与选型验收

## 标注集与对照条件

120 条官方发布源的标题及短摘要。发布和非发布各 60 条。开发集 72 条、测试集 48 条，各组正负各半。六类事件使用一项主标签。标签为本次交接的单轮初标，等待 A、C 交叉复核。仅有标题的条目仍保留官方出处。输入没有包含新闻正文全文。

| 标签 | 开发集 | 测试集 |
| --- | ---: | ---: |
| 产品发布 | 2 | 1 |
| API 更新 | 3 | 1 |
| 功能更新 | 26 | 17 |
| 模型发布 | 2 | 2 |
| 非发布 | 36 | 24 |
| 价格变动 | 2 | 1 |
| 版本更新 | 1 | 2 |

来源分布为 OpenAI 新闻 70 条、Cursor 更新 24 条、GitHub Copilot 更新 18 条、GitHub 博客 8 条。链接、日期和短摘要保存在标注集。样本按题意平衡抽取，非发布样本较多来自 OpenAI 新闻，正例偏向功能更新和更新日志。结果局限于这 48 条，不足以估计真实线上发布比例、跨厂商稳定性和少数类泛化。

三组使用相同测试 ID 和文本。规则读标题。直接 LLM 读标题及短摘要并输出 JSON。混合方案额外采用规则初筛、规则提示、Schema 和证据校验。前两种同样记录是否能找到原文片段。二分类以是否为监测事件为目标，七类宏 F1 分别计算各类 F1 再平均。字段一致率使用有明确参考字段的正例，要求类别和字段同时正确。公布日取 A 的源元数据，与模型自行推断时间分开解释。证据可定位率只判断给出的文字是否能在输入中找到，证据能否充分支撑事件含义仍需要人工复核。

运行环境为 Apple M4 和 Ollama 0.34.2。两组 LLM 使用 Qwen3.5:9b 的 Q4_K_M 量化模型，温度 0、seed 26。模型摘要及数据哈希保存在结果 JSON。

## 48 条测试集的实测

| 方案 | 发布精确率 | 发布召回率 | 发布 F1 | 七类准确率 | 七类宏 F1 | 证据可定位 | 技术失败 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 规则 | 83.3% | 41.7% | 55.6% | 62.5% | 51.2% | 12/12 | 0 |
| 直接 LLM | 91.7% | 91.7% | 91.7% | 83.3% | 56.2% | 24/24 | 0 |
| 混合 | 95.7% | 91.7% | 93.6% | 89.6% | 62.6% | 22/23 | 0 |

| 方案 | 产品名正确 | 版本正确 | 公布日与类别同时正确 | 发布渠道正确 | 拟转人工审核 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 规则 | 2/11 | 3/5 | 8/24 | 1/2 | 12 |
| 直接 LLM | 6/11 | 1/5 | 18/24 | 0/2 | 24 |
| 混合 | 5/11 | 0/5 | 20/24 | 0/2 | 18 |

初次运行后仅重试格式失败条目，已有效返回的分类保持原记录。直接 LLM 重试 32 条并恢复 32 条。直接 LLM 的重试使用 Schema 约束 JSON 格式，保持无规则提示和无混合字段核验。各轮时间和首次失败计数保存在结果中。

相对直接 LLM，混合方案的发布事件 F1 提高 2.0 个百分点。审核建议仅用于人工核对，统计中没有把它们算成已确认发布。

### 错误案例

| 官方标题 | 参考类别 | 规则 | 直接 LLM | 混合 |
| --- | --- | --- | --- | --- |
| [Introducing ChatGPT Images 2.5](https://openai.com/index/introducing-chatgpt-images-2-5) | 版本更新 | 产品发布 | 模型发布 | 产品发布 |
| [Build more responsive apps with the Decisions API](https://openai.com/index/decisions-api) | API 更新 | 非发布 | 非发布 | 非发布 |
| [Richpanel helps companies automate 50% of support in 30 days](https://openai.com/business/customer-stories/richpanel-ai-customer-support) | 非发布 | 功能更新 | 非发布 | 功能更新 |
| [Voice Chat with Agents](https://cursor.com/changelog/voice-chat) | 功能更新 | 非发布 | 功能更新 | 功能更新 |

规则只看标题，Voice Chat with Agents 这一类标题缺少显式发布动词时容易漏掉。混合方法仍把 ChatGPT Images 2.5 判断为产品发布。它能判断存在更新，版本类别仍需复核。Decisions API 的输入缺少明确上线叙述，混合方法判为非发布。这是优先检查短摘要和初标的一例。

优先复核类别边界、版本和语义。独立抽查通过后再将模型建议接入生产审核。当前测试没有覆盖按完整正文抽取、多事件拆分、跨厂商译名冲突和全天候采集恢复。

## A 交接样本验收

在 A 的 19 个目录模型和 52 条评测样本中，综合榜有 7 个型号与档位组合。开放权重分榜 2 条，闭源分榜 5 条。成本输出包含 27 个 API 条件组和 4 个套餐条件组。同口径美元预算 1 美元的样例返回 3 个候选配置。价格日期切换使用 A 的有效版本，Gemini 4 Carbon 在 2026-11-26 与 2026-12-01 的同一测算用量分别为 0.40 与 0.80 美元。这验证了接口与账期边界，综合榜百分位只适用于交接样本。

发布联调在独立 SQLite 中进行。抽取一条官方公开发布，通过 A 审核接口模拟审核员提交，随后通过发布详情查询正式事件和原始来源。包内附无模型的离线测试和原始运行数据。

## 复现

以下命令从 project 目录运行。

    python -m unittest discover -s tests -v
    python -m apri_intelligence evaluate --split test --batch-size 6 --retry-llm-with-schema --progress --out runtime/b-test.json
    python -m apri_intelligence rescore ../handoff-data/b-test-results.json

在 Ollama 中准备 qwen3.5:9b 并启动本机服务。首次运行受模型载入与格式重试影响，可用交接包中的 b-test-results.json 查看逐条预测、原文证据、错误、指标和运行参数。

公开文档来源：[OpenAI 新闻订阅](https://openai.com/news/rss.xml) · [Cursor 更新日志](https://cursor.com/changelog) · [GitHub Copilot 更新日志](https://github.blog/changelog/?label=copilot) · [GitHub 博客](https://github.blog/) · [Ollama 结构化输出](https://ollama.com/blog/structured-outputs)。
