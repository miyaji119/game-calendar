"use strict";

const $ = (id) => document.getElementById(id);
const GAME_NAMES = { genshin: "原神", hsr: "崩坏：星穹铁道", zzz: "绝区零", hi3: "崩坏3", tot: "未定事件簿", xbyd: "星布谷地" };
const GAME_MARKS = { genshin: "原", hsr: "星", zzz: "绝", hi3: "崩", tot: "未", xbyd: "谷" };
const GAME_ICON_IDS = new Set(["genshin", "hsr", "zzz", "hi3", "tot", "xbyd"]);
const TYPE_NAMES = { event: "限时活动", banner: "卡池 / 祈愿", login: "登录 / 签到", challenge: "挑战 / 关卡",
  livestream: "直播 / 前瞻", giveaway: "抽奖 / 福利", contest: "创作 / 征集 / 赛事", version: "版本 / 维护" };
const SCOPE_NAMES = { in_game: "游戏内", social: "社媒 / 社区", web: "网页活动", offline: "线下活动", unknown: "未分类" };
const STATUS_NAMES = { all: "全部状态", ongoing: "进行中", upcoming: "即将开始", ended: "已结束", ending_soon: "48 小时内截止" };
const state = { events: [], games: new Set(Object.keys(GAME_NAMES)), types: new Set(), typeInitialized: false,
  scopes: new Set(Object.keys(SCOPE_NAMES)),
  month: null, today: "", available: false, fresh: false, demo: false, publicBase: "", loaded: false, loading: true, limit: 50,
  status: "all", completion: "all", completed: new Set(), calendarFocus: "", gameMeta: [], sources: [], readFailed: false };
let correctionReturnFocus = null;
let continuationTimer, continuationAt = 0;
const timeCache = new WeakMap();

