import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { EpisodePage } from "./episode-page";
import {
  episodes,
  get,
  stageLabel,
  type Episode,
  type ImportItem,
  type Selected,
} from "./library";
import "./style.css";

type Catalog = { items: Episode[]; inboxProblem: boolean; truncated: boolean };

async function loadCatalog(signal: AbortSignal): Promise<Catalog> {
  const [selected, config] = await Promise.all([
    get<Selected[]>("episodes.json", signal),
    get<{ enabled: boolean }>("import.json", signal),
  ]);
  type InboxCatalog = { items: ImportItem[]; truncated: boolean };
  let inbox: InboxCatalog | undefined;
  if (config.enabled) {
    try {
      inbox = await get<InboxCatalog>("imports.json", signal);
    } catch (error) {
      if (signal.aborted) throw error;
    }
  }
  return {
    items: episodes(selected, inbox?.items ?? []),
    inboxProblem: config.enabled && !inbox,
    truncated: inbox?.truncated ?? false,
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
      {catalog.truncated && (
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
            還沒有單集。到原生預覽匯入音檔，或啟動時指定已完成的工作區。
          </p>
        )
      )}
    </>
  );
}

function App() {
  const [route, setRoute] = useState(() => window.location.hash.slice(1));
  const [catalog, setCatalog] = useState<Catalog | "error" | null>(null);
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
    void loadCatalog(controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setCatalog(data);
      },
      () => {
        if (!controller.signal.aborted) setCatalog("error");
      },
    );
    return () => controller.abort();
  }, []);
  const item =
    catalog && catalog !== "error"
      ? catalog.items.find((row) => row.key === route)
      : undefined;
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
        {catalog === null ? (
          <p className="notice" role="status">
            正在讀取單集庫…
          </p>
        ) : catalog === "error" ? (
          <p className="notice" role="alert">
            無法讀取單集庫。請重新整理後再試。
          </p>
        ) : route ? (
          item ? (
            <EpisodePage key={item.key} item={item} />
          ) : (
            <p className="notice">找不到這個單集，或它不在本次預覽清單中。</p>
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
