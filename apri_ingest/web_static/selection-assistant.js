const chat = document.querySelector("#chat");
const input = document.querySelector("#message");
const form = document.querySelector("#chat-form");
const send = document.querySelector("#send");
const reset = document.querySelector("#reset");
const date = document.querySelector("#as-of");
const progress = document.querySelector("#progress");
const cards = document.querySelector("#cards");
const notes = document.querySelector("#notes");
const empty = document.querySelector("#empty");
const priceDate = document.querySelector("#result-date");
const reasons = {
  weights_filter: "不符合权重开放要求",
  missing_comparable_quote: "缺少可比的官方报价",
  missing_verified_context: "缺少满足要求的已核验上下文窗口",
  over_budget: "超出月预算",
  missing_scenario_evidence: "缺少该场景的可比评测"
};
let state = null;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function addMessage(kind, text, questions = []) {
  const entry = element("article", undefined, kind);
  entry.setAttribute("aria-label", kind === "user" ? "你" : "选型助手");
  entry.append(element("p", text));
  if (questions.length) {
    const list = element("ul");
    for (const question of questions) list.append(element("li", question.text));
    entry.append(list);
  }
  chat.append(entry);
  chat.scrollTop = chat.scrollHeight;
}

function appendLink(node, url, label) {
  if (typeof url !== "string") return;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:") return;
    const link = element("a", label);
    link.href = parsed.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    node.append(" ", link);
  } catch {
    // Upstream rows may lack a valid link.
  }
}

function render(result) {
  cards.replaceChildren();
  notes.replaceChildren();
  priceDate.textContent = result.as_of;
  empty.hidden = result.items.length > 0;
  empty.textContent = result.status === "clarification_needed" ? "补齐选型条件后查看候选。"
    : "当前条件下无可展示的候选。";
  for (const model of result.items) {
    const item = element("article", undefined, "card");
    item.append(element("h3", model.model_name));
    const price = model.monthly_cost;
    const displayAmount = price.amount.toLocaleString("zh-CN", {maximumFractionDigits: 8});
    item.append(element("p", `${displayAmount} ${price.currency} / 月`, "cost"));
    if (model.quality_score !== null) {
      item.append(element("p", `样本内场景分 ${model.quality_score.toFixed(1)} / 100 · 评测档位 ${model.tested_effort}`, "muted"));
    }
    const details = element("details");
    details.append(element("summary", "查看评测和报价证据"));
    const list = element("ul");
    const rate = element("li", `官方报价 · ${price.provider_model} · ${price.original_tier}`);
    appendLink(rate, price.evidence.source_url, "核对价格");
    list.append(rate);
    for (const axis of model.benchmark_evidence) {
      for (const benchmark of axis.benchmarks) {
        const source = element("li", `${benchmark.benchmark} · 原始分 ${benchmark.raw_score} · 比较组 ${benchmark.population} 个型号`);
        appendLink(source, benchmark.evidence.source_url, "核对评测");
        list.append(source);
      }
    }
    details.append(list);
    item.append(details);
    cards.append(item);
  }
  for (const [model, reason] of Object.entries(result.unavailable)) {
    notes.append(element("li", `${model}：${reasons[reason] || reason}`));
  }
  for (const warning of result.warnings) notes.append(element("li", warning.text));
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = input.value.trim();
  if (!message || send.disabled) return;
  send.disabled = reset.disabled = true;
  progress.textContent = "正在理解需求并核对数据…";
  input.value = "";
  addMessage("user", message);
  try {
    const payload = {message, state};
    if (date.value) payload.as_of = date.value;
    const response = await fetch("/api/v1/intelligence/assistant", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "请求未成功");
    state = result.state;
    addMessage("assistant", result.answer, result.questions);
    render(result);
  } catch (error) {
    addMessage("assistant", error.message || "请求失败，请稍后再试。");
    input.value = message;
  } finally {
    send.disabled = reset.disabled = false;
    progress.textContent = "";
    input.focus();
  }
});

document.querySelectorAll("[data-example]").forEach((button) => button.addEventListener("click", () => {
  input.value = button.dataset.example;
  input.focus();
}));
reset.addEventListener("click", () => {
  state = null;
  chat.replaceChildren(element("p", "你打算用模型做什么？有预算的话，可以一起告诉我。", "greeting"));
  render({status: "clarification_needed", as_of: "", items: [], warnings: [], unavailable: {}});
  input.value = "";
  input.focus();
});