function chinaDay(value) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(value));
}
function dayAt(value) { return Date.parse(value + "T00:00:00+08:00"); }
function times(event) {
  if (!timeCache.has(event)) timeCache.set(event, { start: event.all_day ? dayAt(event.start) : Date.parse(event.start), end: event.all_day ? dayAt(event.end) : Date.parse(event.end) });
  return timeCache.get(event);
}
function startAt(event) { return times(event).start; }
function endAt(event) { return times(event).end; }
function overlaps(event, lower, upper) { return startAt(event) < upper && endAt(event) > lower; }
function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}
function setText(id, value) {
  const element = $(id);
  if (element.textContent !== value) element.textContent = value;
}
function setValue(id, value) {
  const element = $(id);
  if (element.value !== value) element.value = value;
}
function updateLoadProgress(sources = state.sources) {
  const active = state.loading || sources.some((source) => ["collecting", "cooldown", "retry_wait"].includes(source.report?.state));
  $("load-progress").hidden = !active;
  $("load-feedback").hidden = !active;
}
function gameClass(game) { return Object.hasOwn(GAME_NAMES, game) ? game : "other"; }
function gameLogo(game, name = GAME_NAMES[game] || "游戏") {
  const logo = node("span", "game-logo");
  // The adjacent game name is the accessible label; the image is decorative.
  logo.setAttribute("aria-hidden", "true");
  logo.append(node("span", "game-logo-fallback", GAME_MARKS[game] || [...name][0] || "游"));
  if (GAME_ICON_IDS.has(game)) {
    const image = node("img");
    image.src = `/game-icons/${game}.jpg`;
    image.alt = "";
    image.width = 40; image.height = 40;
    image.decoding = "async";
    image.addEventListener("error", () => image.remove(), { once: true });
    logo.append(image);
  }
  return logo;
}
function renderLegend(games) {
  const legend = $("calendar-legend");
  legend.replaceChildren();
  for (const game of games) {
    const item = node("span", `legend-item ${gameClass(game.id)}`);
    item.append(gameLogo(game.id, game.name), node("span", "", game.name));
    legend.append(item);
  }
  legend.append(node("span", "calendar-help", "点选日期查看当日活动，再点一次取消。键盘可用方向键移动。"));
}
function firstFilters() {
  const query = $("search").value.trim().toLocaleLowerCase();
  const now = Date.now();
  return state.events.filter((event) => state.games.has(event.game) && state.types.has(event.category) && state.scopes.has(event.scope || "unknown") &&
    matchesStatus(event, now) &&
    (state.completion === "all" || (state.completion === "done") === state.completed.has(event.uid)) &&
    (!query || `${event.title} ${event.description} ${event.game_name}`.toLocaleLowerCase().includes(query)));
}
function dateError() {
  const invalid = $("date-from").value && $("date-to").value && $("date-from").value > $("date-to").value;
  $("filter-error").hidden = !invalid;
  $("filter-error").textContent = invalid ? "开始日期不能晚于结束日期。请调整日期后再导出。" : "";
  $("date-to").setAttribute("aria-invalid", String(Boolean(invalid)));
  $("date-from").setAttribute("aria-invalid", String(Boolean(invalid)));
  return invalid;
}
function visibleEvents() {
  if (dateError()) return [];
  const lower = $("date-from").value ? dayAt($("date-from").value) : -Infinity;
  const upper = $("date-to").value ? dayAt($("date-to").value) + 86400000 : Infinity;
  const now = Date.now();
  return firstFilters().filter((event) => overlaps(event, lower, upper));
}
function eventStatus(event, now = Date.now()) {
  return endAt(event) <= now ? "ended" : startAt(event) > now ? "upcoming" : "ongoing";
}
function matchesStatus(event, now) {
  if (state.status === "all") return true;
  if (state.status === "ending_soon") return eventStatus(event, now) === "ongoing" && endAt(event) - now <= 48 * 3600000;
  return eventStatus(event, now) === state.status;
}
function requiredSources(sources, officialOnly = false) {
  const selected = sources.filter((source) => !source.game || state.games.has(source.game));
  if (officialOnly) return selected.filter((source) => !["akasha", "social"].includes(source.kind));
  const result = selected.filter((source) => !source.game);
  const groups = new Map();
  for (const source of selected.filter((item) => item.game)) {
    if (!groups.has(source.game)) groups.set(source.game, []);
    groups.get(source.game).push(source);
  }
  for (const group of groups.values()) {
    const official = group.filter((source) => source.kind === "miyoushe");
    const fallback = group.filter((source) => source.kind === "akasha");
    const social = group.filter((source) => source.kind === "social");
    if (official.some((source) => source.available && !source.stale && !source.error)) result.push(...official);
    else if (fallback.length) result.push(...fallback);
    else if (social.length) result.push(...social);
    else result.push(...(official.length ? official : group));
  }
  return result;
}
function paramsFor(subscribe = false) {
  const params = new URLSearchParams({ games: [...state.games].sort().join(","), types: [...state.types].sort().join(","),
    scopes: [...state.scopes].sort().join(","),
    mode: $("calendar-mode").value, reminder: $("reminder").value });
  const calendarName = $("calendar-name").value.trim();
  if (calendarName) params.set("calendar_name", calendarName);
  const title = $("event-title").value.trim();
  if (title) params.set("title", title);
  if (!subscribe) {
    if ($("search").value.trim()) params.set("q", $("search").value.trim());
    if ($("date-from").value) params.set("from", $("date-from").value);
    if ($("date-to").value) params.set("to", $("date-to").value);
    if (state.status !== "all") params.set("status", state.status);
  }
  return params;
}
function updateActions() {
  const valid = !state.loading && state.available && state.games.size > 0 && state.types.size > 0 && state.scopes.size > 0;
  const shortcutValid = valid && state.fresh;
  const downloadValid = valid && !dateError() && visibleEvents().length > 0;
  const downloadParams = paramsFor();
  downloadParams.set("download", "1");
  $("download").href = `/calendar.ics?${downloadParams}`;
  setActionEnabled("download", downloadValid);
  setActionEnabled("subscribe", valid);
  $("copy-url").disabled = !valid;
  const base = state.publicBase || location.origin;
  const url = new URL(`${base.replace(/\/$/, "")}/calendar.ics`);
  url.search = paramsFor(true).toString();
  setValue("subscription-url", valid ? url.href : "");
  $("subscribe").href = valid ? url.href.replace(/^https?:/, "webcal:") : "#";
  const shortcutUrl = new URL(`${base.replace(/\/$/, "")}/api/shortcuts`);
  const shortcutParams = paramsFor(true);
  shortcutParams.delete("reminder");
  shortcutUrl.search = shortcutParams.toString();
  setValue("shortcut-url", shortcutValid ? shortcutUrl.href : "");
  $("copy-shortcut-url").disabled = !shortcutValid;
  setActionEnabled("run-shortcut", shortcutValid);
  const launch = new URL("shortcuts://run-shortcut");
  launch.search = new URLSearchParams({ name: "活动手账写入已有日历", input: "text", text: shortcutUrl.href }).toString();
  $("run-shortcut").href = shortcutValid ? launch.href : "#";
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  $("connection-note").hidden = !local;
  setText("connection-note", local ? "当前本机地址在 iPhone 上不可用。请通过电脑的局域网 IP 或公网 HTTPS 打开本工具，再复制地址或运行快捷指令。" : "");
  const subscriptionNote = local
    ? "当前是本机地址，iPhone 无法访问。请用局域网 IP 打开网页，或配置公网 HTTPS 地址后订阅。"
    : "iPhone 必须能持续访问此地址；本机停止运行或离开局域网将无法更新。更新频率由 Apple 日历决定。";
  setText("subscription-note", subscriptionNote);
  const shortcutNote = state.loaded && !state.fresh
    ? "数据源尚未完整获取，或刷新失败；已暂停写入已有日历，避免把过期排期写入你的日历。"
    : `${local ? "当前本机地址在 iPhone 上不可用，请改用电脑的局域网 IP 或公网 HTTPS。" : "只跟随游戏、参与场景、类型、呈现方式，不含搜索、日期或活动状态。"} 提醒在快捷指令中设置。${state.demo ? "当前为虚构示例，勿直接写入正式游戏日历。" : ""}`;
  setText("shortcut-note", shortcutNote);
  const count = visibleEvents().length;
  setText("export-summary", `当前快照 ${count} 项 · ${state.games.size} 款游戏。持续地址不含搜索、日期或状态。`);
  const reason = state.loading ? "正在读取数据，完成后才可导出或写入。"
    : !state.available ? "数据尚不完整，导出、订阅与写入已暂停。请查看上方来源提示。"
    : !state.games.size || !state.types.size || !state.scopes.size ? "请至少选择一个游戏、一种参与场景和一种活动类型。"
    : dateError() ? "日期范围无效，暂不能下载；订阅与快捷指令不使用日期范围。"
    : !state.fresh ? "缓存仍可下载或订阅；来源刷新失败，已有日历写入已暂停。"
    : !count ? "没有匹配的快照活动；持续地址仍可等待后续活动。" : "";
  setText("export-reason", reason);
  $("export-reason").hidden = !reason;
}
function setActionEnabled(id, enabled) {
  $(id).setAttribute("aria-disabled", String(!enabled));
  $(id).setAttribute("tabindex", enabled ? "0" : "-1");
  $(id).setAttribute("aria-describedby", "export-reason");
}
function renderGames(games) {
  state.gameMeta = games;
  $("game-options").replaceChildren();
  for (const game of games) {
    const label = node("label", `game-option ${gameClass(game.id)}`);
    const input = node("input");
    input.type = "checkbox";
    input.value = game.id;
    input.checked = state.games.has(game.id);
    input.addEventListener("change", () => { input.checked ? state.games.add(game.id) : state.games.delete(game.id); render(); savePreferences(); });
    label.append(input, gameLogo(game.id, game.name),
      node("span", "game-name", game.name), node("span", "game-count", `${game.count} 项`));
    $("game-options").append(label);
  }
}
function renderTypes() {
  const types = [...new Set([...Object.keys(TYPE_NAMES), ...state.events.map((event) => event.category)])];
  if (!state.typeInitialized) { state.types = new Set(types); state.typeInitialized = state.loaded; }
  $("type-options").replaceChildren();
  for (const type of types) {
    const label = node("label", "type-option");
    const input = node("input");
    input.type = "checkbox";
    input.value = type;
    input.checked = state.types.has(type);
    input.addEventListener("change", () => { state.typeInitialized = true; input.checked ? state.types.add(type) : state.types.delete(type); render(); savePreferences(); });
    label.append(input, node("span", "", TYPE_NAMES[type] || type));
    $("type-options").append(label);
  }
}
function renderScopes() {
  $("scope-options").replaceChildren();
  for (const [scope, name] of Object.entries(SCOPE_NAMES)) {
    const label = node("label", "scope-option");
    const input = node("input");
    input.type = "checkbox";
    input.value = scope;
    input.checked = state.scopes.has(scope);
    input.addEventListener("change", () => { input.checked ? state.scopes.add(scope) : state.scopes.delete(scope); render(); savePreferences(); });
    label.append(input, node("span", "", name));
    $("scope-options").append(label);
  }
}
function renderCalendar() {
  const year = state.month.getUTCFullYear(), month = state.month.getUTCMonth();
  $("month-title").textContent = `${year} 年 ${month + 1} 月`;
  const start = new Date(Date.UTC(year, month, 1));
  start.setUTCDate(start.getUTCDate() - (start.getUTCDay() + 6) % 7);
  const events = firstFilters();
  const gridStart = dayAt(start.toISOString().slice(0, 10));
  const inGrid = (iso) => iso && dayAt(iso) >= gridStart && dayAt(iso) < gridStart + 42 * 86400000;
  const focusDate = inGrid(state.calendarFocus) ? state.calendarFocus
    : inGrid(state.today) ? state.today : new Date(Date.UTC(year, month, 1)).toISOString().slice(0, 10);
  const fragment = document.createDocumentFragment();
  for (let i = 0; i < 42; i++) {
    const day = new Date(start.getTime() + i * 86400000);
    const iso = day.toISOString().slice(0, 10);
    const at = dayAt(iso);
    const matches = events.filter((event) => overlaps(event, at, at + 86400000));
    const selected = $("date-from").value === iso && $("date-to").value === iso;
    const button = node("button", `day${day.getUTCMonth() !== month ? " outside" : ""}${iso === state.today ? " today" : ""}${selected ? " selected" : ""}`);
    button.type = "button";
    button.dataset.date = iso;
    button.tabIndex = iso === focusDate ? 0 : -1;
    const gameNames = [...new Set(matches.map((event) => event.game_name))];
    button.setAttribute("aria-label", `${iso}，${matches.length} 项活动${gameNames.length ? `，${gameNames.join("、")}` : ""}${iso === state.today ? "，今天" : ""}`);
    button.setAttribute("aria-pressed", String(selected));
    if (iso === state.today) button.setAttribute("aria-current", "date");
    button.append(node("span", "", String(day.getUTCDate())));
    const markers = node("span", "day-markers");
    markers.setAttribute("aria-hidden", "true");
    const games = [...new Set(matches.map((event) => event.game))].sort((a, b) => {
      const order = Object.keys(GAME_NAMES);
      const rank = (game) => order.includes(game) ? order.indexOf(game) : order.length;
      return rank(a) - rank(b) || a.localeCompare(b);
    });
    for (const game of games) markers.append(node("i", `game-dot ${gameClass(game)}`));
    button.append(markers);
    button.addEventListener("click", () => {
      state.calendarFocus = iso;
      $("date-from").value = selected ? "" : iso;
      $("date-to").value = selected ? "" : iso;
      render();
      // Restore keyboard focus after rebuilding the calendar.
      const buttons = $("calendar-grid").querySelectorAll("button");
      buttons[i]?.focus({ preventScroll: true });
    });
    button.addEventListener("keydown", (event) => {
      const delta = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7,
        Home: -(i % 7), End: 6 - (i % 7) }[event.key];
      if (delta === undefined || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      const target = new Date(day.getTime() + delta * 86400000);
      state.calendarFocus = target.toISOString().slice(0, 10);
      if (i + delta < 0 || i + delta >= 42) state.month = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth(), 1));
      renderCalendar();
      $("calendar-grid").querySelector(`[data-date="${state.calendarFocus}"]`)?.focus({ preventScroll: true });
    });
    fragment.append(button);
  }
  $("calendar-grid").replaceChildren(fragment);
}
function formatTime(value) {
  return new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(value));
}
function eventTime(event) {
  if (event.all_day) {
    const last = chinaDay(endAt(event) - 1);
    return event.start === last ? `${event.start} · 全天` : `${event.start} — ${last} · 全天`;
  }
  return `${formatTime(event.start)} — ${formatTime(event.end)}`;
}
function openCorrection(event) {
  correctionReturnFocus = document.activeElement;
  $("edit-event-uid").value = event.uid;
  $("edit-event-name").value = event.title;
  $("edit-event-description").value = event.description || "";
  $("edit-event-category").value = event.category;
  $("edit-event-scope").value = event.scope || "unknown";
  $("edit-event-status").hidden = true;
  $("edit-event-dialog").showModal();
  $("edit-event-name").focus();
}
function loadCompleted() {
  try {
    const saved = JSON.parse(localStorage.getItem("youqi-completed"));
    if (Array.isArray(saved)) state.completed = new Set(saved.filter((uid) => typeof uid === "string"));
  } catch { /* Corrupt local completion data should not break the calendar. */ }
}
function saveCompleted() {
  try { localStorage.setItem("youqi-completed", JSON.stringify([...state.completed])); } catch { /* Private browsing may disable storage. */ }
}
function toggleCompleted(event) {
  if (state.completed.has(event.uid)) state.completed.delete(event.uid);
  else state.completed.add(event.uid);
  saveCompleted();
  render();
}
function renderEvents() {
  const events = visibleEvents().sort((a, b) => ($("event-sort").value === "end" ? endAt(a) - endAt(b) : startAt(a) - startAt(b)) || a.uid.localeCompare(b.uid));
  $("event-count").textContent = String(events.length);
  $("count-status").textContent = `当前筛选：${STATUS_NAMES[state.status]}，共 ${events.length} 项活动。`;
  $("list-note").textContent = events.length ? `已显示 ${Math.min(state.limit, events.length)} / ${events.length} 项；下载包含全部匹配活动，不受列表展开数量影响。` : "";
  $("events").replaceChildren();
  if (!events.length) {
    const hiddenUnknown = state.games.has("xbyd") && !state.scopes.has("unknown") &&
      state.events.some((event) => event.game === "xbyd" && (event.scope || "unknown") === "unknown");
    const empty = node("div", "empty-state");
    empty.append(node("strong", "", dateError() ? "日期范围需要调整。" : state.loaded ? "这段日程，暂时留白。" : "正在读取活动…"),
      node("p", "", hiddenUnknown ? "星布谷地活动目前标记为“未分类”，请启用该参与场景。" :
        !state.available && state.loaded ? "数据源尚不可用。请检查配置，并查看上方错误提示。" : "试试其他游戏、场景、类型、状态或日期；恢复全部活动不会改变导入设置。"));
    if (hiddenUnknown) {
      const showUnknown = node("button", "empty-reset", "显示未分类活动");
      showUnknown.addEventListener("click", () => { state.scopes.add("unknown"); syncChoices(); render(); savePreferences(); });
      empty.append(showUnknown);
    }
    if (state.loaded && state.available) {
      const reset = node("button", "empty-reset", "恢复全部活动");
      reset.addEventListener("click", () => { resetFilters(); $("list-title").focus({ preventScroll: true }); });
      empty.append(reset);
    }
    $("events").append(empty);
    return;
  }
  const now = Date.now();
  const fragment = document.createDocumentFragment();
  for (const event of events.slice(0, state.limit)) {
    const completed = state.completed.has(event.uid);
    const article = node("article", `event ${gameClass(event.game)}${completed ? " completed" : ""}`);
    const content = node("div", "event-content");
    const meta = node("div", "event-meta");
    const statusKey = eventStatus(event, now);
    const soon = statusKey === "ongoing" && endAt(event) - now <= 48 * 3600000;
    const status = soon ? "48 小时内截止" : STATUS_NAMES[statusKey];
    const identity = node("span", "event-game");
    identity.append(gameLogo(event.game, event.game_name), node("span", "", event.game_name));
    const scope = node("span", "event-scope", SCOPE_NAMES[event.scope] || SCOPE_NAMES.unknown);
    scope.prepend(node("span", "sr-only", "参与场景："));
    meta.append(identity, scope, node("span", "event-type", TYPE_NAMES[event.category] || event.category), node("span", `event-status ${statusKey}${soon ? " ending-soon" : ""}`, status));
    content.append(meta, node("h4", "", event.title), node("p", "event-time", eventTime(event)));
    if (event.description) {
      const details = node("details", "event-details");
      details.append(node("summary", "", "活动说明"), node("p", "event-description", event.description));
      content.append(details);
    }
    const actions = node("div", "event-actions");
    const params = paramsFor();
    for (const key of ["q", "from", "to", "status"]) params.delete(key);
    params.set("ids", event.uid);
    params.set("download", "1");
    const download = node("a", "", "单条 .ics");
    download.href = `/calendar.ics?${params}`;
    download.setAttribute("aria-label", `下载 ${event.title} 的日历`);
    if (!state.available || state.loading) {
      download.removeAttribute("href");
      download.setAttribute("aria-disabled", "true");
    }
    actions.append(download);
    if (event.url) {
      const link = node("a", "", "公告 ↗");
      link.href = event.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.setAttribute("aria-label", `${event.title} 来源公告（新窗口）`);
      actions.append(link);
    }
    const correction = node("button", "", "纠正");
    correction.type = "button";
    correction.addEventListener("click", () => openCorrection(event));
    correction.setAttribute("aria-label", `纠正 ${event.title} 的信息`);
    actions.append(correction);
    const completion = node("button", "completion-button", completed ? "撤销完成" : "标记完成");
    completion.type = "button";
    completion.setAttribute("aria-pressed", String(completed));
    completion.setAttribute("aria-label", `${completed ? "撤销" : "标记"} ${event.title}完成`);
    completion.addEventListener("click", () => toggleCompleted(event));
    actions.append(completion);
    article.append(node("div", "event-stripe"), content, actions);
    fragment.append(article);
  }
  $("events").append(fragment);
  if (events.length > state.limit) {
    const more = node("button", "load-more", `再显示 50 项 · 剩余 ${events.length - state.limit} 项`);
    more.addEventListener("click", () => {
      const next = state.limit; state.limit += 50; renderEvents();
      const title = $("events").querySelectorAll(".event")[next]?.querySelector("h4");
      if (title) { title.tabIndex = -1; title.focus({ preventScroll: true }); }
    });
    $("events").append(more);
  }
}
async function saveCorrection(event) {
  const status = $("edit-event-status");
  const save = $("edit-event-save");
  status.hidden = true;
  save.disabled = true;
  save.setAttribute("aria-busy", "true");
  try {
    const response = await fetch("/api/corrections", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ uid: $("edit-event-uid").value, title: $("edit-event-name").value,
        description: $("edit-event-description").value, category: $("edit-event-category").value,
        scope: $("edit-event-scope").value }) });
    const data = await response.json();
    if (!response.ok || !data.event) throw new Error(data.error || "保存纠正失败");
    const index = state.events.findIndex((item) => item.uid === event.uid);
    if (index >= 0) state.events[index] = data.event;
    $("edit-event-dialog").close();
    render();
  } catch (error) {
    status.textContent = error.message || "保存纠正失败，请稍后重试。";
    status.hidden = false;
  } finally {
    save.disabled = false;
    save.removeAttribute("aria-busy");
  }
}
function render() {
  if (state.sources.length && !state.readFailed) {
    const required = requiredSources(state.sources);
    const official = requiredSources(state.sources, true);
    state.available = required.every((source) => source.available);
    state.fresh = official.length > 0 && official.every((source) => source.available && !source.stale && !source.error);
  }
  state.limit = 50; renderCalendar(); renderEvents(); renderFilterSummary(); updateActions();
}

