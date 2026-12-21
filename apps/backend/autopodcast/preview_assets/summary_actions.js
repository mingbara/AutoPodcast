import {bindRecovery} from "./summary_recovery.js";

const nextLabel = {
  direct: "整集摘要（一次請求）", map: "分段摘要", reduce: "合併整集摘要",
  running: "正在檢查或處理這次請求。不會自動重送。", export: "摘要已驗證，可查看或下載筆記。",
  review_attempt: "先前送出結果不明。已停止，請先確認或離線復原。",
  review_direct: "整集回覆已保留，尚待離線修正，未重送。",
  review_map: "分段回覆已保留，尚待離線修正，未重送。",
  review_reduce: "合併回覆已保留，尚待離線修正，未重送。",
};
const descriptions = {
  direct: "整集單一 chunk 的原始逐字稿、任務資料、提示與 schema",
  map: "這一個 chunk 的原始逐字稿、任務資料、提示與 schema",
  reduce: "已驗證的分段摘要、引用的原始逐字稿、任務資料、提示與 schema",
};

const usageStage = {direct: "整集摘要", map: "分段摘要", reduce: "合併摘要"};
const usageState = {response_received: "已收到回覆", failed: "請求未完成", started: "未有完成紀錄"};
const tokenFormat = new Intl.NumberFormat("zh-TW");

class Refused extends Error {
  constructor(status) {
    super("request refused");
    this.status = status;
  }
}

