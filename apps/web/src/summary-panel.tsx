import { useEffect, useRef, useState, type SubmitEvent } from "react";
import { EpisodePage } from "./episode-page";
import { get, waitingForSummary, type Episode } from "./library";
import { isReviewStage } from "./recovery-api";
import { RecoveryPanel } from "./recovery-panel";
import {
  actionable,
  readApproval,
  readSummaryStatus,
  scopeMatches,
  speedLabel,
  stageLabel,
  summaryPost,
  usageCounts,
  type Approval,
  type SummaryStatus,
  type Usage,
} from "./summary-api";
import type { SummaryWrite } from "./use-summary-send";

const button = "btn btn-outline btn-primary min-h-11";
const scopeText = {
  direct: "整集單一 chunk 的原始逐字稿、任務資料、提示與 schema",
  map: "這一個 chunk 的原始逐字稿、任務資料、提示與 schema",
  reduce: "已驗證的分段摘要、引用的原始逐字稿、任務資料、提示與 schema",
};
const receiptState = new Map([
  ["response_received", "已收到回覆"],
  ["delivery_unknown", "送達狀態不明"],
  ["failed", "請求未完成"],
  ["started", "未有完成紀錄"],
]);

export type SendSummary = (
  workspace: string,
  scope: Approval,
  includedOnly: boolean,
) => Promise<void>;

