const $ = (id) => document.getElementById(id);
const views = [...document.querySelectorAll("[data-view]")];
const state = { view: "releases", page: 1, version: 0, detailVersion: 0, summary: null };
const pageSize = 12;

const labels = {
  model_release: "模型发布", model_update: "模型更新", api_availability: "API 上线",
  api_update: "API 更新", model_deprecation: "停用或迁移", feature_update: "功能更新",
  product_release: "产品发布", weights_available: "权重公开", platform_listing: "平台上架",
  price_change: "价格调整", benchmark_result: "评测", api_price: "API 价格",
  subscription: "套餐", agent_config: "Agent 配置", linked: "已关联", needs_review: "待审核",
  deepseek_updates: "DeepSeek", anthropic_platform: "Anthropic",
  google_api: "Google", openai_news: "OpenAI", kimi_research: "Kimi 研究",
  zhipu_platform: "智谱", bailian_releases: "阿里云百炼", simon_x: "Simon Willison · X",
  raschka_x: "Sebastian Raschka · X", unreviewed: "尚未核对",
  evidence_changed: "证据发生变化", reviewed_evidence: "证据已核对",
  excluded: "已排除", manually_excluded: "人工排除", create: "新增发布", link: "关联已有事件",
  exclude: "排除",
  standard_paid: "标准付费", batch_paid: "批处理", standard: "标准", peak: "高峰",
  off_peak: "空闲时段", uncached_input: "未缓存输入", cached_input: "缓存输入",
  output: "输出", cache_write_30m: "写入缓存（30 分钟）", cache_write_12h: "写入缓存（12 小时）",
  cache_write_5m: "写入缓存（5 分钟）", cache_write_1h: "写入缓存（1 小时）",
  monthly: "月度额度", rolling_5h: "滚动 5 小时", weekly: "每周额度",
  credits: "Credits", points: "积分", per_1000000_tokens: "每百万 Token", month: "每月",
  year: "每年", relative_agent_allowance: "Agent 相对额度", relative_factor: "倍",
};
const label = (value) => labels[value] ?? value ?? "未核验";

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function sourceLink(container, value, title = "打开官方来源") {
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) return;
    const a = node("a", title);
    a.href = url.href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    container.append(a);
  } catch {
    // Unknown or invalid source links stay as plain record data.
  }
}

function facts(container, rows) {
  const list = node("dl", undefined, "facts");
  for (const [name, value] of rows) {
    if (value === undefined || value === null || value === "") continue;
    list.append(node("dt", name), node("dd", String(value)));
  }
  if (list.children.length) container.append(list);
}

async function requestJSON(path, params, options) {
  const url = new URL("/api/v1/" + path, location.origin);
  if (params) url.search = params.toString();
  const response = await fetch(url, options);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "暂时无法读取数据。");
  return body;
}

function describe(row) {
  if (state.view === "review") return {
    title: row.title, meta: [label(row.source_id), row.published_on], kind: row.status,
  };
  const data = row.data;
  if (row.kind === "release_event") return {
    title: data.title, meta: [data.vendor, data.published_on || data.effective_on], kind: data.event_type,
  };
  return {
    title: data.model || data.model_id || data.plan || data.tool,
    meta: [data.vendor || data.provider || label(row.kind), data.evaluated_on || row.observed_at,
           label(data.conditions?.tier ?? "")], kind: row.kind,
  };
}

function money(value, currency) {
  if (value === null || value === undefined) return "未核验";
  return new Intl.NumberFormat("zh-CN", {
    style: "currency", currency, maximumFractionDigits: 8, minimumFractionDigits: 0,
  }).format(value);
}

