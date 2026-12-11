import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { EpisodePage } from "./episode-page";
import { ImportForm } from "./import-form";
import { ImportedEpisode } from "./imported-episode";
import {
  episodes,
  get,
  importFromRoute,
  stageLabel,
  type Episode,
  type Selected,
} from "./library";
import { readInbox, type Inbox } from "./local-jobs";
import { useJobWrites } from "./use-job-writes";
import { useSummarySend } from "./use-summary-send";
import "./style.css";

type Catalog = {
  items: Episode[];
  inboxProblem: boolean;
  inbox?: Inbox;
  limit?: number;
  lookup?: string;
};

async function loadCatalog(
  signal: AbortSignal,
  lookup?: string,
): Promise<Catalog> {
  const [selected, config] = await Promise.all([
    get<Selected[]>("episodes.json", signal),
    get<{ enabled: boolean; max_bytes: number | null }>("import.json", signal),
  ]);
  let inbox: Inbox | undefined;
  if (config.enabled) {
    try {
      inbox = await readInbox(signal, lookup);
    } catch (error) {
      if (signal.aborted) throw error;
    }
  }
  return {
    items: episodes(selected, inbox?.items ?? []),
    inboxProblem: config.enabled && !inbox,
    inbox,
    lookup,
    limit:
      config.enabled &&
      config.max_bytes &&
      Number.isSafeInteger(config.max_bytes) &&
      config.max_bytes > 0
        ? config.max_bytes
        : undefined,
  };
}

function Library({ catalog }: { catalog: Catalog }) {
  return (
    <>
      {catalog.inboxProblem && (
        <p className="notice" role="status">
          目前無法讀取匯入清單。請重新整理後再試。
        </p>
      )}
      {catalog.inbox?.truncated && (
        <p className="notice">
          匯入清單已達顯示上限。可在原生預覽用工作區名稱找其他單集。
        </p>
      )}
      {catalog.items.length ? (
        <ul className="episode-list">
          {catalog.items.map((item) => (
            <li key={item.key}>
              <a
                className="episode-link flex flex-wrap items-center justify-between gap-x-5 gap-y-1"
                href={`#${item.key}`}
              >
                <span className="min-w-0">
                  <span className="episode-title">{item.title}</span>
                  {item.show && <span className="show block">{item.show}</span>}
                </span>
                <span className="badge badge-outline">
                  {stageLabel(item.state)}
                </span>
              </a>
            </li>
          ))}
        </ul>
      ) : (
        !catalog.inboxProblem && (
          <p className="notice">
            還沒有單集。
            {!catalog.limit && "啟動時可指定已完成的工作區或私有匯入目錄。"}
          </p>
        )
      )}
    </>
  );
}

function App() {
  const [route, setRoute] = useState(() => window.location.hash.slice(1));
  const [catalog, setCatalog] = useState<Catalog>();
  const [failedLookup, setFailedLookup] = useState<string>();
  const [revision, setRevision] = useState(0);
  const { writes, run } = useJobWrites();
  const summaries = useSummarySend();
  const lookup = importFromRoute(route);
  const heading = useRef<HTMLHeadingElement>(null);
  const focusedRoute = useRef(route);
  useEffect(() => {
    const onNavigate = () => setRoute(window.location.hash.slice(1));
    window.addEventListener("hashchange", onNavigate);
    return () => window.removeEventListener("hashchange", onNavigate);
  }, []);
  useEffect(() => {
    if (focusedRoute.current !== route) {
      focusedRoute.current = route;
      heading.current?.focus();
    }
  }, [route]);
  useEffect(() => {
    const controller = new AbortController();
    void loadCatalog(controller.signal, lookup).then(
      (data) => {
        if (controller.signal.aborted) return;
        setFailedLookup(undefined);
        setCatalog((previous) =>
          data.inboxProblem && previous && previous.lookup === lookup
            ? { ...previous, inboxProblem: true }
            : data,
        );
      },
      () => {
        if (!controller.signal.aborted) setFailedLookup(lookup ?? "");
      },
    );
    return () => controller.abort();
  }, [lookup, revision]);
  const item = catalog?.items.find((row) => row.key === route);
  const failed = failedLookup === (lookup ?? "");
  return (
    <>
      <header className="masthead">
        <div className="frame flex min-h-16 flex-wrap items-center justify-between gap-x-4">
          <a className="brand" href="#">
            AutoPodcast
          </a>
          <div className="flex flex-wrap gap-x-2">
            <button
              className="btn btn-ghost min-h-11"
              type="button"
              onClick={() => window.location.reload()}
            >
              重新整理
            </button>
            <a className="btn btn-ghost min-h-11" href="../">
              原生預覽
            </a>
          </div>
        </div>
      </header>
      <main className="frame py-8 md:py-12">
        {route && (
          <a className="return-link inline-flex min-h-11 items-center" href="#">
            ← 回單集庫
          </a>
        )}
        <h1 className="page-title" ref={heading} tabIndex={-1}>
          {route ? (item?.title ?? "單集") : "單集庫"}
        </h1>
        {catalog?.limit && (
          <div hidden={!!route}>
            <ImportForm
              limit={catalog.limit}
              onSaved={() => setRevision((value) => value + 1)}
            />
          </div>
        )}
        {failed && (
          <p className="notice" role="alert">
            無法更新單集庫。請重新整理後再試。
          </p>
        )}
        {!catalog ? (
          !failed && (
            <p className="notice" role="status">
              正在讀取單集庫…
            </p>
          )
        ) : route ? (
          lookup && catalog.lookup !== lookup ? (
            !failed && (
              <p className="notice" role="status">
                正在讀取本機單集…
              </p>
            )
          ) : item ? (
            lookup && catalog.inbox ? (
              <ImportedEpisode
                key={item.key}
                item={item}
                workspace={lookup}
                initial={catalog.inbox}
                write={writes.get(lookup)}
                onAction={run}
                summaryWrite={summaries.writes.get(lookup)}
                summarySending={summaries.sending}
                onSendSummary={summaries.send}
              />
            ) : (
              <EpisodePage key={item.key} item={item} />
            )
          ) : (
            <p className="notice">
              找不到這個單集，或暫時無法讀取。請重新整理後再試。
            </p>
          )
        ) : (
          <Library catalog={catalog} />
        )}
      </main>
    </>
  );
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<App />);