export function SummaryPanel({
  item,
  workspace,
  write,
  sending,
  onSend,
}: {
  item: Episode;
  workspace: string;
  write?: SummaryWrite;
  sending: boolean;
  onSend: SendSummary;
}) {
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState<{
    data: SummaryStatus | null;
    revision: number;
    write?: SummaryWrite;
    reconciling?: boolean;
  }>();
  const { endpoint } = item;
  const current =
    snapshot?.revision === revision && snapshot.write === write
      ? snapshot
      : undefined;
  const status = current?.data;
  useEffect(() => {
    if (write?.phase === "sending") return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    let sameStageReads = 0;
    let sawRunning = false;
    async function refresh() {
      try {
        const signal = AbortSignal.any([
          controller.signal,
          AbortSignal.timeout(10_000),
        ]);
        const data = readSummaryStatus(
          await get<unknown>(`${endpoint}/summary`, signal),
        );
        if (controller.signal.aborted) return;
        failures = 0;
        if (data.next === "running") sawRunning = true;
        const reconciling =
          !!write?.submitted &&
          !sawRunning &&
          data.next === write.submitted.stage &&
          data.chunk === write.submitted.chunk;
        setSnapshot({ data, revision, write, reconciling });
        if (data.next === "running" || (reconciling && sameStageReads++ < 3)) {
          timer = setTimeout(() => void refresh(), 2000);
        }
      } catch {
        if (controller.signal.aborted) return;
        setSnapshot({ data: null, revision, write });
        if (failures < 3)
          timer = setTimeout(() => void refresh(), 1000 * 2 ** failures++);
      }
    }
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [endpoint, revision, write]);

  const done = status?.next === "export";
  const stage = status?.next;
  const canPrepare =
    !!status &&
    (status.enabled || !!status.gateway_model) &&
    actionable(stage) &&
    !sending &&
    !current?.reconciling &&
    write?.phase !== "uncertain";
  const recoveryStage = isReviewStage(stage) ? stage : undefined;
  const refreshSummary = () => setRevision((n) => n + 1);
  let info = "正在讀取摘要狀態…";
  if (current && !status) info = "暫時無法讀取摘要狀態。";
  if (done) info = "摘要已驗證，可閱讀或下載筆記。";
  else if (actionable(stage) && status) {
    info =
      !status.enabled && !status.gateway_model
        ? "尚無已驗證的摘要。啟動預覽時加上 --gateway 或 --codex 才能送出。"
        : `下一步：${stageLabel(stage)}${stage === "map" ? ` · ${status.chunk}（已驗證 ${status.validated_maps}/${status.total_chunks}）` : ""}。`;
    if (status.attempt === "stopped") info += " 上次操作已停止。";
  } else if (stage)
    info =
      stage === "review_attempt"
        ? "先前送出結果不明，已停止。沒有可安全套用的保留回覆，不會重送。"
        : `${waitingForSummary(stage)}。`;
  if (write?.phase === "sending") info = "正在等待本機受理這次請求…";
  if (current?.reconciling)
    info =
      "本機已受理，尚未看到步驟更新。不會重送；若狀態未變，請重新整理頁面確認。";

  return (
    <>
      <section className="work-panel" aria-labelledby="summary-tools-heading">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="summary-tools-heading">摘要與筆記</h2>
          <button
            className="btn btn-ghost min-h-11"
            type="button"
            onClick={refreshSummary}
          >
            更新摘要狀態
          </button>
        </div>
        <p className="hint" role="status">
          {info}
        </p>
        {status?.episode_run && (
          <EpisodeRun
            key={status.episode_run.run_id}
            run={status.episode_run}
            endpoint={endpoint}
          />
        )}
        {status?.gateway_model &&
          stage === "map" &&
          status.total_chunks &&
          status.validated_maps !== undefined && (
            <div className="grid gap-1">
              <progress
                aria-label="已驗證的分段摘要"
                className="w-full accent-primary"
                max={status.total_chunks}
                value={status.validated_maps}
              />
              <p className="hint">
                預計還需 {status.total_chunks - status.validated_maps + 1}{" "}
                次請求，含最後一次合併。已驗證的分段會保留。
              </p>
            </div>
          )}
        {write && !done && !(write.phase === "accepted" && canPrepare) && (
          <p className="notice" role="status">
            {write.message}
          </p>
        )}
        {canPrepare && (
          <SummaryRequest
            key={`${stage}:${status.chunk}:${revision}`}
            status={status}
            endpoint={endpoint}
            send={(scope, included) => onSend(workspace, scope, included)}
          />
        )}
        <RecoveryPanel
          endpoint={endpoint}
          stage={recoveryStage}
          chunk={status?.chunk ?? null}
          revision={revision}
          onRestored={refreshSummary}
        />
        {done && (
          <a
            href={`../${endpoint}/note`}
            download="Podcast.md"
            className={button}
          >
            下載 Obsidian 筆記
          </a>
        )}
        {status?.gateway_totals && (
          <section
            className="summary-receipt wrap-anywhere"
            aria-labelledby="gateway-total-heading"
          >
            <h3 id="gateway-total-heading">本集 Gateway 累計用量</h3>
            {status.gateway_totals === "unavailable" ? (
              <p>無法核對本集收據，暫不顯示合計。</p>
            ) : (
              <>
                <p className="tabular-nums">
                  輸入 {status.gateway_totals.prompt_tokens ?? "未知"} · 輸出{" "}
                  {status.gateway_totals.completion_tokens ?? "未知"} · 合計{" "}
                  {status.gateway_totals.total_tokens ?? "未知"} tokens
                </p>
                <p className="hint">
                  依本機 {status.gateway_totals.receipts}{" "}
                  筆收據統計，請求累計耗時{" "}
                  {status.gateway_totals.duration_ms === undefined
                    ? "未知"
                    : `${BigInt(status.gateway_totals.duration_ms).toLocaleString("zh-TW")} 毫秒`}
                  ，實際費用請查閱帳單。
                </p>
              </>
            )}
          </section>
        )}
        {status?.gateway_usage && (
          <GatewayReceipt receipt={status.gateway_usage} />
        )}
        {(status?.usage ||
          (!status?.gateway_model && !status?.gateway_usage)) && (
          <UsageReceipt receipt={status?.usage} />
        )}
      </section>
      {done && <EpisodePage item={item} />}
    </>
  );
}

function EpisodeRun({
  run,
  endpoint,
}: {
  run: NonNullable<SummaryStatus["episode_run"]>;
  endpoint: string;
}) {
  const [state, setState] = useState<
    "ready" | "pending" | "stopped" | "unknown"
  >("ready");
  const stopping = run.stopping || state === "stopped";
  async function stop() {
    setState("pending");
    try {
      const response = await summaryPost(endpoint, "stop-summary", {
        run_id: run.run_id,
      });
      setState(response.status === 202 ? "stopped" : "unknown");
    } catch {
      setState("unknown");
    }
  }
  return (
    <div className="grid gap-2 py-2">
      <p role="status">
        {stopping ? "正在停止，會先保存目前的結果。" : "整集摘要執行中。"}已驗證{" "}
        {run.completed} / {run.total} 筆請求。
      </p>
      <progress
        className="w-full accent-primary"
        aria-label="整集請求進度"
        max={run.total}
        value={run.completed}
      />
      <button
        type="button"
        className={button + " justify-self-start"}
        disabled={stopping || state === "pending"}
        onClick={() => void stop()}
      >
        停止後續請求
      </button>
      {state === "unknown" && !stopping && (
        <p role="alert">未能確認停止，請更新摘要狀態。</p>
      )}
    </div>
  );
}

function GatewayReceipt({
  receipt,
}: {
  receipt: NonNullable<SummaryStatus["gateway_usage"]>;
}) {
  const tokens = receipt.tokens;
  return (
    <section
      className="summary-receipt wrap-anywhere"
      aria-labelledby="gateway-usage-heading"
    >
      <h3 id="gateway-usage-heading">最近一筆 Gateway 用量</h3>
      {actionable(receipt.stage) ? (
        <>
          <p className="hint">
            {stageLabel(receipt.stage)} {receipt.chunk} ·{" "}
            {receipt.requested_model} ·{" "}
            {receiptState.get(receipt.state) ?? "狀態未知"}
            {typeof receipt.elapsed_ms === "number" &&
              ` · ${(receipt.elapsed_ms / 1000).toFixed(2)} 秒`}
          </p>
          <p>
            輸入 {tokens?.prompt_tokens ?? "未知"} · 輸出{" "}
            {tokens?.completion_tokens ?? "未知"} · 合計{" "}
            {tokens?.total_tokens ?? "未知"} tokens
          </p>
          <p className="hint">僅限本次請求，實際費用未知。</p>
        </>
      ) : (
        <p>無法讀取本機用量紀錄。</p>
      )}
    </section>
  );
}

function UsageReceipt({ receipt }: { receipt?: Usage | null }) {
  const unavailable = receipt?.state === "unavailable";
  return (
    <section className="summary-receipt" aria-labelledby="codex-usage-heading">
      <h3 id="codex-usage-heading">最近一筆 Codex 用量</h3>
      {receipt && !unavailable && actionable(receipt.stage) && (
        <p className="hint">
          {stageLabel(receipt.stage)}
          {receipt.chunk ? ` ${receipt.chunk}` : ""} · {receipt.requested_model}
          ／{receipt.effort}／{speedLabel(receipt.requested_speed)}
          {typeof receipt.elapsed_ms === "number" &&
            ` · ${(receipt.elapsed_ms / 1000).toFixed(2)} 秒`}{" "}
          · {receiptState.get(receipt.state) ?? "狀態未知"}
        </p>
      )}
      <p>
        {!receipt
          ? "沒有可顯示的用量紀錄。"
          : unavailable
            ? "無法讀取本機用量紀錄。"
            : (usageCounts(receipt.tokens) ??
              "未取得 token 數，不代表用量為 0。")}
      </p>
      {receipt && !unavailable && (
        <p className="hint">僅顯示一筆本機紀錄，不是整集總量或實際費用。</p>
      )}
    </section>
  );
}

function SummaryRequest({
  endpoint,
  status,
  send,
}: {
  endpoint: string;
  status: SummaryStatus;
  send: (scope: Approval, included: boolean) => Promise<void>;
}) {
  const [provider, setProvider] = useState(
    status.enabled ? "codex" : "gateway",
  );
  const gateway = provider === "gateway";
  const [whole, setWhole] = useState(false);
  const gatewayLabel = status.gateway_live
    ? "CLIProxyAPI 雲端傳送"
    : "離線模擬";
  const [model, setModel] = useState("");
  const [effort, setEffort] = useState("");
  const [scope, setScope] = useState<Approval>();
  const batch = scope?.provider === "gateway" ? scope.episode : undefined;
  const [included, setIncluded] = useState(false);
  const [working, setWorking] = useState(false);
  const [message, setMessage] = useState("");
  const inFlight = useRef(false);
  const consent = useRef<HTMLInputElement>(null);
  const previewButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (scope) consent.current?.focus();
  }, [scope]);
  function clear() {
    setScope(undefined);
    setIncluded(false);
  }
  async function prepare(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current) return;
    inFlight.current = true;
    setWorking(true);
    clear();
    setMessage("");
    try {
      const response = await summaryPost(
        endpoint,
        "prepare-summary",
        gateway
          ? {
              provider,
              model,
              gateway_live: status.gateway_live,
              ...(whole ? { whole_episode: true } : {}),
            }
          : {
              model: model.trim(),
              effort,
            },
      );
      if (response.status !== 200) throw new Error("Preview refused");
      const value = readApproval(
        await response.json(),
        model.trim(),
        gateway ? null : effort,
      );
      if (
        !scopeMatches(status, value) ||
        (gateway &&
          (value.provider !== "gateway" || Boolean(value.episode) !== whole))
      )
        throw new Error("The current scope changed");
      setScope(value);
    } catch {
      setMessage("無法準備這次請求，沒有送出。請更新摘要狀態。");
    } finally {
      inFlight.current = false;
      setWorking(false);
    }
  }

  async function confirm() {
    if (!scope || !included || inFlight.current || !scopeMatches(status, scope))
      return;
    inFlight.current = true;
    clear();
    try {
      await send(scope, included);
    } finally {
      inFlight.current = false;
    }
  }

  return (
    <>
      {gateway && status.gateway_estimate && (
        <section
          aria-label="整集預估"
          className="grid gap-1 border-s-2 border-primary ps-3 [overflow-wrap:anywhere]"
        >
          <h3>整集預估 · 從頭處理</h3>
          <p className="tabular-nums">
            逐字稿長度 {status.gateway_estimate.duration} ·{" "}
            {status.gateway_estimate.requests} 次請求 · 約{" "}
            {status.gateway_estimate.tokens.toLocaleString("zh-TW")} tokens
          </p>
          <p className="hint">
            GPT-6 Luna API 參考價約 US$
            {status.gateway_estimate.luna_reference_usd}。依 15
            分鐘英文樣本按時長推估，不代表訂閱扣額或實際帳單。
          </p>
        </section>
      )}
      <form onSubmit={prepare}>
        <fieldset
          disabled={working}
          className="grid min-w-0 items-end gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]"
        >
          {status.gateway_model && status.enabled && (
            <label className="grid min-w-0 gap-1 md:col-span-full">
              摘要服務
              <select
                className="select w-full min-h-11"
                value={provider}
                onChange={(e) => {
                  setProvider(e.currentTarget.value);
                  setWhole(false);
                  setModel("");
                  setEffort("");
                  clear();
                  setMessage("");
                }}
              >
                <option value="codex">OpenAI Codex</option>
                <option value="gateway">Gateway（{gatewayLabel}）</option>
              </select>
            </label>
          )}
          {gateway ? (
            <label className="grid min-w-0 gap-1 md:col-span-2">
              Gateway 模型（{gatewayLabel}）
              <select
                className="select w-full min-h-11"
                value={model}
                required
                onChange={(e) => {
                  setModel(e.currentTarget.value);
                  clear();
                }}
              >
                <option value="">請選取後端允許的模型</option>
                <option value={status.gateway_model ?? ""}>
                  {status.gateway_model}
                </option>
              </select>
            </label>
          ) : (
            <>
              {" "}
              <label className="grid min-w-0 gap-1">
                Codex 模型
                <input
                  className="input w-full min-h-11"
                  placeholder="例如 gpt-6-luna"
                  value={model}
                  maxLength={100}
                  onChange={(e) => {
                    setModel(e.currentTarget.value);
                    clear();
                  }}
                  required
                />
              </label>
              <label className="grid min-w-0 gap-1">
                推理強度
                <select
                  className="select w-full min-h-11"
                  value={effort}
                  onChange={(e) => {
                    setEffort(e.currentTarget.value);
                    clear();
                  }}
                  required
                >
                  <option value="">請選取</option>
                  {["low", "medium", "high", "xhigh"].map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </select>
              </label>
            </>
          )}
          {gateway && status.next === "map" && (
            <label className="flex min-h-11 items-center gap-2 md:col-span-full">
              <input
                type="checkbox"
                className="checkbox checkbox-primary shrink-0"
                checked={whole}
                onChange={(e) => {
                  setWhole(e.currentTarget.checked);
                  clear();
                  setMessage("");
                }}
              />
              一次授權本集剩餘分段與最後合併
            </label>
          )}
          <button ref={previewButton} className={button} type="submit">
            預覽要送出的內容
          </button>
        </fieldset>
      </form>
      {working && (
        <p className="hint" role="status">
          正在準備範圍，尚未送出…
        </p>
      )}
      {message && (
        <p className="notice" role="alert">
          {message}
        </p>
      )}
      {scope && scopeMatches(status, scope) && (
        <div className="summary-consent wrap-anywhere">
          <h3>{batch ? "確認整集授權範圍" : "確認本次資料範圍"}</h3>
          <p>
            {scope.provider === "gateway"
              ? scope.gateway_live
                ? "透過 CLIProxyAPI 送給 OpenAI Codex"
                : "Gateway 模擬傳輸範圍"
              : "送給 OpenAI Codex"}
            ：
            {batch
              ? "剩餘分段的原始逐字稿、任務資料、提示與 schema，最後合併時包含全部已驗證的分段摘要與引用原文"
              : scopeText[scope.stage]}
            {!batch && scope.chunk && `（${scope.chunk}）`}
            {scope.raw_segments !== undefined &&
              `，原始段落 ${scope.raw_segments} 個`}
            {scope.maps !== undefined && `，分段摘要 ${scope.maps} 份`}
            。不含音檔。
          </p>
          {scope.provider === "gateway" ? (
            <>
              <p>
                模型 {scope.model} ／ {scope.response_format}，
                {batch ? "第一筆" : "共"} {scope.bytes} bytes。
              </p>
              <p>
                {scope.gateway_live ? "本機代理" : "模擬目的地"}{" "}
                <code>{scope.endpoint}</code>
              </p>
              <p className="hint">
                {scope.gateway_live
                  ? "上述資料會傳至雲端。請確認代理版本為 v8.1.31，且不會重試或切換帳號與模型。"
                  : "本次不會連線。"}
                {batch
                  ? "請在五分鐘內確認。離開頁面仍會繼續，停止後會先完成已送出的請求。"
                  : "每次只授權一筆請求，五分鐘後失效。"}
              </p>
              {batch && (
                <p>
                  本次最多 {batch.chunks.length + 1} 筆請求，含{" "}
                  {batch.chunks.length} 個分段及一次合併。摘要語言{" "}
                  {batch.language}。續跑須重新授權。
                </p>
              )}
              <details>
                <summary className="cursor-pointer min-h-11 py-2">
                  檢查任務與請求雜湊
                </summary>
                <p>任務 {scope.task_id}</p>
                {batch && (
                  <>
                    <p>分段 {batch.chunks.join("、")}</p>
                    <p>逐字稿 SHA-256 {batch.transcript_hash}</p>
                  </>
                )}
                <p>
                  {batch ? "第一筆請求 " : ""}SHA-256 {scope.body_sha256}
                </p>
              </details>
            </>
          ) : (
            <>
              {" "}
              <p>
                模型 {scope.model}／{scope.effort}／{speedLabel(scope.speed)}
                ，共 {scope.bytes} bytes。只授權本次請求，範圍逾時須重新預覽。
              </p>
              <p className="hint">
                Codex 可存取整個可寫入的 Codex
                home，網路未限制目的地，也可能自行重新連線。應用程式無法確認帳戶費用。
              </p>
            </>
          )}
          <label className="flex min-h-11 items-center gap-2 py-1">
            <input
              type="checkbox"
              className="checkbox checkbox-primary shrink-0"
              ref={consent}
              checked={included}
              onChange={(e) => setIncluded(e.currentTarget.checked)}
            />
            {scope.provider === "gateway"
              ? scope.gateway_live
                ? "我已核對傳送範圍、上游資料政策和帳號，確認只用訂閱額度，無額外費用。"
                : "我確認本次模擬的資料範圍、目的地與上游政策，且不使用付費服務。"
              : "我確認額外 credits 為 0、auto-reload 已關閉，只使用訂閱內含額度。"}
          </label>
          <button
            className="btn btn-primary min-h-11"
            type="button"
            disabled={!included}
            onClick={() => void confirm()}
          >
            {batch && scope.provider === "gateway"
              ? scope.gateway_live
                ? "確認並執行整集"
                : "確認並模擬整集"
              : scope.provider === "gateway" && !scope.gateway_live
                ? "確認並模擬這一次"
                : "確認並送出這一次"}
          </button>
          <button
            className="btn btn-ghost min-h-11"
            type="button"
            onClick={() => {
              clear();
              previewButton.current?.focus();
            }}
          >
            先不送出
          </button>
        </div>
      )}
    </>
  );
}