function releaseDetails(result) {
  const pane = $("detail");
  const row = result.event;
  const data = row.data;
  pane.replaceChildren(node("div", label(data.event_type), "tag"), node("h2", data.title),
                       node("p", data.summary));
  facts(pane, [["厂商", data.vendor], ["公告日期", data.published_on ?? "未公布"],
               ["生效日期", data.effective_at || data.effective_on], ["事件 ID", row.id],
               ["计划停用", data.scheduled_retirement_on], ["模型", data.model_ids?.join("、")]]);
  sourceLink(pane, row.source_url);
  pane.append(node("h3", "已关联的采集证据"));
  if (!result.evidence.length) {
    pane.append(node("p", "当前数据库尚无已关联的采集条目。", "empty"));
    return;
  }
  const list = node("ul", undefined, "evidence-list");
  for (const evidence of result.evidence) {
    const li = node("li");
    sourceLink(li, evidence.source_url, evidence.title);
    li.append(node("p", "发布 " + (evidence.published_on || "未知") + " · 核对 " + evidence.reviewed_on));
    list.append(li);
  }
  pane.append(list);
}

function reviewDetails(row) {
  const pane = $("detail");
  pane.replaceChildren(node("div", label(row.status), "tag" + (row.status === "needs_review" ? " pending" : "")),
                       node("h2", row.title));
  if (row.excerpt) pane.append(node("p", row.excerpt));
  facts(pane, [["来源", label(row.source_id)], ["发布日期", row.published_on ?? "未公布"],
    ["审核说明", label(row.reason)], ["审核操作", row.action && label(row.action)],
    ["理由", row.review_note], ["复核日期", row.reviewed_on], ["发布事件", row.release_event_id]]);
  sourceLink(pane, row.source_url, isSocialLead(row) ? "打开 X 原帖" : "打开官方来源");
  if (row.status === "needs_review" && state.summary?.review_enabled) addReviewForm(pane, row);
}

function isSocialLead(row) {
  return row.source_url.startsWith("https://x.com/");
}

function addReviewForm(pane, row) {
  const form = node("form", undefined, "review-form");
  const action = node("select");
  const actions = isSocialLead(row) ? ["link", "exclude"] : ["link", "create", "exclude"];
  for (const value of actions) {
    const option = node("option", label(value));
    option.value = value;
    action.append(option);
  }
  const input = (caption, element, parent = form) => {
    const wrapper = node("label", caption);
    wrapper.append(element);
    parent.append(wrapper);
    return element;
  };
  input("审核操作", action);
  const target = input("已有事件 ID", node("input"));
  target.maxLength = 160;
  const newFields = node("fieldset");
  newFields.append(node("legend", "新增事件资料"));
  const title = input("事件标题", node("input"), newFields);
  title.value = row.title;
  title.maxLength = 240;
  title.required = true;
  const summary = input("事件摘要", node("textarea"), newFields);
  summary.maxLength = 1600;
  summary.required = true;
  const type = input("事件类型", node("select"), newFields);
  for (const value of ["model_release", "model_update", "api_availability", "api_update",
    "feature_update", "product_release", "model_deprecation", "weights_available",
    "platform_listing", "price_change"]) {
    const option = node("option", label(value));
    option.value = value;
    type.append(option);
  }
  const models = input("模型 ID（可选，逗号分隔）", node("input"), newFields);
  form.append(newFields);
  const reason = input("审核理由", node("textarea"));
  reason.required = true;
  reason.maxLength = 500;
  const result = node("p");
  result.setAttribute("role", "status");
  const save = node("button", "保存审核结果", "action");
  save.type = "submit";
  form.append(save, result);
  function updateFields() {
    target.parentElement.hidden = action.value !== "link";
    target.required = action.value === "link";
    newFields.hidden = action.value !== "create";
    newFields.disabled = newFields.hidden;
  }
  updateFields();
  action.addEventListener("change", updateFields);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const payload = {action: action.value, reason: reason.value, evidence_sha256: row.evidence_sha256};
    if (action.value === "link") payload.release_event_id = target.value.trim();
    if (action.value === "create") {
      payload.event = {title: title.value, summary: summary.value, event_type: type.value,
                       model_ids: models.value.split(/[,，]/).map(id => id.trim()).filter(Boolean)};
    }
    save.disabled = true;
    try {
      await requestJSON("review/" + encodeURIComponent(row.source_entry_id), null, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      });
      await refreshSummary();
      if (form.isConnected) {
        state.page = 1;
        loadList();
      }
    } catch (error) {
      result.textContent = error.message;
      save.disabled = false;
    }
  });
  pane.append(form);
}

