import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createRoot } from "react-dom/client";
import { timestamp } from "./library";
import { sectionNames, claimNames } from "./section-names";
import {
  listing,
  read,
  type Labels,
  type Content,
  type Page,
  type Version,
} from "./reader-api";
import "./style.css";

type Session = { token: string; expire: (seconds: number) => void };

function Load<T>({
  session,
  path,
  children,
}: {
  session: Session;
  path: string;
  children: (data: T) => ReactNode;
}) {
  const [value, setValue] = useState<T | null>();
  const [attempt, setAttempt] = useState(0);
  const { token, expire } = session;
  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([
      controller.signal,
      AbortSignal.timeout(20000),
    ]);
    void read<T>(token, path, signal, expire).then(
      (data) => {
        if (!controller.signal.aborted) setValue(() => data);
      },
      () => {
        if (!controller.signal.aborted) setValue(null);
      },
    );
    return () => controller.abort();
  }, [token, path, expire, attempt]);
  if (value === undefined)
    return (
      <p role="status" className="notice">
        正在讀取…
      </p>
    );
  if (value === null)
    return (
      <div role="alert" className="notice">
        無法讀取，請確認連線或單集是否已撤回。{" "}
        <button
          className="btn"
          onClick={() => {
            setValue(undefined);
            setAttempt(attempt + 1);
          }}
        >
          重試
        </button>
      </div>
    );
  return children(value);
}

function Text({ data }: { data: Content }) {
  const positions = new Map(
    data.segments?.map((s, i) => [s.id, { i, time: s.start }]),
  );
  return (
    <article className="reader-text">
      <p className="show">{data.show}</p>
      <h1 className="page-title">{data.title || "未命名單集"}</h1>
      <p className="hint">
        此版本不含音訊。
        {!data.segments
          ? "僅有摘要，引用已在發布端核對，無法跳至原文。"
          : !data.sections.length
            ? "此版本僅有逐字稿。"
            : "選取引文時間可跳至逐字稿。"}
      </p>
      <div
        className={
          data.segments && data.sections.length ? "reader-columns" : ""
        }
      >
        {data.sections.length > 0 && (
          <div>
            {data.sections.map((section) => (
              <section key={section.id}>
                <h2>{sectionNames.get(section.id) ?? section.id}</h2>
                {section.entries.map((row, index) => (
                  <div key={index} className="mb-5">
                    {row.verification_status && (
                      <p className="show">
                        {claimNames.get(row.verification_status) ?? "未查證"}{" "}
                        {row.speaker}
                      </p>
                    )}
                    <p className="whitespace-pre-wrap">{row.text}</p>
                    {row.translation && (
                      <p className="annotation">AI 翻譯 · {row.translation}</p>
                    )}
                    {row.ai_context && (
                      <p className="annotation">AI 補充 · {row.ai_context}</p>
                    )}
                    {row.segment_ids.map((id) => {
                      const pos = positions.get(id);
                      return (
                        pos && (
                          <button
                            key={id}
                            className="link mr-3 min-h-11 min-w-11 font-mono"
                            aria-label={"跳至原文 " + timestamp(pos.time)}
                            onClick={() => {
                              const el = document.getElementById(
                                "line-" + pos.i,
                              );
                              el?.focus();
                              el?.scrollIntoView({ block: "center" });
                            }}
                          >
                            {timestamp(pos.time)}
                          </button>
                        )
                      );
                    })}
                  </div>
                ))}
              </section>
            ))}
          </div>
        )}
        {data.segments && (
          <section>
            <h2>逐字稿</h2>
            {data.segments.map((s, i) => (
              <p
                key={s.id}
                tabIndex={-1}
                id={"line-" + i}
                className="mb-5 rounded p-2 focus:bg-base-200 focus:outline-2 focus:outline-accent"
              >
                <span className="mr-3 font-mono text-sm text-accent">
                  {timestamp(s.start)}
                </span>
                {s.text}
              </p>
            ))}
          </section>
        )}
      </div>
    </article>
  );
}

function Issue({ session, id }: { session: Session; id: string }) {
  const [pages, setPages] = useState([""]);
  const [selected, setSelected] = useState("");
  const root = "/" + id;
  const path = root + "?before=" + (pages.at(-1) || "0");
  return (
    <Load<Page<Version>> session={session} key={path} path={path}>
      {(versions) => {
        const current = selected || versions.items[0]?.id;
        if (!current) return <p role="alert">沒有可閱讀的版本。</p>;
        return (
          <>
            <div className="my-5 flex flex-wrap items-center gap-3">
              <label htmlFor="version">發布版本</label>
              <select
                id="version"
                className="select min-h-11 max-w-full"
                value={current}
                onChange={(e) => setSelected(e.target.value)}
              >
                {versions.items.map((v) => (
                  <option key={v.id} value={v.id}>
                    {new Date(v.created).toLocaleString("zh-TW")} ·{" "}
                    {v.id.slice(0, 8)}
                  </option>
                ))}
              </select>
              {pages.length > 1 && (
                <button
                  className="btn"
                  onClick={() => {
                    setSelected("");
                    setPages(pages.slice(0, -1));
                  }}
                >
                  較新版本
                </button>
              )}
              {versions.next && (
                <button
                  className="btn"
                  onClick={() => {
                    setSelected("");
                    setPages([...pages, versions.next!]);
                  }}
                >
                  較早版本
                </button>
              )}
            </div>
            <Load<Content>
              session={session}
              path={root + "/" + current}
              key={current}
            >
              {(data) =>
                data.id === current ? (
                  <Text data={data} />
                ) : (
                  <p role="alert">版本不符，請重新開啟單集。</p>
                )
              }
            </Load>
          </>
        );
      }}
    </Load>
  );
}

