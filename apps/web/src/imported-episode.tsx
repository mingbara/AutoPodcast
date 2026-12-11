import { useEffect, useState } from "react";
import { SummaryPanel, type SendSummary } from "./summary-panel";
import { get, stageLabel, type Episode } from "./library";
import {
  jobControl,
  readInbox,
  transcriptText,
  type Inbox,
} from "./local-jobs";
import type { JobWrite } from "./use-job-writes";
import type { SummaryWrite } from "./use-summary-send";

const controls = "btn btn-outline btn-primary min-h-11";

export function ImportedEpisode({
  item,
  workspace,
  initial,
  write,
  onAction,
  summaryWrite,
  summarySending,
  onSendSummary,
}: {
  item: Episode;
  workspace: string;
  initial: Inbox;
  write?: JobWrite;
  onAction: (workspace: string, action: "start" | "pause") => Promise<void>;
  summaryWrite?: SummaryWrite;
  summarySending: boolean;
  onSendSummary: SendSummary;
}) {
  const [snapshot, setSnapshot] = useState<{
    inbox: Inbox;
    source: Inbox;
    write?: JobWrite;
  }>();
  const [stale, setStale] = useState(false);
  const current = snapshot?.source === initial ? snapshot : undefined;
  const inbox = current?.inbox ?? initial;
  const row = inbox.items.find((entry) => entry.workspace === workspace);
  const state = row?.state ?? "unavailable";
  const control = jobControl(state, inbox.can_transcribe, inbox.active);
  const blocked =
    stale ||
    (write !== undefined &&
      (write.phase !== "done" || write !== current?.write));

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let reading = false;
    let failures = 0;
    async function check() {
      if (reading || document.hidden) return;
      clearTimeout(timer);
      reading = true;
      try {
        const signal = AbortSignal.any([
          controller.signal,
          AbortSignal.timeout(10_000),
        ]);
        const value = await readInbox(signal, workspace);
        if (controller.signal.aborted) return;
        failures = 0;
        setSnapshot({ inbox: value, source: initial, write });
        setStale(false);
        if (value.active) timer = setTimeout(() => void check(), 2500);
      } catch {
        if (!controller.signal.aborted) {
          setStale(true);
          if (failures < 3)
            timer = setTimeout(() => void check(), 1250 * 2 ** failures++);
        }
      } finally {
        reading = false;
      }
    }
    const refresh = () => {
      failures = 0;
      void check();
    };
    if (initial.active || write) refresh();
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      controller.abort();
      clearTimeout(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [workspace, initial, write]);

  return (
    <>
      <section className="work-panel" aria-labelledby="transcription-heading">
        <h2 id="transcription-heading">本機轉錄</h2>
        <p className="hint" role="status">
          {state === "stopping"
            ? "正在暫停；會先完成並保存目前的音訊視窗。"
            : `${stageLabel(state)}。`}
        </p>
        {control && (
          <button
            className={controls}
            type="button"
            disabled={control.disabled || blocked}
            onClick={() => void onAction(workspace, control.action)}
          >
            {control.label}
          </button>
        )}
        {control?.action === "start" && !inbox.can_transcribe && (
          <p className="hint">
            啟動預覽時指定已安裝的 X-ASR 模型（--model-dir），即可在本機轉錄。
          </p>
        )}
        {control?.action === "start" && inbox.active && (
          <p className="hint">另有本機轉錄正在處理；完成或暫停後可繼續。</p>
        )}
        {write && (
          <p className="notice" role="status">
            {write.message}
          </p>
        )}
        {stale && (
          <p className="hint" role="alert">
            暫時無法更新本機狀態；確認狀態前無法繼續操作。
          </p>
        )}
        {row?.downloads?.includes("json") && (
          <TranscriptFiles endpoint={item.endpoint} />
        )}
      </section>
      {(state === "ready" || state === "busy") && (
        <SummaryPanel
          item={item}
          workspace={workspace}
          write={summaryWrite}
          sending={summarySending}
          onSend={onSendSummary}
        />
      )}
    </>
  );
}

function TranscriptFiles({ endpoint }: { endpoint: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-3">
      <div className="flex flex-wrap gap-2">
        <button
          className={controls}
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
        >
          {open ? "收起逐字稿" : "查看逐字稿"}
        </button>
        <Download endpoint={endpoint} kind="json" />
      </div>
      {open && <TranscriptText endpoint={endpoint} />}
    </div>
  );
}

function Download({ endpoint, kind }: { endpoint: string; kind: string }) {
  return (
    <a
      className={controls}
      href={`../${endpoint}/${kind}`}
      download={`transcript.${kind}`}
    >
      下載 {kind.toUpperCase()}
    </a>
  );
}

const subtitleKinds = ["srt", "vtt"];

function TranscriptText({ endpoint }: { endpoint: string }) {
  const [text, setText] = useState<string | null>();
  const [subtitles, setSubtitles] = useState<string[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void get<unknown>(`${endpoint}/json`, signal)
      .then(transcriptText)
      .then(
        (value) => {
          if (!signal.aborted) setText(value);
        },
        () => {
          if (!signal.aborted) setText(null);
        },
      );
    void Promise.all(
      subtitleKinds.map(async (kind) => {
        try {
          const result = await fetch(`../${endpoint}/${kind}`, {
            method: "HEAD",
            signal,
          });
          return result.ok ? kind : null;
        } catch {
          return null;
        }
      }),
    ).then((kinds) => {
      if (!signal.aborted) setSubtitles(kinds.filter((kind) => kind !== null));
    });
    return () => controller.abort();
  }, [endpoint]);
  if (text === undefined)
    return (
      <p className="hint" role="status">
        正在讀取逐字稿…
      </p>
    );
  if (text === null)
    return (
      <p className="hint" role="alert">
        無法讀取逐字稿。請重新整理。
      </p>
    );
  return (
    <>
      <pre
        className="saved-transcript"
        aria-label="已保存的逐字稿"
        tabIndex={0}
      >
        {text}
      </pre>
      <div className="flex flex-wrap gap-2">
        {subtitles.map((kind) => (
          <Download key={kind} endpoint={endpoint} kind={kind} />
        ))}
      </div>
    </>
  );
}