function referenceDetails(row) {
  const pane = $("detail");
  const d = row.data;
  pane.replaceChildren(node("div", label(row.kind), "tag"), node("h2", describe(row).title));
  if (row.kind === "benchmark_result") {
    const formatScore = (value) => typeof value === "number"
      ? value.toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + (d.score_unit === "percent" ? "%" : "")
      : null;
    const interval = d.score_lower != null && d.score_upper != null
      ? formatScore(d.score_lower) + "–" + formatScore(d.score_upper) : null;
    facts(pane, [["评测", d.benchmark], ["原始分", formatScore(d.score)], ["区间", interval],
      ["推理档位", d.effort ?? "未标注"], ["Agent 工具", d.harness],
      ["评测日期", d.evaluated_on], ["核对日期", row.observed_at], ["投票", d.votes],
      ["评测名次", d.rank]]);
    if (d.notes) pane.append(node("p", d.notes, "empty"));
  } else if (row.kind === "api_price") {
    const c = d.conditions || {};
    facts(pane, [["计费单位", label(d.price_unit)], ["计费档", label(c.tier ?? "")],
      ["开始生效", c.effective_from], ["截止日期", c.effective_through],
      ["部署地区", c.deployment], ["该计费档输入上限", c.max_input_tokens], ["峰值时段", c.peak],
      ["可用范围", c.eligibility], ["缓存存储", c.cache_storage], ["来源标注核价日", c.source_checked_on],
      ...Object.entries(d.meter || {}).map(([key, value]) => [label(key), money(value, d.currency)])]);
  } else if (row.kind === "subscription") {
    const c = d.conditions || {};
    const quota = d.quota || {};
    facts(pane, [["提供方", d.provider], ["账单价格", money(d.price, d.currency)],
      ["年付折算月价", c.quoted_monthly_equivalent === undefined ? null : money(c.quoted_monthly_equivalent, d.currency)],
      ["计费周期", label(d.billing_period)], ["地区", c.region], ["范围", c.scope],
      ...Object.entries(quota).filter(([key]) => key !== "unit")
        .map(([key, value]) => [label(key), String(value) + " " + label(quota.unit ?? "")])]);
  } else {
    facts(pane, [["设置", d.setting], ["可选档位", d.efforts?.join("、") ?? "按模型核对"], ["使用条件", d.conditions]]);
  }
  if (row.kind !== "benchmark_result") facts(pane, [["核对日期", row.observed_at]]);
  sourceLink(pane, row.source_url);
}

async function selectRecord(row, button, version) {
  const detailVersion = ++state.detailVersion;
  for (const candidate of $("record-list").querySelectorAll("button")) {
    candidate.setAttribute("aria-pressed", String(candidate === button));
  }
  if (state.view === "review") return reviewDetails(row);
  if (state.view === "reference") return referenceDetails(row);
  $("detail").replaceChildren(node("p", "正在读取事件详情…", "empty"));
  try {
    const result = await requestJSON("releases/" + encodeURIComponent(row.id));
    if (version === state.version && detailVersion === state.detailVersion) releaseDetails(result);
  } catch (error) {
    if (version === state.version && detailVersion === state.detailVersion) {
      $("detail").replaceChildren(node("p", error.message, "empty"));
    }
  }
}

function options(name, title, entries, defaultValue = "") {
  const select = $("filter-" + name);
  $("filter-" + name + "-wrap").hidden = !entries;
  $("filter-" + name + "-label").textContent = title;
  select.replaceChildren();
  if (!entries) return;
  for (const [value, display] of entries) {
    const option = node("option", display);
    option.value = value;
    select.append(option);
  }
  select.value = defaultValue;
}

