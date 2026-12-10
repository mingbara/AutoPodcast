function diagnostic(result) {
  if (result.issue === "quote_mismatch" && Number.isInteger(result.quote_index)) {
    return `第 ${result.quote_index + 1} 條引文（quotes[${result.quote_index}]）不符合所引用段落的原文。請核對逐字稿，並修正引文或段落 ID。`;
  }
  if (result.issue === "valid") return "保留的回覆已通過目前的檢查，可開啟副本後匯入。";
  return "JSON 格式、任務識別、涵蓋範圍或引用驗證未通過。尚未匯入。";
}

export function bindRecovery(onRestored) {
  const get = (id) => document.getElementById(id);
  const panel = get("summary-recovery");
  const actions = get("recovery-source");
  const status = get("recovery-status");
  const editor = get("recovery-editor");
  const text = get("recovery-json");
  const file = get("recovery-file");
  const submit = get("recovery-import");
  const edit = get("recovery-edit");
  const download = get("recovery-download");
  let selection = null;

  async function select(route, kind = "", chunk = "") {
    const key = route === null ? null : `${route}:${kind}:${chunk}`;
    const same = key !== null && key === selection?.key;
    if ((!route && !selection) || (same && !selection?.retry)) return;
    const preserve = same && selection?.needsReview === true;
    if (!same && (selection?.needsReview || selection?.pending) && text.value) {
      get("recovery-previous-json").value = text.value;
      get("recovery-previous").hidden = false;
      get("recovery-previous").open = true;
    }
    selection = route === null ? null : {key, route, target: null, needsReview: preserve};
    const current = selection;
    panel.hidden = !current;
    actions.hidden = true;
    if (!preserve) {
      editor.hidden = true;
      text.value = "";
    }
    file.value = "";
    text.disabled = edit.disabled = false;
    file.disabled = submit.disabled = preserve;
    download.removeAttribute("href");
    if (!current) { status.textContent = ""; return; }
    status.textContent = "正在檢查保留的回覆…";
    try {
      const res = await fetch(`${route}recovery`, {cache: "no-store"});
      if (!res.ok) throw new Error("unavailable");
      const result = await res.json();
      if (selection !== current) return;
      if (!/^[0-9a-f]{64}$/.test(result.version) || result.stage !== kind || (result.chunk || "") !== chunk) {
        throw new Error("unexpected retained response");
      }
      current.target = `${route}recovery/${result.version}`;
      current.limit = result.max_bytes;
      download.href = current.target;
      actions.hidden = false;
      status.textContent = current.needsReview
        ? `${diagnostic(result)} 先複製舊稿，再按「開啟修正副本」載入目前版本。`
        : diagnostic(result);
    } catch {
      if (selection === current) {
        status.textContent = "目前無法開啟單一保留回覆。可更新摘要狀態後再試。";
        current.retry = true;
      }
    }
  }

  function stale(current) {
    current.retry = true;
    current.needsReview = true;
    current.target = null;
    actions.hidden = true;
    download.removeAttribute("href");
    status.textContent = "保留回覆可能已變更，或工作區正在忙碌。請更新摘要狀態；修改的文字仍保留在此處。";
  }

  edit.addEventListener("click", async () => {
    const current = selection;
    if (!current?.target || edit.disabled) return;
    if (!editor.hidden && !current.needsReview) { text.focus(); return; }
    edit.disabled = true;
    try {
      const res = await fetch(current.target, {cache: "no-store"});
      if (selection !== current) return;
      if (res.status === 409 || res.status === 404) { stale(current); return; }
      if (!res.ok) throw new Error("unavailable");
      const original = new TextDecoder("utf-8", {fatal: true}).decode(await res.arrayBuffer());
      if (selection !== current) return;
      text.value = original;
      current.needsReview = false;
      file.disabled = submit.disabled = false;
      editor.hidden = false;
      text.focus();
    } catch {
      if (selection !== current) return;
      editor.hidden = false;
      text.focus();
      status.textContent = "無法載入原始回覆到編輯區。可在這裡載入修正後的 JSON 檔。";
    } finally {
      if (selection === current) edit.disabled = false;
    }
  });

  file.addEventListener("change", async () => {
    const current = selection;
    const selectedFile = file.files[0];
    if (!current?.target || !selectedFile || file.disabled) return;
    file.value = "";
    if (selectedFile.size > current.limit) { status.textContent = "JSON 檔不可超過 512 KiB。"; return; }
    file.disabled = submit.disabled = text.disabled = true;
    try {
      const value = new TextDecoder("utf-8", {fatal: true}).decode(await selectedFile.arrayBuffer());
      if (selection === current) text.value = value;
    } catch {
      if (selection === current) status.textContent = "檔案不是有效的 UTF-8 JSON 文字。";
    } finally {
      if (selection === current) file.disabled = submit.disabled = text.disabled = false;
    }
  });

  submit.addEventListener("click", async () => {
    const current = selection;
    if (!current?.target || current.needsReview || submit.disabled) return;
    const bytes = new TextEncoder().encode(text.value);
    if (bytes.length === 0 || bytes.length > current.limit) {
      status.textContent = "請輸入修正後的 JSON，大小不可超過 512 KiB。";
      return;
    }
    current.pending = true;
    text.disabled = file.disabled = submit.disabled = true;
    status.textContent = "正在本機驗證修正副本…";
    let done = false;
    try {
      const res = await fetch(current.target, {
        method: "POST", redirect: "error",
        headers: {"Content-Type": "application/json", "X-AutoPodcast-Import": "1"}, body: bytes,
      });
      if (selection !== current) return;
      if (res.status === 422) {
        const result = await res.json();
        if (selection === current) status.textContent = diagnostic(result);
      } else if (res.status === 409 || res.status === 404) {
        stale(current);
      } else if (!res.ok) {
        status.textContent = "無法匯入修正副本。請更新摘要狀態後再試。";
      } else {
        done = true;
        status.textContent = "修正副本已驗證並匯入。";
        onRestored();
      }
    } catch {
      if (selection === current) {
        stale(current);
        status.textContent = "未能確認匯入結果。修正文字仍保留；請更新摘要狀態，不會重送。";
      }
    } finally {
      current.pending = false;
      if (selection === current && !done) {
        text.disabled = false;
        file.disabled = submit.disabled = current.needsReview;
      }
    }
  });

  return {select};
}
