import { useEffect, useRef, useState, type SubmitEvent } from "react";
import { get } from "./library";
import {
  decodeReply,
  encodeReply,
  readBoundedReply,
  readRetained,
  replyDiagnostic,
  type RetainedReply,
  type ReviewStage,
} from "./recovery-api";

const button = "btn btn-outline btn-primary min-h-11";
// A local import already in flight stays locked even if the operator navigates away.
type ImportMarker = { phase: "pending" | "uncertain" };
const imports = new Map<string, ImportMarker>();
type Draft = {
  endpoint: string;
  key: string;
  version: string;
  text: string;
  edited: boolean;
};

type Operation = { key: string; message: string; blocked?: boolean };

export function RecoveryPanel({
  endpoint,
  stage,
  chunk,
  revision,
  onRestored,
}: {
  endpoint: string;
  stage?: ReviewStage;
  chunk: string | null;
  revision: number;
  onRestored: () => void;
}) {
  const key = `${endpoint}:${stage ?? ""}:${chunk ?? ""}:${revision}`;
  const route = `${endpoint}/recovery`;
  const [inspection, setInspection] = useState<{
    key: string;
    target: RetainedReply | null;
    reconciled?: ImportMarker;
  }>();
  const [draft, setDraft] = useState<Draft>();
  const [archive, setArchive] = useState<Draft>();
  const [operation, setOperation] = useState<Operation>();
  const [working, setWorking] = useState(false);
  const busy = useRef(false);
  const textBox = useRef<HTMLTextAreaElement>(null);
  const current = inspection?.key === key ? inspection : undefined;
  const currentMessage = operation?.key === key ? operation : undefined;
  const target = currentMessage?.blocked ? undefined : current?.target;
  const resource = target ? `../${route}/${target.version}` : undefined;
  const editable =
    !!draft &&
    !!target &&
    draft.key === key &&
    draft.version === target.version;
  const previous =
    (!editable && draft?.endpoint === endpoint && draft.edited && draft.text
      ? draft
      : undefined) ?? (archive?.endpoint === endpoint ? archive : undefined);

  useEffect(() => {
    if (!stage) return;
    const controller = new AbortController();
    const marker = imports.get(endpoint);
    const reconciled = marker?.phase === "uncertain" ? marker : undefined;
    const signal = AbortSignal.any([
      controller.signal,
      AbortSignal.timeout(10_000),
    ]);
    void get<unknown>(route, signal)
      .then((value) => readRetained(value, stage, chunk))
      .then(
        (value) => {
          if (!controller.signal.aborted)
            setInspection({ key, target: value, reconciled });
        },
        () => {
          if (!controller.signal.aborted) setInspection({ key, target: null });
        },
      );
    return () => controller.abort();
  }, [stage, chunk, key, route, endpoint]);

  useEffect(() => {
    if (editable) textBox.current?.focus();
  }, [editable]);

  function begin() {
    if (busy.current) return false;
    busy.current = true;
    setWorking(true);
    setOperation(undefined);
    return true;
  }
  function finish() {
    busy.current = false;
    setWorking(false);
  }

  async function open() {
    if (!target || !resource) return;
    if (editable) {
      textBox.current?.focus();
      return;
    }
    if (!begin()) return;
    const replaceDraft = (text: string) => {
      if (draft?.endpoint === endpoint && draft.edited && draft.text)
        setArchive(draft);
      setDraft({ endpoint, key, version: target.version, text, edited: false });
    };
    try {
      const response = await fetch(resource, {
        redirect: "error",
        signal: AbortSignal.timeout(10_000),
      });
      if (response.status === 404 || response.status === 409) {
        setOperation({
          key,
          blocked: true,
          message: "保留回覆可能已變更，或工作區正在忙碌。請更新摘要狀態。",
        });
        return;
      }
      if (!response.ok) throw new Error("Original unavailable");
      replaceDraft(await readBoundedReply(response.body, target.limit));
    } catch {
      // If the original cannot be decoded, the version is still pinned and a clean file can be loaded.
      replaceDraft("");
      setOperation({
        key,
        message: "無法讀取原始回覆；可下載原檔或載入修正後的 UTF-8 JSON。",
      });
    } finally {
      finish();
    }
  }

  async function load(file: File) {
    if (!editable || !draft || !target || !begin()) return;
    try {
      if (!file.size || file.size > target.limit)
        throw new Error("Invalid file size");
      const text = decodeReply(await file.arrayBuffer(), target.limit);
      setDraft({ ...draft, text, edited: true });
      setOperation({ key, message: "已載入修正副本，尚未匯入。" });
    } catch {
      setOperation({
        key,
        message: "請選擇不超過 512 KiB 的非空 UTF-8 JSON 檔案。",
      });
    } finally {
      finish();
    }
  }

  async function restore(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editable || !draft || !target || !resource || !begin()) return;
    const marker = imports.get(endpoint);
    if (
      marker &&
      (marker.phase === "pending" || marker !== current?.reconciled)
    ) {
      finish();
      setOperation({
        key,
        blocked: true,
        message: "另一筆匯入尚在確認。請更新摘要狀態，不會重送。",
      });
      return;
    }
    let body: ReturnType<typeof encodeReply>;
    try {
      body = encodeReply(draft.text, target.limit);
    } catch {
      finish();
      setOperation({ key, message: "請輸入不超過 512 KiB 的非空 JSON。" });
      return;
    }
    imports.set(endpoint, { phase: "pending" });
    setOperation({ key, message: "正在本機驗證修正副本…" });
    try {
      const response = await fetch(resource, {
        method: "POST",
        redirect: "error",
        signal: AbortSignal.timeout(20_000),
        headers: {
          "Content-Type": "application/json",
          "X-AutoPodcast-Import": "1",
        },
        body,
      });
      if (response.status === 422) {
        setOperation({ key, message: replyDiagnostic(await response.json()) });
      } else if (response.status === 409 || response.status === 404) {
        setOperation({
          key,
          blocked: true,
          message:
            "保留回覆可能已變更，或工作區正在忙碌。請更新摘要狀態；草稿可複製。",
        });
      } else if ([400, 403, 413, 415].includes(response.status)) {
        setOperation({
          key,
          message: "未匯入修正副本。請確認 JSON 大小及本機預覽狀態。",
        });
      } else {
        if (
          response.status !== 200 ||
          (await response.json()).state !== "validated"
        )
          throw new Error("Unknown restore result");
        setDraft(undefined);
        setOperation({ key, blocked: true, message: "修正副本已驗證並匯入。" });
        onRestored();
      }
      imports.delete(endpoint);
    } catch {
      imports.set(endpoint, { phase: "uncertain" });
      setOperation({
        key,
        blocked: true,
        message: "未能確認匯入結果。請更新摘要狀態；草稿仍可複製，不會重送。",
      });
    } finally {
      finish();
    }
  }

  if (!stage && !previous) return null;
  return (
    <section className="summary-consent" aria-labelledby="recovery-heading">
      <h3 id="recovery-heading">離線復原摘要</h3>
      {stage && (
        <p className="hint" role="status">
          {target?.diagnostic ??
            (current ? "目前無法開啟單一保留回覆。" : "正在檢查保留的回覆…")}
        </p>
      )}
      {currentMessage && (
        <p id="recovery-operation" role="status">
          {currentMessage.message}
        </p>
      )}
      {resource && (
        <div className="flex flex-wrap gap-2">
          <a className={button} href={resource} download="Codex-response.json">
            下載原始回覆
          </a>
          <button
            className={button}
            type="button"
            disabled={working}
            onClick={() => void open()}
          >
            開啟修正副本
          </button>
        </div>
      )}
      {previous && (
        <div className="grid gap-1 mt-3">
          <label htmlFor="recovery-previous">上一個版本的 JSON</label>
          <p className="hint">
            此草稿只能複製。確認目前版本後，再開啟新的修正副本。
          </p>
          <textarea
            id="recovery-previous"
            className="textarea recovery-json"
            rows={5}
            readOnly
            value={previous.text}
          />
        </div>
      )}
      {editable && (
        <form className="grid gap-2 mt-3" onSubmit={restore}>
          <label htmlFor="recovery-draft">修正後的 JSON</label>
          <textarea
            id="recovery-draft"
            className="textarea recovery-json"
            rows={10}
            ref={textBox}
            spellCheck={false}
            maxLength={target.limit}
            value={draft.text}
            readOnly={working}
            onChange={(event) =>
              setDraft({
                ...draft,
                text: event.currentTarget.value,
                edited: true,
              })
            }
          />
          <p className="hint">只在本機驗證，不覆寫原始回覆，也不聯絡 Codex。</p>
          <label htmlFor="recovery-file">載入 JSON 檔</label>
          <input
            id="recovery-file"
            type="file"
            accept="application/json,.json"
            className="file-input w-full min-h-11"
            disabled={working}
            onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (file) void load(file);
            }}
          />
          <button
            className="btn btn-primary min-h-11 justify-self-start"
            type="submit"
            disabled={working || !draft.text}
          >
            驗證並匯入
          </button>
        </form>
      )}
    </section>
  );
}