function configureFilters() {
  if (state.view === "releases") {
    const data = state.summary || { vendors: [], event_types: [] };
    options("a", "厂商", [["", "全部厂商"], ...data.vendors.map(v => [v, v])]);
    options("b", "类型", [["", "全部类型"], ...data.event_types.map(t => [t, label(t)])]);
  } else if (state.view === "review") {
    options("a", "审核状态", [["", "全部状态"], ["needs_review", "待审核"],
      ["linked", "已关联"], ["excluded", "已排除"]], "needs_review");
    options("b", "", null);
  } else {
    options("a", "参考数据", [["", "全部类型"], ...["benchmark_result", "api_price", "subscription", "agent_config"]
      .map(kind => [kind, label(kind)])]);
    options("b", "", null);
  }
}

async function loadList() {
  const version = ++state.version;
  const view = state.view;
  const list = $("record-list");
  $("result-count").textContent = "正在读取记录…";
  $("pagination").hidden = true;
  list.replaceChildren();
  $("detail").replaceChildren(node("p", "选择一条记录查看详情。", "empty"));
  const params = new URLSearchParams({ page: state.page, per_page: pageSize, q: $("search").value });
  const filter = $("filter-a").value;
  if (view === "releases") {
    params.set("vendor", filter);
    params.set("event_type", $("filter-b").value);
  } else {
    params.set(view === "review" ? "status" : "kind", filter);
  }
  try {
    const result = await requestJSON(view, params);
    if (version !== state.version) return;
    $("result-count").textContent = "共 " + result.total + " 条记录";
    if (result.items.length === 0) {
      list.append(node("li", "没有符合条件的记录。", "empty"));
      return;
    }
    let firstButton;
    for (const row of result.items) {
      const { title, meta, kind } = describe(row);
      const entry = node("li");
      const button = node("button");
      button.type = "button";
      button.setAttribute("aria-pressed", "false");
      const info = node("span", undefined, "row-meta");
      for (const text of meta.filter(Boolean)) info.append(node("span", text));
      info.append(node("span", label(kind), "tag" + (kind === "needs_review" ? " pending" : "")));
      button.append(node("span", title, "row-title"), info);
      button.addEventListener("click", () => {
        selectRecord(row, button, version);
        if (matchMedia("(max-width: 62rem)").matches) $("detail").scrollIntoView({ block: "nearest" });
      });
      entry.append(button);
      list.append(entry);
      firstButton ||= button;
    }
    const pages = Math.ceil(result.total / result.per_page);
    $("pagination").hidden = pages < 2;
    $("previous").disabled = state.page === 1;
    $("next").disabled = state.page >= pages;
    $("page-status").textContent = "第 " + state.page + " / " + pages + " 页";
    selectRecord(result.items[0], firstButton, version);
  } catch (error) {
    if (version !== state.version) return;
    $("result-count").textContent = "暂时无法读取记录";
    list.append(node("li", error.message, "empty"));
  }
}

for (const tab of views) {
  tab.addEventListener("click", () => {
    state.view = tab.dataset.view;
    state.page = 1;
    $("search").value = "";
    for (const other of views) other.setAttribute("aria-pressed", String(other === tab));
    configureFilters();
    loadList();
  });
}
$("filters").addEventListener("submit", (event) => { event.preventDefault(); state.page = 1; loadList(); });
$("previous").addEventListener("click", () => { state.page -= 1; loadList(); });
$("next").addEventListener("click", () => { state.page += 1; loadList(); });

configureFilters();
async function refreshSummary() {
  try {
    state.summary = await requestJSON("summary");
    $("count-releases").textContent = state.summary.releases;
    $("count-linked").textContent = state.summary.review.linked;
    $("count-review").textContent = state.summary.review.needs_review;
    if (state.summary.review_enabled) $("environment").textContent = "本地审核";
  } catch (error) {
    $("count-releases").title = error.message;
  }
}
await refreshSummary();
if (state.view === "releases") configureFilters();
loadList();