function Library({ session }: { session: Session }) {
  const [returnTo, setReturnTo] = useState("");
  const [episode, setEpisode] = useState("");
  const [query, setQuery] = useState("");
  const [term, setTerm] = useState("");
  const [pages, setPages] = useState([""]);
  const [refresh, setRefresh] = useState(0);
  const path = listing(query, pages.at(-1) ?? "");
  return episode ? (
    <>
      <button
        autoFocus
        className="btn my-4"
        onClick={() => {
          setReturnTo(episode);
          setEpisode("");
        }}
      >
        ← 返回單集庫
      </button>
      <Issue id={episode} session={session} />
    </>
  ) : (
    <>
      <h1 className="page-title">私人單集庫</h1>
      <form
        role="search"
        className="mb-8 flex flex-wrap gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          setReturnTo("");
          setQuery(term.trim());
          setPages([""]);
          setRefresh(refresh + 1);
        }}
      >
        <input
          type="search"
          aria-label="標題或節目名稱"
          className="input min-h-11 min-w-0 flex-1"
          placeholder="標題或節目名稱"
          maxLength={120}
          value={term}
          onChange={(e) => setTerm(e.target.value)}
        />
        <button className="btn btn-primary min-h-11">搜尋</button>
      </form>
      <Load<Page<Labels>>
        session={session}
        path={path}
        key={path + ":" + refresh}
      >
        {(data) => (
          <>
            {!data.items.length && (
              <p role="status">
                {query
                  ? "找不到相符單集，請更換關鍵字。"
                  : "目前尚無已發布的單集。"}
              </p>
            )}
            <ul className="episode-list">
              {data.items.map((row) => (
                <li key={row.id}>
                  <button
                    className="episode-link flex w-full items-center justify-between gap-4 text-left"
                    autoFocus={returnTo === row.id}
                    onClick={() => setEpisode(row.id)}
                  >
                    <span className="min-w-0">
                      <span className="show block">{row.show}</span>
                      <span className="episode-title">
                        {row.title || "未命名單集"}
                      </span>
                    </span>
                    <span aria-hidden="true" className="text-primary">
                      →
                    </span>
                  </button>
                </li>
              ))}
            </ul>
            <nav
              aria-label="分頁"
              className="my-6 flex items-center justify-between gap-2"
            >
              <button
                className="btn"
                disabled={pages.length === 1}
                onClick={() => setPages(pages.slice(0, -1))}
              >
                上一頁
              </button>
              <span>第 {pages.length} 頁</span>
              <button
                className="btn"
                disabled={!data.next}
                onClick={() => data.next && setPages([...pages, data.next])}
              >
                下一頁
              </button>
            </nav>
          </>
        )}
      </Load>
    </>
  );
}

function Reader() {
  const [token, setToken] = useState("");
  const [message, setMessage] = useState("");
  const timeout = useRef<number | undefined>(undefined);
  const close = useCallback((reason: string) => {
    window.clearTimeout(timeout.current);
    setToken("");
    setMessage(reason);
  }, []);
  const expire = useCallback(
    (seconds: number) => {
      window.clearTimeout(timeout.current);
      const deny = () => close("閱讀憑證無效或已到期，請重新登入。");
      if (seconds === 0) deny();
      else
        timeout.current = window.setTimeout(
          deny,
          Math.min(seconds, 86400) * 1000,
        );
    },
    [close],
  );
  useEffect(() => {
    const hide = () => close("");
    window.addEventListener("pagehide", hide);
    return () => {
      window.removeEventListener("pagehide", hide);
      window.clearTimeout(timeout.current);
    };
  }, [close]);
  return (
    <>
      <header className="masthead">
        <div className="frame flex items-center justify-between py-2">
          <strong className="brand">AutoPodcast</strong>
          {token && (
            <button className="btn min-h-11" onClick={() => close("已登出。")}>
              登出
            </button>
          )}
        </div>
      </header>
      <main className="frame reader pb-16">
        {token ? (
          <Library session={{ token, expire }} />
        ) : (
          <form
            className="mx-auto mt-16 max-w-md"
            onSubmit={(e) => {
              e.preventDefault();
              const credential = String(
                new FormData(e.currentTarget).get("credential"),
              ).trim();
              setToken(credential);
              setMessage("");
            }}
          >
            <h1 className="page-title">私人閱讀室</h1>
            <p className="hint mb-8">
              閱讀已發布的摘要與逐字稿。重新整理頁面後需再次登入。
            </p>
            <label className="block" htmlFor="credential">
              閱讀憑證
            </label>
            <input
              className="input my-3 min-h-12 w-full"
              id="credential"
              name="credential"
              type="password"
              autoComplete="current-password"
              required
              pattern="[a-zA-Z0-9_\-]{43,128}"
            />
            <button className="btn btn-primary min-h-12 w-full">
              開啟單集庫
            </button>
            <p className="notice" role="status">
              {message}
            </p>
          </form>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<Reader />);