function renderFilterSummary() {
  const allTypes = new Set([...Object.keys(TYPE_NAMES), ...state.events.map((event) => event.category)]);
  $("selection-summary").textContent = `${state.games.size} 款游戏 · ${state.scopes.size === 5 ? "全部场景" : `${state.scopes.size} 种场景`} · ${state.types.size} 种类型`;
  for (const [id, scopes] of [["scope-all", Object.keys(SCOPE_NAMES)], ["scope-in-game", ["in_game"]], ["scope-social", ["social"]]]) {
    $(id).setAttribute("aria-pressed", String(state.scopes.size === scopes.length && scopes.every((scope) => state.scopes.has(scope))));
  }
  $("select-scopes").disabled = state.scopes.size === Object.keys(SCOPE_NAMES).length;
  $("select-types").disabled = allTypes.size === state.types.size && [...allTypes].every((type) => state.types.has(type));
  const missing = [!state.games.size && "游戏", !state.scopes.size && "参与场景", !state.types.size && "活动类型"].filter(Boolean);
  $("selection-error").textContent = missing.length ? `尚未选择${missing.join("、")}。至少各选一项，才能预览和导入。` : "";
  $("selection-error").hidden = !missing.length;
  for (const button of $("status-options").querySelectorAll("button")) button.setAttribute("aria-pressed", String(button.dataset.status === state.status));
  for (const button of $("completion-options").querySelectorAll("button")) button.setAttribute("aria-pressed", String(button.dataset.completion === state.completion));
  const today = chinaDay(Date.now()), weekEnd = chinaDay(dayAt(today) + 6 * 86400000);
  $("date-today").setAttribute("aria-pressed", String($("date-from").value === today && $("date-to").value === today));
  $("date-week").setAttribute("aria-pressed", String($("date-from").value === today && $("date-to").value === weekEnd));
  const chips = [];
  const add = (text, clear) => {
    const button = node("button", "filter-chip", `${text} ×`);
    button.setAttribute("aria-label", `清除筛选：${text}`);
    button.addEventListener("click", () => { clear(); syncChoices(); render(); savePreferences(); $("list-title").focus({ preventScroll: true }); });
    chips.push(button);
  };
  if (state.games.size !== state.gameMeta.length) add(`游戏：${state.games.size} 款`, () => { state.games = new Set(state.gameMeta.map((game) => game.id)); });
  if (state.scopes.size !== Object.keys(SCOPE_NAMES).length) add(`场景：${[...state.scopes].map((scope) => SCOPE_NAMES[scope]).join("、") || "未选"}`, () => { state.scopes = new Set(Object.keys(SCOPE_NAMES)); });
  if (state.types.size !== allTypes.size) add(`类型：${state.types.size} 种`, () => { state.types = new Set(allTypes); });
  if ($("search").value.trim()) add(`搜索：${$("search").value.trim()}`, () => { $("search").value = ""; });
  if ($("date-from").value || $("date-to").value) add(`日期：${$("date-from").value || "不限"} — ${$("date-to").value || "不限"}`, () => { $("date-from").value = ""; $("date-to").value = ""; });
  if (state.status !== "all") add(STATUS_NAMES[state.status], () => { state.status = "all"; });
  if (state.completion !== "all") add(state.completion === "done" ? "已完成" : "未完成", () => { state.completion = "all"; });
  $("active-filters").replaceChildren(...chips);
  $("active-filters").hidden = !chips.length;
}
function syncChoices() {
  for (const [id, values] of [["game-options", state.games], ["scope-options", state.scopes], ["type-options", state.types]]) {
    for (const input of $(id).querySelectorAll("input")) input.checked = values.has(input.value);
  }
}
function resetFilters() {
  state.games = new Set(state.gameMeta.map((game) => game.id));
  state.scopes = new Set(Object.keys(SCOPE_NAMES));
  state.types = new Set([...Object.keys(TYPE_NAMES), ...state.events.map((event) => event.category)]);
  state.typeInitialized = true;
  state.status = "all";
  state.completion = "all";
  for (const id of ["search", "date-from", "date-to"]) $(id).value = "";
  syncChoices(); render(); savePreferences();
}

