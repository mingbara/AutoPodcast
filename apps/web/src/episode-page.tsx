import { useEffect, useRef, useState } from "react";
import {
  get,
  timestamp,
  waitingForSummary,
  type Episode,
  type Preview,
  type Segment,
} from "./library";

const sectionNames = new Map(
  Object.entries({
    tldr: "速讀",
    executive_summary: "摘要",
    detailed_summary: "詳細整理",
    key_points: "重點",
    references: "參考",
    critical_analysis: "分析",
    actionable_insights: "行動建議",
    open_questions: "待釐清問題",
    chapters: "章節",
    concepts: "概念",
    claims: "主張",
    quotes: "原文引文",
  }),
);
const claimNames = new Map(
  Object.entries({
    speaker_claim: "講者主張",
    unverified: "未查證",
    inference: "推論",
  }),
);

type Result = { data: Preview } | { message: string; error?: boolean };

async function readEpisode(
  item: Episode,
  signal: AbortSignal,
): Promise<Result> {
  if (item.state !== undefined) {
    const { next } = await get<{ next: string }>(
      `${item.endpoint}/summary`,
      signal,
    );
    if (next !== "export") return { message: waitingForSummary(next) };
  }
  const data = await get<Preview>(`${item.endpoint}/data`, signal);
  if (data.version !== 1) throw new Error("Unexpected preview version");
  return { data };
}

export function EpisodePage({ item }: { item: Episode }) {
  const [result, setResult] = useState<Result>();
  useEffect(() => {
    const controller = new AbortController();
    void readEpisode(item, controller.signal).then(
      (value) => {
        if (!controller.signal.aborted) setResult(value);
      },
      () => {
        if (!controller.signal.aborted)
          setResult({
            message: "暫時無法讀取單集，請重新整理後再試",
            error: true,
          });
      },
    );
    return () => controller.abort();
  }, [item]);
  if (!result)
    return (
      <p className="notice" role="status">
        正在讀取單集…
      </p>
    );
  if ("data" in result)
    return <Playback data={result.data} endpoint={item.endpoint} />;
  return (
    <p className="notice" role={result.error ? "alert" : undefined}>
      {result.message}。
      {!result.error && (
        <>
          需要繼續處理時，請到
          <a className="link" href="../">
            原生預覽
          </a>
          。
        </>
      )}
    </p>
  );
}

// Same tab-scoped preference as the native preview, without storing episode data.
const timestampPreference = "autopodcast-summary-timestamps";

function Playback({ data, endpoint }: { data: Preview; endpoint: string }) {
  const audio = useRef<HTMLAudioElement>(null);
  const pendingSeek = useRef<number | null>(null);
  const [selected, setSelected] = useState<string>();
  const [mediaProblem, setMediaProblem] = useState(false);
  const [showTimestamps, setShowTimestamps] = useState(() => {
    try {
      return sessionStorage.getItem(timestampPreference) === "on";
    } catch {
      return false;
    }
  });

  function changeTimestamps(visible: boolean) {
    setShowTimestamps(visible);
    try {
      sessionStorage.setItem(timestampPreference, visible ? "on" : "off");
    } catch {
      // The switch still works for this episode when browser storage is unavailable.
    }
  }
  const segments = new Map(
    data.segments.map((segment) => [segment.id, segment]),
  );

  function seek(segment: Segment, reveal: boolean) {
    setSelected(segment.id);
    const player = audio.current;
    const seconds = segment.start_ms / 1000;
    if (player && player.readyState >= 1) {
      pendingSeek.current = null;
      player.currentTime = seconds;
    } else {
      pendingSeek.current = seconds;
    }
    if (reveal) {
      const row = document.getElementById(`raw-${segment.id}`);
      row?.querySelector("button")?.focus({ preventScroll: true });
      row?.scrollIntoView({ block: "nearest" });
    }
  }

  function applySeek() {
    if (audio.current && pendingSeek.current !== null) {
      audio.current.currentTime = pendingSeek.current;
      pendingSeek.current = null;
    }
  }

  return (
    <>
      {data.labels.show && <p className="show">{data.labels.show}</p>}
      <div className="studio">
        <svg
          aria-hidden="true"
          className="signal"
          viewBox="0 0 210 42"
          fill="none"
        >
          <path
            d="M0 21h24l7-6 8 12 10-19 10 25 11-12h11l8-6 8 12 10-22 12 32 13-16h10l10-8 10 16 10-8h38"
            stroke="currentColor"
            strokeWidth="2"
          />
        </svg>
        <audio
          className="w-full"
          ref={audio}
          src={`../${endpoint}/audio`}
          controls
          preload="metadata"
          aria-label="單集音訊"
          onLoadedMetadata={applySeek}
          onError={() => setMediaProblem(true)}
        />
        {mediaProblem && <p role="alert">無法載入音訊。請重新整理後再試。</p>}
      </div>
      <div className="reading grid min-w-0 gap-8 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <section aria-labelledby="summary-heading" className="min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-x-4">
            <h2 id="summary-heading">摘要</h2>
            <label className="inline-flex min-h-11 cursor-pointer items-center gap-2 text-sm">
              <input
                type="checkbox"
                role="switch"
                className="toggle toggle-primary"
                checked={showTimestamps}
                onChange={(event) =>
                  changeTimestamps(event.currentTarget.checked)
                }
              />
              顯示摘要時間點
            </label>
          </div>
          {showTimestamps && (
            <p className="hint">點時間會跳到對應的原音視窗，不會自動播放。</p>
          )}
          {data.sections.map((section) => (
            <section className="group" key={section.id}>
              <h3>{sectionNames.get(section.id) ?? section.id}</h3>
              {section.entries.map((entry, index) => (
                <article className="entry" key={index}>
                  {entry.verification_status && (
                    <p className="annotation">
                      {claimNames.get(entry.verification_status) ?? "未查證"}
                      {entry.speaker && ` · ${entry.speaker}`}
                    </p>
                  )}
                  <p>{entry.text}</p>
                  {entry.ai_context && (
                    <p className="annotation">AI 補充：{entry.ai_context}</p>
                  )}
                  {showTimestamps && (
                    <div className="flex flex-wrap gap-2">
                      {entry.segment_ids.map((id) => {
                        const segment = segments.get(id);
                        return (
                          segment && (
                            <TimeButton
                              key={id}
                              segment={segment}
                              onClick={() => seek(segment, true)}
                            />
                          )
                        );
                      })}
                    </div>
                  )}
                </article>
              ))}
            </section>
          ))}
        </section>
        <section aria-labelledby="transcript-heading" className="min-w-0">
          <h2 id="transcript-heading">原始逐字稿</h2>
          <p className="hint">時間標示是轉錄視窗，不是詞級時間。</p>
          <ol className="segments">
            {data.segments.map((segment) => (
              <li
                id={`raw-${segment.id}`}
                key={segment.id}
                aria-current={selected === segment.id ? "true" : undefined}
              >
                <TimeButton
                  segment={segment}
                  onClick={() => seek(segment, false)}
                />
                <p>{segment.raw_text}</p>
              </li>
            ))}
          </ol>
        </section>
      </div>
    </>
  );
}

function TimeButton({
  segment,
  onClick,
}: {
  segment: Segment;
  onClick: () => void;
}) {
  const time = timestamp(segment.start_ms);
  return (
    <button
      className="btn btn-outline btn-primary min-h-11 tabular-nums"
      type="button"
      onClick={onClick}
      aria-label={`跳到 ${time}`}
    >
      {time}
    </button>
  );
}
