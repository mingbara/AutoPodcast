import {initializeSummaries} from "./summary_actions.js";
import {node} from "./view.js";

const labels = {
  pending: "待轉錄", running: "轉錄中", stopping: "正在暫停（會保留已保存進度）",
  paused: "已暫停，可繼續", ready: "逐字稿已就緒", failed: "轉錄失敗，可重試",
  busy: "工作區正在使用", incomplete: "逐字稿已保存，可繼續本機處理", unavailable: "工作區無法讀取",
  damaged: "逐字稿完整性檢查失敗。請先保留原檔並從備份復原，不會覆蓋現有檔案。"
};

export function initializeJobs(openSummary) {
  const chooseSummary = initializeSummaries(openSummary);
  const get = (id) => document.getElementById(id);
  const status = get("jobs-status");
  const list = get("jobs-list");
  let last = "";
  let refreshing = false;
  let refreshAgain = false;
  let watch = false;
  let submitting = false;
  let selected = null;
  let viewVersion = 0;

  async function action(path) {
    if (submitting) return;
    submitting = true;
    try {
      const response = await fetch(path, {
        method: "POST", headers: {"X-AutoPodcast-Import": "1"}, redirect: "error",
      });
      status.textContent = response.ok ? "已送出本機操作。" : "目前無法執行。請重新整理並確認模型和工作區。";
    } catch {
      status.textContent = "無法確認操作結果。請重新整理，不會自動重送。";
    } finally {
      submitting = false;
      await refresh();
    }
  }

  async function view(route) {
    const version = ++viewVersion;
    get("jobs-subtitles").replaceChildren();
    try {
      const response = await fetch(route + "json", {cache: "no-store"});
      if (!response.ok) throw new Error("unavailable");
      const data = await response.json();
      if (version !== viewVersion) return;
      get("jobs-text").textContent = data.segments.map((segment) => segment.raw_text).join("\n\n");
      get("jobs-transcript").hidden = false;
      get("jobs-text").focus();
      for (const kind of ["srt", "vtt"]) {
        const subtitle = await fetch(route + kind, {method: "HEAD", cache: "no-store"});
        if (version !== viewVersion) return;
        if (subtitle.ok) get("jobs-subtitles").append(download(route, kind));
      }
    } catch {
      if (version === viewVersion) status.textContent = "無法讀取逐字稿或字幕。請重新整理。";
    }
  }

  function button(text, handle) {
    const element = node("button", text, "job-button");
    element.type = "button";
    element.addEventListener("click", handle);
    return element;
  }

  function download(route, kind) {
    const link = node("a", `下載 ${kind.toUpperCase()}`, "job-button");
    link.href = route + kind;
    link.download = `transcript.${kind}`;
    return link;
  }

  function render(data) {
    watch = data.active;
    const signature = JSON.stringify(data);
    if (signature === last) return;
    last = signature;
    const rows = document.createDocumentFragment();
    for (const item of data.items) {
      const route = `imports/${item.workspace}/`;
      const row = node("article", "", "job-row");
      row.append(node("h3", item.title || `單集 ${item.workspace.slice(7, 15)}`));
      row.append(node("p", labels[item.state] || "狀態不明", "hint"));
      const controls = node("div", "", "job-controls");
      if (item.state === "running") {
        controls.append(button("暫停轉錄", () => action(route + "pause")));
      } else if (["pending", "paused", "failed", "incomplete"].includes(item.state)) {
        const start = button(item.state === "pending" ? "開始轉錄" : "繼續轉錄", () => action(route + "start"));
        start.disabled = !data.can_transcribe || data.active;
        controls.append(start);
      }
      if (item.downloads.includes("json")) {
        controls.append(button("查看逐字稿", () => view(route)), download(route, "json"));
        controls.append(button("摘要與筆記", () => chooseSummary(item.workspace, item.title || "Podcast")));
      }
      row.append(controls);
      rows.append(row);
    }
    if (!data.items.length) rows.append(node("p", "還沒有匯入的單集。", "hint"));
    if (data.truncated) rows.append(node("p", "清單已達顯示上限，可用工作區名稱找單集。", "hint"));
    get("jobs-find").hidden = !data.truncated;
    list.replaceChildren(rows);
    get("jobs-hint").textContent = data.can_transcribe
      ? "每次轉錄一集，只在本機處理。雲端摘要另需授權。"
      : "啟動預覽時加上 --model-dir 指定已安裝的 X-ASR 模型，即可使用轉錄按鈕。";
  }

  async function refresh(name = null) {
    if (name && /^import-[0-9a-f]{64}$/.test(name)) selected = name;
    if (refreshing) {
      refreshAgain = true;
      return;
    }
    refreshing = true;
    try {
      const route = selected ? `imports.json?workspace=${selected}` : "imports.json";
      const response = await fetch(route, {cache: "no-store"});
      if (!response.ok) throw new Error("unavailable");
      render(await response.json());
    } catch {
      status.textContent = "無法讀取本機轉錄清單。請重新整理。";
    } finally {
      refreshing = false;
      if (refreshAgain) {
        refreshAgain = false;
        refresh();
      }
    }
  }

  get("jobs-panel").hidden = false;
  get("jobs-refresh").addEventListener("click", () => refresh());
  get("jobs-select").addEventListener("click", () => {
    const name = get("jobs-name").value.trim();
    if (/^import-[0-9a-f]{64}$/.test(name)) refresh(name);
    else status.textContent = "請輸入匯入後顯示的完整工作區名稱。";
  });
  get("jobs-hide").addEventListener("click", () => {
    viewVersion++;
    get("jobs-subtitles").replaceChildren();
    get("jobs-transcript").hidden = true;
    get("jobs-text").textContent = "";
    get("jobs-refresh").focus();
  });
  refresh();
  setInterval(() => { if (watch) refresh(); }, 2500);
  return refresh;
}