function renderSources(sources) {
  const official = sources.filter((s) => s.kind === "miyoushe");
  const fallback = sources.filter((s) => s.kind === "akasha");
  const social = sources.filter((s) => s.kind === "social");
  $("source-details").hidden = !official.length && !fallback.length && !social.length;
  $("source-reports").replaceChildren();
  const reviewCount = official.reduce((n, s) => n + (s.report?.review?.length || 0), 0);
  const pendingCount = official.reduce((n, s) => n + (s.report?.pending_count || 0), 0);
  const fallbackReady = fallback.filter((s) => s.available && !s.stale && !s.error).length;
  $("source-summary").textContent = `官方公告 · ${pendingCount} 篇待续采 · ${reviewCount} 篇待核对` +
    (fallback.length ? ` · 聚合备用源 ${fallbackReady}/${fallback.length} 可用` : "") +
    (social.length ? ` · 官方社媒占位 ${social.length} 个` : "") + " · 查看进度";
  for (const source of official) {
    const report = source.report || {};
    const section = node("section", "source-report");
    section.append(node("h2", "", source.name));
    const phases = { collecting: "分批续采中", cooldown: "风控冷却中", retry_wait: "网络 / 格式异常，等待续采", validation_error: "公告变化待核对，暂不发布新快照", complete: "配置范围采集完成" };
    if (report.state) {
      section.append(node("p", "small-note", `${phases[report.state] || "待核对"} · 已发现 ${report.posts_seen || 0} 篇，已解析 ${report.parsed || 0} 项，待读取正文 ${report.pending_count || 0} 篇。${report.complete ? "已完成配置范围，不代表官方全量排期。" : "断点已保存；未完成本轮时仅保留上次完整快照。"}`));
      const retry = source.retry_at || report.retry_at;
      section.append(node("p", "small-note", `${retry ? `最早续采：${formatTime(retry)}（北京时间）。` : ""}本批请求 ${report.requests || 0} 次，正文缓存命中 ${report.cache_hits || 0} 篇；正文最长缓存 ${Math.round((report.detail_cache_seconds || 21600) / 3600)} 小时，正文修改可能延后发现。`));
    }
    section.append(node("p", "small-note", source.error
      ? `当前状态：${source.error}。${report.state ? "以下为已保存的本轮进度；活动列表不会用未完成的批次替换。" : "以下范围 / 待核对信息如有，来自上次成功采集。"}`
      : `本次扫描 ${report.posts_seen || 0} 篇，解析 ${report.parsed || 0} 项，保留历史 ${report.retained || 0} 项。${report.limited ? "已达到扫描范围上限，不保证完整覆盖。" : "已到该公告频道列表末尾；仍可能有未识别或图片公告。"}`));
    const list = node("ul", "review-list");
    for (const review of report.review || []) {
      const item = node("li");
      const link = node("a", "", review.title);
      // The UI remains safe if a custom/mocked report includes an unsafe URL.
      try {
        const url = new URL(review.url);
        if (url.protocol === "https:" && url.hostname === "www.miyoushe.com") {
          link.href = url.href; link.target = "_blank"; link.rel = "noopener noreferrer";
        }
      } catch { /* Invalid source URL is rendered as text only. */ }
      item.append(link, node("p", "small-note", review.reason));
      list.append(item);
    }
    section.append(list);
    if (report.pending?.length) {
      const details = node("details");
      details.append(node("summary", "small-note", `查看 ${report.pending.length} 篇待续采公告`));
      const pending = node("ul", "review-list");
      for (const item of report.pending) {
        const li = node("li", "", item.title);
        pending.append(li);
      }
      details.append(pending);
      section.append(details);
    }
    $("source-reports").append(section);
  }
  for (const source of fallback) {
    const report = source.report || {};
    const section = node("section", "source-report");
    section.append(node("h2", "", source.name));
    section.append(node("p", "small-note", source.error
      ? `备用源当前不可用：${source.error}。它只用于网页预览和只读 ICS，不会写入已有 iOS 日历。`
      : `已读取 ${report.parsed || source.count || 0} 项第三方聚合活动；它只用于网页预览和只读 ICS，官方米游社源就绪后会自动隐藏重复活动。`));
    if (report.provider_note) section.append(node("p", "small-note", report.provider_note));
    $("source-reports").append(section);
  }
  for (const source of social) {
    const section = node("section", "source-report social-source");
    section.append(node("h2", "", source.name));
    section.append(node("p", "small-note", source.report?.provider_note || "官方社媒账号已确认，自动解析尚未启用；当前为空占位。"));
    try {
      const url = new URL(source.url);
      if (url.protocol === "https:" && ["xhslink.cn", "weibo.com"].includes(url.hostname)) {
        const link = node("a", "source-link", "打开官方账号");
        link.href = url.href; link.target = "_blank"; link.rel = "noopener noreferrer";
        section.append(link);
      }
    } catch { /* Invalid source URL remains a text-only status. */ }
    $("source-reports").append(section);
  }
}

