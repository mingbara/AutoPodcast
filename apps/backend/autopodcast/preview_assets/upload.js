import {initializeJobs} from "./jobs.js";

const messages = {
  400: "音檔未完整收到，或單集名稱無效。",
  403: "本機匯入未獲授權，請從原本的預覽網址開啟。",
  408: "傳輸逾時，未建立工作區。",
  409: "相同音檔可能已匯入，或匯入目錄正在使用。請先檢查匯入目錄。",
  413: "音檔太大，無法匯入。",
  415: "無法辨識為 MP3 或 WAV 音檔。",
};

export async function initializeUpload(openSummary) {
  let config;
  try {
    const response = await fetch("import.json", {cache: "no-store"});
    if (!response.ok) return;
    config = await response.json();
    if (!config.enabled || !Number.isSafeInteger(config.max_bytes) || config.max_bytes < 1) return;
  } catch {
    return;
  }

  const element = (id) => document.getElementById(id);
  const form = element("upload-form");
  const file = element("upload-file");
  const title = element("upload-title");
  const submit = element("upload-submit");
  const status = element("upload-status");
  const receipt = element("upload-receipt");
  const maxMiB = Math.floor(config.max_bytes / (1024 * 1024));
  element("upload-hint").textContent = `MP3 或 WAV，最多 ${maxMiB} MiB。只存到這台電腦，不會自動轉錄或上傳到雲端。`;
  element("mode-label").textContent = "本機匯入";
  element("upload-panel").hidden = false;
  const refreshJobs = initializeJobs(openSummary);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const audio = file.files?.[0];
    receipt.hidden = true;
    if (!audio || audio.size < 1 || audio.size > config.max_bytes) {
      status.textContent = `請選擇非空、最多 ${maxMiB} MiB 的 MP3 或 WAV 檔案。`;
      return;
    }
    submit.disabled = file.disabled = title.disabled = true;
    status.textContent = "正在保存音檔到本機…";
    try {
      const response = await fetch("import", {
        method: "POST",
        headers: {
          "Content-Type": "application/octet-stream",
          "X-AutoPodcast-Import": "1",
          "X-AutoPodcast-Title": encodeURIComponent(title.value.trim()),
        },
        body: audio,
        redirect: "error",
      });
      if (response.status !== 201) {
        status.textContent = messages[response.status] || "無法確認是否完成。請先檢查匯入目錄。";
        return;
      }
      const saved = await response.json();
      if (saved.state !== "transcription_pending" || typeof saved.inbox_moved !== "boolean" ||
          !/^import-[0-9a-f]{64}$/.test(saved.workspace)) {
        throw new Error("Invalid import receipt");
      }
      element("upload-workspace").textContent = saved.workspace;
      element("upload-next").hidden = saved.inbox_moved;
      element("upload-moved").hidden = !saved.inbox_moved;
      receipt.hidden = false;
      status.textContent = "已匯入本機，等待轉錄。";
      form.reset();
      await refreshJobs(saved.inbox_moved ? null : saved.workspace);
    } catch {
      status.textContent = "無法確認是否完成。請先檢查匯入目錄，再決定是否重試。";
    } finally {
      submit.disabled = file.disabled = title.disabled = false;
    }
  });
}
