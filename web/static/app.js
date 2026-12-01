/* LifeGraph UI — plain JavaScript, no external dependencies. */
(() => {
  "use strict";

  const $ = (selector) => document.querySelector(selector);
  const DEFAULT_LIMIT = 50;
  const state = {
    config: null,
    start: "",
    end: "",
    sources: new Set(),
    type: "",
    q: "",
    offset: 0,
    limit: DEFAULT_LIMIT,
    total: 0,
    events: [],
    sync: null,
    granularity: "week",
  };
  let loadToken = 0;

  // -- helpers ---------------------------------------------------
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  async function api(path, options) {
    const response = await fetch(path, options);
    if (!response.ok) {
      let detail = `${response.status} ${response.statusText}`;
      try {
        const body = await response.json();
        if (body && body.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      } catch (_) { /* keep status text */ }
      throw new Error(detail);
    }
    return response.json();
  }

  const jstDate = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tokyo", year: "numeric", month: "2-digit", day: "2-digit",
  });
  const jstTime = new Intl.DateTimeFormat("ja-JP", {
    timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hour12: false,
  });
  const jstDateTime = new Intl.DateTimeFormat("ja-JP", {
    timeZone: "Asia/Tokyo", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false,
  });

  function todayJst() { return jstDate.format(new Date()); }

  function shiftDay(day, delta) {
    const date = new Date(`${day}T00:00:00Z`);
    date.setUTCDate(date.getUTCDate() + delta);
    return date.toISOString().slice(0, 10);
  }

  function formatDay(day) {
    if (!day) return "";
    const date = new Date(`${day}T00:00:00Z`);
    const weekday = new Intl.DateTimeFormat("ja-JP", { timeZone: "UTC", weekday: "short" }).format(date);
    return `${date.getUTCFullYear()}年${date.getUTCMonth() + 1}月${date.getUTCDate()}日 (${weekday})`;
  }

  function formatDateTime(iso) {
    if (!iso) return "—";
    const parsed = new Date(iso);
    if (Number.isNaN(parsed.getTime())) return iso;
    return jstDateTime.format(parsed);
  }

  function timeLabel(event) {
    if (!event.occurred_at) return "終日";
    const parsed = new Date(event.occurred_at);
    if (Number.isNaN(parsed.getTime())) return "終日";
    return jstTime.format(parsed);
  }

  function sourceLabel(source) {
    const found = (state.config?.sources || []).find((item) => item.id === source);
    return found ? found.label : source;
  }

  function typeLabel(type) {
    const found = (state.config?.eventTypes || []).find((item) => item.id === type);
    return found ? found.label : type;
  }

  function statusLabel(status) {
    return { ok: "成功", partial: "一部成功", failed: "失敗", skipped: "未設定", never: "未実行", running: "実行中" }[status] || status;
  }

  function showToast(message, isError = false) {
    const toast = $("#toast");
    toast.textContent = message;
    toast.classList.toggle("error", Boolean(isError));
    toast.classList.remove("hidden");
    window.clearTimeout(showToast.timer);
    showToast.timer = window.setTimeout(() => toast.classList.add("hidden"), 6000);
  }

  // -- filters ---------------------------------------------------
  function renderSourceChips(sources) {
    const container = $("#source-filters");
    container.replaceChildren();
    for (const source of sources) {
      const chip = el("button", "source-chip");
      chip.type = "button";
      chip.dataset.source = source.id;
      chip.setAttribute("aria-pressed", String(state.sources.has(source.id)));
      chip.append(el("span", "dot"), el("span", "", source.label));
      chip.addEventListener("click", () => {
        if (state.sources.has(source.id)) state.sources.delete(source.id);
        else state.sources.add(source.id);
        chip.setAttribute("aria-pressed", String(state.sources.has(source.id)));
        loadAll(true);
      });
      container.append(chip);
    }
  }

  function renderTypeOptions(eventTypes) {
    const select = $("#type");
    for (const item of eventTypes) {
      const option = el("option", "", item.label);
      option.value = item.id;
      select.append(option);
    }
  }

  function appendSources(params) {
    if (state.sources.size === 0) params.append("source", "__none__");
    else for (const source of state.sources) params.append("source", source);
    return params;
  }

  function buildParams() {
    const params = new URLSearchParams();
    if (state.start) params.set("start", state.start);
    if (state.end) params.set("end", state.end);
    appendSources(params);
    if (state.type) params.set("type", state.type);
    if (state.q) params.set("q", state.q);
    return params;
  }

  function rangeParams() {
    const params = new URLSearchParams();
    if (state.start) params.set("start", state.start);
    if (state.end) params.set("end", state.end);
    appendSources(params);
    return params;
  }

  // -- loading ---------------------------------------------------
  async function loadAll(reset) {
    const token = ++loadToken;
    if (reset) {
      state.offset = 0;
      state.events = [];
    }
    const params = buildParams();
    params.set("limit", state.limit);
    params.set("offset", state.offset);
    try {
      const [events, calendar, summary, aggregates] = await Promise.all([
        api(`/api/events?${params.toString()}`),
        api(`/api/calendar?${rangeParams().toString()}`),
        api(`/api/summary?${rangeParams().toString()}`),
        api(`/api/aggregates?${rangeParams().toString()}&granularity=${state.granularity}`),
      ]);
      if (token !== loadToken) return;
      state.start = events.start;
      state.end = events.end;
      state.total = events.total;
      state.events = reset ? events.items : state.events.concat(events.items);
      if (!$("#start").value) $("#start").value = state.start;
      if (!$("#end").value) $("#end").value = state.end;
      renderSummary(summary);
      renderHeatmap(calendar.days);
      renderAggregates(aggregates.buckets);
      renderTimeline();
    } catch (error) {
      if (token !== loadToken) return;
      renderTimelineError(error.message);
    }
  }

  async function refreshSync() {
    try {
      state.sync = await api("/api/sync/status");
      renderSyncStatus(state.sync);
    } catch (error) {
      showToast(`同期状態を取得できません: ${error.message}`, true);
    }
  }

  // -- rendering -------------------------------------------------
  function renderSummary(summary) {
    const container = $("#summary-cards");
    container.replaceChildren();
    const bySource = summary.by_source || {};
    const garmin = summary.garmin_metrics || {};

    const cards = [
      { label: "イベント", value: summary.total_events ?? 0, sub: `${summary.active_days ?? 0} 日分` },
      { label: "Garmin 平均睡眠", value: garmin.avg_sleep_hours != null ? `${garmin.avg_sleep_hours} h` : "—", sub: `${garmin.days_with_sleep || 0} 日分`, source: "garmin" },
      { label: "Garmin 平均歩数", value: garmin.avg_steps != null ? Math.round(garmin.avg_steps).toLocaleString("ja-JP") : "—", sub: `${garmin.days_with_steps || 0} 日分`, source: "garmin" },
      { label: "AI会話の要約", value: bySource.ai_context || 0, sub: "件", source: "ai_context" },
      { label: "GitHub", value: bySource.github || 0, sub: "コミット・Issue・PR", source: "github" },
    ];

    for (const card of cards) {
      const node = el(card.source ? "button" : "div", "stat-card");
      if (card.source) node.type = "button";
      node.append(el("div", "label", card.label), el("div", "value", card.value), el("div", "sub", card.sub));
      if (card.source) {
        node.addEventListener("click", () => {
          state.sources = new Set([card.source]);
          renderSourceChips(state.config.sources);
          loadAll(true);
        });
      }
      container.append(node);
    }
  }

  function renderHeatmap(days) {
    const container = $("#heatmap");
    container.replaceChildren();
    if (!days || days.length === 0) {
      container.append(el("p", "hint", "表示できる日がありません。"));
      return;
    }
    const max = Math.max(1, ...days.map((day) => day.count));
    const grid = el("div", "heatmap-grid");
    for (const label of ["月", "火", "水", "木", "金", "土", "日"]) {
      grid.append(el("span", "weekday", label));
    }
    const first = new Date(`${days[0].day}T00:00:00Z`);
    const offset = (first.getUTCDay() + 6) % 7;
    for (let index = 0; index < offset; index += 1) {
      const blank = el("span", "day-cell");
      blank.style.visibility = "hidden";
      grid.append(blank);
    }
    for (const entry of days) {
      const cell = el("button", "day-cell");
      cell.type = "button";
      const level = entry.count === 0 ? 0 : Math.min(4, Math.max(1, Math.ceil((entry.count / max) * 4)));
      if (level) cell.classList.add(`level-${level}`);
      cell.title = `${entry.day}: ${entry.count}件`;
      cell.setAttribute("aria-label", `${entry.day} ${entry.count}件`);
      cell.addEventListener("click", () => {
        state.start = entry.day;
        state.end = entry.day;
        $("#start").value = state.start;
        $("#end").value = state.end;
        loadAll(true);
      });
      grid.append(cell);
    }
    container.append(grid);
  }

  function renderAggregates(buckets) {
    const container = $("#aggregates");
    container.replaceChildren();
    if (!buckets || buckets.length === 0) {
      container.append(el("p", "hint", "この期間に集計できるイベントはありません。"));
      return;
    }
    const table = el("table", "aggregate-table");
    const thead = el("thead");
    const headRow = el("tr");
    for (const [index, label] of ["期間", "イベント", "内訳"].entries()) {
      headRow.append(el("th", index === 1 ? "num" : "", label));
    }
    thead.append(headRow);
    const tbody = el("tbody");
    for (const bucket of buckets) {
      const row = el("tr");
      const label = state.granularity === "week"
        ? `${bucket.bucket}（${bucket.start.slice(5).replace("-", "/")}〜${bucket.end.slice(5).replace("-", "/")}）`
        : bucket.bucket;
      row.append(el("td", "", label), el("td", "num", bucket.count));
      const parts = Object.entries(bucket.by_source || {})
        .map(([source, count]) => `${sourceLabel(source)} ${count}`);
      row.append(el("td", "", parts.join(" / ") || "—"));
      tbody.append(row);
    }
    table.append(thead, tbody);
    container.append(table);
  }

  function renderTimeline() {
    const container = $("#timeline");
    const meta = $("#timeline-meta");
    const more = $("#more");
    container.replaceChildren();

    meta.textContent = state.total === 0
      ? "条件に合うイベントはありません"
      : `${state.total} 件中 ${state.events.length} 件を表示（${formatDay(state.start)} 〜 ${formatDay(state.end)}）`;

    if (state.events.length === 0) {
      const empty = el("div", "empty");
      empty.append(el("strong", "", "まだイベントがありません"));
      empty.append(el("span", "", "「今すぐ同期」を実行するか、Garmin Drive フォルダ・AI-Context・GitHub の設定を確認してください。"));
      container.append(empty);
      more.classList.add("hidden");
      return;
    }

    const groups = new Map();
    for (const event of state.events) {
      if (!groups.has(event.day)) groups.set(event.day, []);
      groups.get(event.day).push(event);
    }

    for (const [day, events] of groups) {
      const group = el("div", "day-group");
      const heading = el("div", "day-heading");
      heading.append(el("h3", "", formatDay(day)), el("span", "count", `${events.length} 件`));
      group.append(heading);

      const list = el("div", "events");
      for (const event of events) {
        const button = el("button", "event");
        button.type = "button";
        button.append(el("span", "event-time", timeLabel(event)));

        const main = el("span", "event-main");
        const top = el("span", "event-top");
        const badge = el("span", "badge", sourceLabel(event.source));
        badge.dataset.source = event.source;
        top.append(badge, el("span", "type-label", typeLabel(event.event_type)), el("span", "event-title", event.title));
        main.append(top);
        if (event.summary) main.append(el("span", "event-summary", event.summary));
        button.append(main);
        button.addEventListener("click", () => openDetail(event.id));
        list.append(button);
      }
      group.append(list);
      container.append(group);
    }

    more.classList.toggle("hidden", state.events.length >= state.total);
  }

  function renderTimelineError(message) {
    const container = $("#timeline");
    container.replaceChildren();
    const empty = el("div", "empty");
    empty.append(el("strong", "", "読み込みに失敗しました"));
    empty.append(el("span", "", message));
    container.append(empty);
  }

  function renderSyncStatus(data) {
    const container = $("#sync-sources");
    container.replaceChildren();
    const rows = new Map((data.sources || []).map((row) => [row.source, row]));
    const latest = (data.sources || []).map((row) => row.last_success_at).filter(Boolean).sort().pop();

    $("#sync-updated").textContent = latest ? `最終成功: ${formatDateTime(latest)}` : "まだ同期していません";
    $("#sync-status").textContent = latest ? `最終同期 ${formatDateTime(latest)}` : "未同期";

    for (const source of state.config?.sources || []) {
      const row = rows.get(source.id) || { status: "never" };
      const node = el("div", "sync-source");
      node.append(el("span", "name", source.label));
      const pill = el("span", `status-pill status-${row.status || "never"}`, statusLabel(row.status || "never"));
      node.append(pill);
      let detail;
      if (row.last_error) detail = row.last_error;
      else if (row.status === "skipped") detail = row.last_error || "認証情報が未設定のためスキップされています";
      else if (row.last_success_at) detail = `最終成功 ${formatDateTime(row.last_success_at)} / 取得位置 ${row.cursor || "—"}`;
      else detail = "まだ同期していません";
      node.append(el("span", "sync-detail", detail));
      container.append(node);
    }

    const runs = $("#sync-runs");
    runs.replaceChildren();
    for (const run of (data.runs || []).slice(0, 10)) {
      const line = el("div");
      line.append(
        el("span", "", `${formatDateTime(run.started_at)}`),
        el("span", "", statusLabel(run.status)),
        el("span", "", `${run.source}: 取得 ${run.items_seen} / 更新 ${run.items_written}${run.error ? ` / ${run.error}` : ""}`),
      );
      runs.append(line);
    }
  }

  // -- detail ----------------------------------------------------
  async function openDetail(id) {
    try {
      const event = await api(`/api/events/${id}`);
      const body = $("#modal-body");
      body.replaceChildren();
      body.classList.add("detail");

      const header = el("div", "event-top");
      const badge = el("span", "badge", sourceLabel(event.source));
      badge.dataset.source = event.source;
      header.append(badge, el("span", "type-label", typeLabel(event.event_type)));
      body.append(header);
      body.append(el("h2", "", event.title));
      if (event.summary) body.append(el("p", "hint", event.summary));

      const list = el("dl", "detail-meta");
      const rows = [
        ["日付", formatDay(event.day)],
        ["時刻", event.time_known ? formatDateTime(event.occurred_at) : "時刻不明（日単位の記録）"],
        ["ソース", `${sourceLabel(event.source)} (${event.source})`],
        ["種別", `${typeLabel(event.event_type)} (${event.event_type})`],
        ["外部ID", event.external_id],
      ];
      if (event.source_ref) rows.push(["参照元", event.source_ref]);
      for (const [key, value] of rows) {
        list.append(el("dt", "", key));
        const dd = el("dd");
        if (key === "参照元" && /^https?:\/\//.test(event.source_ref)) {
          const link = el("a", "", event.source_ref);
          link.href = event.source_ref;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          dd.append(link);
        } else {
          dd.textContent = value;
        }
        list.append(dd);
      }
      body.append(list);

      body.append(el("h3", "", "メタデータ"));
      const pre = el("pre", "", JSON.stringify(event.metadata, null, 2));
      body.append(pre);

      $("#modal").classList.remove("hidden");
    } catch (error) {
      showToast(`詳細を取得できません: ${error.message}`, true);
    }
  }

  async function openReport(kind) {
    const params = new URLSearchParams();
    const base = state.end || todayJst();
    if (kind === "daily") params.set("date", base);
    else params.set("month", base.slice(0, 7));
    appendSources(params);
    try {
      const report = await api(`/api/report?${params.toString()}`);
      const body = $("#modal-body");
      body.replaceChildren();
      body.classList.remove("detail");
      body.append(el("h2", "", kind === "daily" ? "日報" : "月報"));
      body.append(el("p", "hint", `${report.period} のローカル記録から生成しました。外部送信はしていません。`));
      body.append(el("pre", "report", report.markdown));
      const copy = el("button", "primary", "Markdownをコピー");
      copy.type = "button";
      copy.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(report.markdown);
          showToast("Markdownをコピーしました");
        } catch (_) {
          showToast("クリップボードにコピーできませんでした", true);
        }
      });
      body.append(copy);
      $("#modal").classList.remove("hidden");
    } catch (error) {
      showToast(`レポートを生成できません: ${error.message}`, true);
    }
  }

  function closeModal() {
    $("#modal").classList.add("hidden");
  }

  // -- events ----------------------------------------------------
  function bindEvents() {
    $("#start").addEventListener("change", () => {
      state.start = $("#start").value;
      loadAll(true);
    });
    $("#end").addEventListener("change", () => {
      state.end = $("#end").value;
      loadAll(true);
    });
    $("#type").addEventListener("change", () => {
      state.type = $("#type").value;
      loadAll(true);
    });
    $("#granularity").addEventListener("change", () => {
      state.granularity = $("#granularity").value;
      loadAll(true);
    });

    let searchTimer = null;
    $("#q").addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        state.q = $("#q").value.trim();
        loadAll(true);
      }, 300);
    });

    $("#more").addEventListener("click", () => {
      state.offset += state.limit;
      loadAll(false);
    });

    $("#sync-button").addEventListener("click", runSync);
    $("#daily-report").addEventListener("click", () => openReport("daily"));
    $("#monthly-report").addEventListener("click", () => openReport("monthly"));
    $("#modal-close").addEventListener("click", closeModal);
    $("#modal").addEventListener("click", (event) => {
      if (event.target === $("#modal")) closeModal();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeModal();
    });
  }

  async function runSync() {
    const button = $("#sync-button");
    const original = button.textContent;
    button.disabled = true;
    button.textContent = "同期中…";
    try {
      const payload = {};
      if (state.sources.size) payload.sources = [...state.sources];
      if (state.start) payload.since = state.start;
      if (state.end) payload.until = state.end;
      const report = await api("/api/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const written = (report.sources || []).reduce((sum, item) => sum + item.written, 0);
      const problems = (report.sources || []).filter((item) => item.status === "failed" || item.status === "partial");
      showToast(`同期${statusLabel(report.status)}: ${written} 件を更新`, problems.length > 0);
      await refreshSync();
      await loadAll(true);
    } catch (error) {
      showToast(`同期に失敗しました: ${error.message}`, true);
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  // -- init ------------------------------------------------------
  async function init() {
    bindEvents();
    const today = todayJst();
    state.start = shiftDay(today, -30);
    state.end = today;
    $("#start").value = state.start;
    $("#end").value = state.end;

    try {
      state.config = await api("/api/config");
      for (const source of state.config.sources) state.sources.add(source.id);
      renderSourceChips(state.config.sources);
      renderTypeOptions(state.config.eventTypes);
    } catch (error) {
      showToast(`設定を取得できません: ${error.message}`, true);
    }
    await Promise.all([loadAll(true), refreshSync()]);
  }

  init();
})();