function scheduleContinuation(sources) {
  clearTimeout(continuationTimer);
  const times = sources.filter((s) => ["collecting", "cooldown", "retry_wait"].includes(s.report?.state))
    .map((s) => Date.parse(s.retry_at || s.report.retry_at)).filter(Number.isFinite);
  continuationAt = times.length ? Math.min(...times) : 0;
  if (continuationAt && !document.hidden) {
    continuationTimer = setTimeout(() => { if (!document.hidden) load(); }, Math.min(2147483647, Math.max(1000, continuationAt - Date.now() + 1000)));
  }
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) clearTimeout(continuationTimer);
  else if (continuationAt && continuationAt <= Date.now()) load();
  else scheduleContinuation(state.sources);
});

async function load() {
  if ($("refresh").disabled) return;
  // Keep a usable cached view during manual/background refreshes. Only the
  // first request blocks actions because there is no snapshot to show yet.
  const initialLoad = !state.loaded;
  state.loading = initialLoad;
  $("refresh").disabled = true;
  $("refresh").setAttribute("aria-busy", "true");
  $("events").setAttribute("aria-busy", "true");
  updateLoadProgress();
  $("retry-load").hidden = true;
  updateActions();
  for (const link of $("events").querySelectorAll('.event-actions a[href^="/calendar.ics"]')) {
    link.removeAttribute("href"); link.setAttribute("aria-disabled", "true"); link.tabIndex = -1;
  }
  try {
    const response = await fetch("/api/events", { signal: AbortSignal.timeout(200000) });
    if (!response.ok) throw new Error("服务未能返回活动，请检查终端日志。");
    const data = await response.json();
    if (!Array.isArray(data.events) || !Array.isArray(data.games) || !Array.isArray(data.sources) || !data.sources.length) {
      throw new Error("活动数据格式不完整，请检查数据源后重新读取。");
    }
    state.events = data.events;
    state.demo = data.demo;
    state.publicBase = data.public_base_url;
    state.sources = data.sources;
    state.readFailed = false;
    const required = requiredSources(data.sources);
    const official = requiredSources(data.sources, true);
    state.available = required.every((source) => source.available);
    state.fresh = official.length > 0 && official.every((source) => source.available && !source.stale && !source.error);
    state.loaded = true;
    updateLoadProgress(data.sources);
    renderSources(data.sources);
    renderGames(data.games);
    renderLegend(data.games);
    renderTypes();
    renderScopes();
    scheduleContinuation(data.sources);
    const errors = data.sources.filter((source) => source.error);
    $("retry-load").hidden = !errors.length;
    const banner = $("source-banner");
    banner.className = `notice${errors.length ? (state.available ? " warning" : " error") : data.demo ? " warning" : ""}`;
    if (errors.length) {
      setText("source-banner", `${state.available ? "当前保留上次完整快照；来源续采 / 刷新尚未完成。" : "部分游戏尚未完成采集；请选择已有完整快照的游戏，或等待续采。"} 窗口可见时将按来源退避时间续采，不会绕过风控；导入仅校验所选游戏。 ${errors.map((s) => `${s.name}：${s.error}`).join("；")}`);
    } else if (data.demo) {
      setText("source-banner", "示例模式 · 以下活动均为虚构，不是官方实时排期。真实采集请用 python3 app.py --miyoushe 启动。");
    } else {
      const fetched = data.sources.map((s) => s.fetched_at).filter(Boolean).sort()[0];
      const official = data.sources.filter((s) => s.kind === "miyoushe");
      const pending = official.reduce((n, s) => n + (s.report?.review?.length || 0), 0);
      setText("source-banner", `已读取 ${data.events.length} 项活动${official.length ? ` · 米游社官方公告，${pending} 篇待核对；仅覆盖扫描范围内可解析的公告` : ""} · 最近获取 ${fetched ? formatTime(fetched) : "—"} · 数据源每 ${Math.round(data.cache_seconds / 60)} 分钟按请求刷新。请以游戏内公告为准。`);
    }
  } catch (error) {
    state.available = false;
    state.fresh = false;
    state.readFailed = true;
    clearTimeout(continuationTimer);
    continuationAt = 0;
    state.loaded = true;
    updateLoadProgress();
    $("source-banner").className = "notice error";
    setText("source-banner", `${error.name === "TimeoutError" ? "读取超时，请稍后重试。" : error.message} 页面已有数据仅供参考，导出、订阅与写入已暂停。`);
    $("retry-load").hidden = false;
  } finally {
    state.loading = false;
    updateLoadProgress();
    $("refresh").disabled = false;
    $("refresh").setAttribute("aria-busy", "false");
    $("events").setAttribute("aria-busy", "false");
    render();
  }
}
function savePreferences() {
  // Keep the legacy storage key so a display-name change preserves selections.
  try { localStorage.setItem("youqi-preferences", JSON.stringify({ version: 4, games: [...state.games], types: [...state.types], scopes: [...state.scopes], mode: $("calendar-mode").value, reminder: $("reminder").value, calendar_name: $("calendar-name").value, title: $("event-title").value, sort: $("event-sort").value, status: state.status, completion: state.completion })); } catch { /* Private browsing may disable storage. */ }
}
function restorePreferences() {
  try {
    const saved = JSON.parse(localStorage.getItem("youqi-preferences"));
    if (!saved) return;
    if (Array.isArray(saved.games)) state.games = new Set(saved.games.filter((s) => typeof s === "string"));
    if (Array.isArray(saved.types)) {
      state.types = new Set(saved.types.filter((s) => typeof s === "string")); state.typeInitialized = true;
      // Preserve old broad choices when their subtypes become separately selectable.
      if (saved.version !== 2) {
        if (state.types.has("event")) for (const type of ["login", "challenge", "giveaway", "contest"]) state.types.add(type);
        if (state.types.has("version")) state.types.add("livestream");
      }
    }
    if (Array.isArray(saved.scopes)) state.scopes = new Set(saved.scopes.filter((s) => Object.hasOwn(SCOPE_NAMES, s)));
    if (["full", "start", "end"].includes(saved.mode)) $("calendar-mode").value = saved.mode;
    if (["0", "15", "60", "1440"].includes(saved.reminder)) $("reminder").value = saved.reminder;
    if (typeof saved.calendar_name === "string" && saved.calendar_name.length <= 120) $("calendar-name").value = saved.calendar_name;
    if (typeof saved.title === "string" && saved.title.length <= 120) $("event-title").value = saved.title;
    if (["start", "end"].includes(saved.sort)) $("event-sort").value = saved.sort;
    if (Object.hasOwn(STATUS_NAMES, saved.status)) state.status = saved.status;
    if (["all", "pending", "done"].includes(saved.completion)) state.completion = saved.completion;
  } catch { /* Corrupt preferences should not break the tool. */ }
}
function restoreViewFromUrl() {
  const params = new URLSearchParams(location.search);
  const list = (key) => params.get(key)?.split(",").filter(Boolean);
  const games = list("games");
  const types = list("types");
  const scopes = list("scopes")?.filter((scope) => Object.hasOwn(SCOPE_NAMES, scope));
  if (games) state.games = new Set(games.filter((game) => Object.hasOwn(GAME_NAMES, game)));
  if (types) { state.types = new Set(types); state.typeInitialized = true; }
  if (scopes) state.scopes = new Set(scopes);
  if (params.has("q")) $("search").value = params.get("q").slice(0, 200);
  for (const [key, id] of [["from", "date-from"], ["to", "date-to"]]) {
    const value = params.get(key);
    if (/^\d{4}-\d{2}-\d{2}$/.test(value || "")) $(id).value = value;
  }
  if (Object.hasOwn(STATUS_NAMES, params.get("status"))) state.status = params.get("status");
  if (["all", "pending", "done"].includes(params.get("completion"))) state.completion = params.get("completion");
  if (["start", "end"].includes(params.get("sort"))) $("event-sort").value = params.get("sort");
}

