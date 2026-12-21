import { useRef, useState, type SubmitEvent } from "react";
import { localPost, uploadReceipt } from "./local-jobs";

const refusals = new Map([
  [400, "音檔未完整收到，或單集名稱無效。"],
  [403, "匯入未獲授權。請從原本的預覽網址開啟。"],
  [408, "傳輸逾時，未建立工作區。"],
  [409, "音檔可能已匯入，或匯入目錄正在使用。請先檢查單集庫。"],
  [413, "音檔超過大小上限。"],
  [415, "無法辨識為 MP3 或 WAV 音檔。"],
]);

type Receipt = ReturnType<typeof uploadReceipt>;

export function ImportForm({
  limit,
  onSaved,
}: {
  limit: number;
  onSaved: () => void;
}) {
  const locked = useRef(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [receipt, setReceipt] = useState<Receipt>();
  const [uncertain, setUncertain] = useState(false);
  const maxMiB = Math.floor(limit / (1024 * 1024));

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (locked.current) return;
    const form = event.currentTarget;
    const values = new FormData(form);
    const audio = values.get("audio");
    setReceipt(undefined);
    if (!(audio instanceof File) || audio.size < 1 || audio.size > limit) {
      setMessage(`請選擇非空、最多 ${maxMiB} MiB 的 MP3 或 WAV 檔案。`);
      return;
    }
    locked.current = true;
    setBusy(true);
    setMessage("正在保存音檔到本機…");
    let canSubmit = true;
    try {
      const response = await localPost(
        "import",
        audio,
        String(values.get("title") ?? ""),
      );
      if (response.status !== 201) {
        const refusal = refusals.get(response.status);
        if (!refusal) throw new Error("Unknown import result");
        setMessage(refusal);
        return;
      }
      const saved = uploadReceipt(await response.json());
      setReceipt(saved);
      setMessage(
        saved.moved
          ? "音檔已保存，但匯入目錄已移動。請從正確的目錄重新開啟預覽。"
          : "已匯入本機，等待轉錄。",
      );
      form.reset();
      if (saved.moved) {
        canSubmit = false;
        setUncertain(true);
      } else {
        onSaved();
      }
    } catch {
      canSubmit = false;
      setUncertain(true);
      setMessage("無法確認是否已保存。請重新整理並檢查單集庫，不會自動重送。");
    } finally {
      locked.current = !canSubmit;
      setBusy(false);
    }
  }

  return (
    <section className="work-panel" aria-labelledby="import-heading">
      <h2 id="import-heading">匯入本機音檔</h2>
      <p className="hint" id="import-hint">
        MP3 或 WAV，最多 {maxMiB}{" "}
        MiB。只存到這台電腦，不會自動轉錄或上傳到雲端。
      </p>
      <form onSubmit={submit}>
        <fieldset
          disabled={busy || uncertain}
          className="grid min-w-0 gap-3 md:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)_auto] md:items-end"
        >
          <div className="grid min-w-0 gap-1">
            <label htmlFor="local-audio">音檔</label>
            <input
              id="local-audio"
              name="audio"
              className="file-input w-full min-h-11"
              type="file"
              accept=".mp3,.wav,audio/mpeg,audio/wav"
              aria-describedby="import-hint"
              required
            />
          </div>
          <div className="grid min-w-0 gap-1">
            <label htmlFor="local-title">單集名稱（選填）</label>
            <input
              id="local-title"
              name="title"
              className="input w-full min-h-11"
              type="text"
              maxLength={120}
            />
          </div>
          <button className="btn btn-primary min-h-11" type="submit">
            匯入本機
          </button>
        </fieldset>
      </form>
      <p className="notice" role="status">
        {message}
      </p>
      {receipt && !receipt.moved && (
        <a
          className="btn btn-outline btn-primary min-h-11"
          href={`#imports/${receipt.workspace}`}
        >
          開啟匯入的單集
        </a>
      )}
    </section>
  );
}