export function initializeSummaries(openSummary) {
  const get = (id) => document.getElementById(id);
  const panel = get("summary-actions");
  const status = get("summary-actions-status");
  const notice = get("summary-send-notice");
  const form = get("summary-request-options");
  const consent = get("summary-consent");
  const checked = get("summary-billing");
  const send = get("summary-send");
  let selected = null;
  let approval = null;
  let version = 0;
  let working = false;
  let running = false;
  let busy = false;
  const recovery = bindRecovery(() => {
    version++;
    refresh();
  });

  function showUsage(record) {
    get("summary-usage").hidden = !record;
    const meta = get("summary-usage-meta");
    const counts = get("summary-usage-counts");
    if (!record || record.state === "unavailable") {
      meta.textContent = "";
      counts.textContent = record ? "無法讀取本機用量紀錄。" : "";
      return;
    }
    const stage = usageStage[record.stage];
    const chunk = record.chunk ? ` ${record.chunk}` : "";
    const speed = record.requested_speed === "standard" ? "Standard" : "預設速度";
    const duration = record.elapsed_ms === null ? "" : ` · ${(record.elapsed_ms / 1000).toFixed(2)} 秒`;
    meta.textContent = `${stage}${chunk} · ${record.requested_model}／${record.effort}／${speed}${duration} · ${usageState[record.state]}`;
    const values = record.tokens;
    const format = (key) => tokenFormat.format(BigInt(values[key]));
    counts.textContent = values
      ? `共 ${format("total")} tokens（輸入 ${format("input")}，其中快取命中 ${format("cached_input")}；輸出 ${format("output")}）`
      : "未取得 token 數，不代表用量為 0。";
  }

  function clearApproval() {
    approval = null;
    consent.hidden = true;
    checked.checked = false;
    send.disabled = true;
  }

  async function request(path, body) {
    const options = body === undefined ? {cache: "no-store"} : {
      method: "POST", redirect: "error",
      headers: {"Content-Type": "application/json", "X-AutoPodcast-Import": "1"},
      body: JSON.stringify(body),
    };
    const response = await fetch(path, options);
    if (!response.ok) throw new Refused(response.status);
    return response.json();
  }

  async function refresh() {
    if (!selected || working || busy) return;
    const current = version;
    busy = true;
    try {
      const data = await request(selected.route + "summary");
      if (current !== version || working) return;
      running = data.next === "running";
      const finished = data.next === "export";
      const actionable = Object.hasOwn(descriptions, data.next);
      form.hidden = !actionable || !data.enabled;
      get("summary-complete").hidden = !finished;
      if (finished) get("summary-note").href = selected.route + "note";
      if (approval && (!actionable || !data.enabled || data.next !== approval.stage || data.chunk !== approval.chunk)) {
        clearApproval();
      }
      let text = nextLabel[data.next] || "摘要狀態異常，未傳送。";
      if (actionable && !data.enabled) text = "瀏覽器 Codex 尚未啟用；沒有傳送任何資料。";
      else if (actionable && data.attempt === "stopped") text = "上次操作已停止。請更新範圍並重新確認。";
      else if (data.next === "map") text += `：${data.chunk}，已驗證 ${data.validated_maps}/${data.total_chunks}。`;
      status.textContent = text;
      showUsage(data.usage);
      const review = ["review_direct", "review_map", "review_reduce"].includes(data.next);
      recovery.select(review ? selected.route : null, data.next, data.chunk || "");
    } catch {
      if (current === version) status.textContent = "目前無法確認摘要狀態，請稍後更新。";
    } finally {
      busy = false;
      if (current !== version) refresh();
    }
  }

  form.addEventListener("input", clearApproval);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!selected || working) return;
    const current = version;
    working = true;
    clearApproval();
    notice.textContent = "";
    const model = get("summary-model").value.trim();
    const effort = get("summary-effort").value;
    try {
      const result = await request(selected.route + "prepare-summary", {model, effort});
      if (current !== version || get("summary-model").value.trim() !== model || get("summary-effort").value !== effort) return;
      const speed = result.speed === "standard" ? "Standard 速度" : result.speed === "default" ? "預設速度" : null;
      if (!Object.hasOwn(descriptions, result.stage) || speed === null) throw new Error("unknown scope");
      approval = result;
      const count = result.raw_segments === undefined ? "" : `，原始段落 ${result.raw_segments} 個`;
      const maps = result.maps === undefined ? "" : `，分段摘要 ${result.maps} 份`;
      get("summary-scope").textContent = `${selected.title}：送給 OpenAI Codex 的是${descriptions[result.stage]}${result.chunk ? `（${result.chunk}）` : ""}${count}${maps}。模型 ${result.model}／${result.effort}／${speed}，共 ${result.bytes} bytes，不含音檔。只授權本次請求。`;
      consent.hidden = false;
      checked.focus();
    } catch {
      if (current === version) status.textContent = "無法準備請求；沒有送出。請更新摘要狀態。";
    } finally {
      working = false;
      if (current !== version) refresh();
    }
  });
  checked.addEventListener("change", () => { send.disabled = !checked.checked || !approval; });
  send.addEventListener("click", async () => {
    if (!selected || !approval || !checked.checked || working) return;
    // A GET issued before confirmation must not reopen the form after an accepted POST.
    const current = ++version;
    const token = approval.approval;
    working = true;
    clearApproval();
    showUsage(null);
    form.hidden = true;
    try {
      await request(selected.route + "send-summary", {approval: token, included_only: true});
      if (current === version) {
        running = true;
        status.textContent = "已受理，正在檢查或處理。這次請求不會自動重送。";
      }
    } catch (error) {
      if (current === version) {
        const refused = error instanceof Refused && [400, 403, 404, 408, 409, 415, 503].includes(error.status);
        running = !refused;
        notice.textContent = refused
          ? "這次送出未受理，沒有啟動新的請求。請重新預覽並確認。"
          : "未能確認送出結果。請更新狀態；不會自動重送。";
      }
    } finally {
      working = false;
      await refresh();
    }
  });
  get("summary-refresh").addEventListener("click", refresh);
  get("summary-open").addEventListener("click", () => {
    if (selected) openSummary(selected.name, selected.title);
  });
  setInterval(() => { if (running) refresh(); }, 2000);
  return (name, title) => {
    if (!/^import-[0-9a-f]{64}$/.test(name)) return;
    version++;
    selected = {route: `imports/${name}/`, name, title};
    recovery.select(null);
    clearApproval();
    showUsage(null);
    form.hidden = true;
    get("summary-complete").hidden = true;
    panel.hidden = false;
    notice.textContent = "";
    get("summary-actions-heading").textContent = `摘要與筆記 · ${title}`;
    get("summary-actions-heading").focus();
    status.textContent = "正在讀取摘要狀態…";
    refresh();
  };
}