state.today = chinaDay(Date.now());
const [year, month, day] = state.today.split("-").map(Number);
state.month = new Date(Date.UTC(year, month - 1, 1));
$("today-month").textContent = `${year} / ${String(month).padStart(2, "0")}`;
$("today-number").textContent = String(day).padStart(2, "0");
$("today-weekday").textContent = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", weekday: "long" }).format(new Date());
restorePreferences();
restoreViewFromUrl();
loadCompleted();
for (const [id, values] of [["edit-event-category", TYPE_NAMES], ["edit-event-scope", SCOPE_NAMES]]) {
  for (const [value, label] of Object.entries(values)) $(id).append(new Option(label, value));
}
const initialGames = Object.entries(GAME_NAMES).map(([id, name]) => ({ id, name, count: 0 }));
renderGames(initialGames);
renderLegend(initialGames);
renderScopes();
renderTypes();
renderCalendar();
// Collapse secondary choices on phones without changing the saved selections.
$("filter-panel").open = !window.matchMedia("(max-width: 800px)").matches;
for (const link of document.querySelectorAll('a[href="#filter-panel"]')) link.addEventListener("click", () => { $("filter-panel").open = true; $("filter-panel").querySelector("summary").focus(); });
$("prev-month").addEventListener("click", () => { state.month.setUTCMonth(state.month.getUTCMonth() - 1); state.calendarFocus = ""; renderCalendar(); });
$("next-month").addEventListener("click", () => { state.month.setUTCMonth(state.month.getUTCMonth() + 1); state.calendarFocus = ""; renderCalendar(); });
$("current-month").addEventListener("click", () => {
  const [y, m] = chinaDay(Date.now()).split("-").map(Number);
  state.month = new Date(Date.UTC(y, m - 1, 1)); state.calendarFocus = ""; renderCalendar();
});
$("refresh").addEventListener("click", load);
$("retry-load").addEventListener("click", load);
for (const id of ["search", "date-from", "date-to"]) $(id).addEventListener("input", render);
for (const id of ["calendar-mode", "reminder", "calendar-name", "event-title"]) $(id).addEventListener("change", () => { render(); savePreferences(); });
$("clear-filters").addEventListener("click", () => { for (const id of ["search", "date-from", "date-to"]) $(id).value = ""; render(); });
$("reset-all").addEventListener("click", resetFilters);
for (const [id, scopes] of [["scope-all", Object.keys(SCOPE_NAMES)], ["scope-in-game", ["in_game"]], ["scope-social", ["social"]], ["select-scopes", Object.keys(SCOPE_NAMES)]]) {
  $(id).addEventListener("click", () => { state.scopes = new Set(scopes); syncChoices(); render(); savePreferences(); });
}
$("select-types").addEventListener("click", () => { state.typeInitialized = true; state.types = new Set([...Object.keys(TYPE_NAMES), ...state.events.map((event) => event.category)]); syncChoices(); render(); savePreferences(); });
for (const [id, days] of [["date-today", 0], ["date-week", 6]]) $(id).addEventListener("click", () => {
  const today = chinaDay(Date.now());
  $("date-from").value = today; $("date-to").value = chinaDay(dayAt(today) + days * 86400000);
  const [y, m] = today.split("-").map(Number);
  state.month = new Date(Date.UTC(y, m - 1, 1)); state.calendarFocus = today; render();
});
  for (const button of $("status-options").querySelectorAll("button")) button.addEventListener("click", () => { state.status = button.dataset.status; render(); savePreferences(); });
  for (const button of $("completion-options").querySelectorAll("button")) button.addEventListener("click", () => { state.completion = button.dataset.completion; render(); savePreferences(); });
$("event-sort").addEventListener("change", () => { renderEvents(); savePreferences(); });
$("copy-view-url").addEventListener("click", async () => {
  const url = new URL(location.href);
  url.search = "";
  url.hash = "";
  const params = new URLSearchParams({
    games: [...state.games].sort().join(","), types: [...state.types].sort().join(","),
    scopes: [...state.scopes].sort().join(","), status: state.status,
    completion: state.completion, sort: $("event-sort").value
  });
  if ($("search").value.trim()) params.set("q", $("search").value.trim().slice(0, 200));
  if ($("date-from").value) params.set("from", $("date-from").value);
  if ($("date-to").value) params.set("to", $("date-to").value);
  url.search = params.toString();
  try {
    await navigator.clipboard.writeText(url.href);
    $("action-feedback").textContent = "已复制当前视图链接，可在其他设备打开。";
  } catch {
    window.prompt("复制当前视图链接", url.href);
  }
});
$("edit-event-cancel").addEventListener("click", () => $("edit-event-dialog").close());
$("edit-event-dialog").addEventListener("close", () => {
  if (correctionReturnFocus?.isConnected) correctionReturnFocus.focus({ preventScroll: true });
  correctionReturnFocus = null;
});
$("edit-event-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const item = state.events.find((entry) => entry.uid === $("edit-event-uid").value);
  if (item) saveCorrection(item);
});
for (const id of ["download", "subscribe", "run-shortcut"]) $(id).addEventListener("click", (event) => {
  if ($(id).getAttribute("aria-disabled") === "true") {
    event.preventDefault();
    $("action-feedback").textContent = id === "run-shortcut" && state.loaded && !state.fresh
      ? "官方数据仍在刷新或已过期，请先点击“重新读取”；为避免写入过期活动，快捷指令暂未启动。"
      : "请先获取有效数据，并至少选择一个游戏、一种参与场景和一种活动类型。";
  }
  else if (id === "run-shortcut" && state.demo && !window.confirm("当前是虚构示例。请仅在快捷指令中绑定测试日历，不要写入正式游戏日历。继续打开快捷指令？")) event.preventDefault();
  else if (state.demo) $("action-feedback").textContent = "这是虚构示例日历；接入真实数据后再用于活动提醒。";
});
$("copy-url").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("subscription-url").value);
    $("action-feedback").textContent = "已复制订阅地址。可粘贴到 iPhone 的订阅日历中。";
  } catch {
    $("subscription-url").focus();
    $("subscription-url").select();
    $("action-feedback").textContent = "浏览器未允许自动复制。请长按或手动复制已选中的地址。";
  }
});
$("copy-shortcut-url").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("shortcut-url").value);
    $("action-feedback").textContent = "已复制数据地址。请粘贴到已配置的快捷指令中，不是订阅日历地址。";
  } catch {
    $("shortcut-url").focus();
    $("shortcut-url").select();
    $("action-feedback").textContent = "请手动复制已选中的快捷指令数据地址。";
  }
});
load();
