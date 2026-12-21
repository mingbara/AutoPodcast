const stages = {
  direct: "整集摘要（一次請求）",
  map: "分段摘要",
  reduce: "合併整集摘要",
};
export type Stage = keyof typeof stages;
export const stageLabel = (stage: Stage) => stages[stage];
export function actionable(stage: unknown): stage is Stage {
  return typeof stage === "string" && Object.hasOwn(stages, stage);
}

export type Usage = {
  state: string;
  stage?: Stage;
  chunk?: string | null;
  requested_model?: string;
  effort?: string;
  requested_speed?: string;
  elapsed_ms?: number | null;
  tokens?: {
    total: string;
    input: string;
    cached_input: string;
    output: string;
  } | null;
};
export type SummaryStatus = {
  next: string;
  enabled: boolean;
  gateway_live?: boolean;
  gateway_model?: string | null;
  gateway_usage?: GatewayUsage | null;
  episode_run?: {
    run_id: string;
    completed: number;
    total: number;
    stopping: boolean;
  };
  gateway_totals?: GatewayTotals | null;
  gateway_estimate?: Estimate | null;
  chunk?: string | null;
  total_chunks?: number;
  validated_maps?: number;
  attempt?: string | null;
  usage?: Usage | null;
};
type Scope = {
  approval: string;
  stage: Stage;
  chunk: string | null;
  model: string;
  bytes: number;
  raw_segments?: number;
  maps?: number;
};
export type Approval = Scope &
  (
    | {
        provider?: "codex";
        effort: string;
        speed: "standard" | "default";
      }
    | {
        provider: "gateway";
        gateway_live: boolean;
        endpoint: string;
        task_id: string;
        body_sha256: string;
        episode?: {
          chunks: string[];
          language: string;
          transcript_hash: string;
        };
        response_format: string;
      }
  );

type GatewayUsage = {
  state: string;
  stage?: Stage;
  chunk?: string | null;
  requested_model?: string;
  elapsed_ms?: number | null;
  tokens?: {
    prompt_tokens?: string;
    completion_tokens?: string;
    total_tokens?: string;
  };
};

type Estimate = {
  duration: string;
  requests: number;
  tokens: number;
  luna_reference_usd: string;
};

function readEstimate(value: unknown): Estimate | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const row = value as Estimate;
  return typeof row.duration === "string" &&
    /^\d{1,6}:[0-5]\d:[0-5]\d$/.test(row.duration) &&
    Number.isSafeInteger(row.requests) &&
    row.requests > 0 &&
    Number.isSafeInteger(row.tokens) &&
    row.tokens >= 0 &&
    typeof row.luna_reference_usd === "string" &&
    /^\d{1,10}\.\d{7}$/.test(row.luna_reference_usd)
    ? row
    : null;
}

type GatewayTotals =
  | {
      receipts: string;
      duration_ms?: string;
      prompt_tokens?: string;
      completion_tokens?: string;
      total_tokens?: string;
    }
  | "unavailable";

function readGatewayTotals(value: unknown): GatewayTotals | null {
  if (value == null) return null;
  if (typeof value !== "object" || Array.isArray(value)) return "unavailable";
  const row = value as Record<string, unknown>;
  if (typeof row.receipts !== "string" || !/^[1-9]\d{0,9}$/.test(row.receipts))
    return "unavailable";
  for (const key of [
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "duration_ms",
  ]) {
    const field = row[key];
    if (
      field !== undefined &&
      (typeof field !== "string" || !/^\d{1,30}$/.test(field))
    )
      return "unavailable";
  }
  return row as GatewayTotals;
}

function readGatewayUsage(value: unknown): GatewayUsage | null {
  if (value == null) return null;
  const row = value as GatewayUsage;
  if (
    actionable(row.stage) &&
    typeof row.state === "string" &&
    typeof row.requested_model === "string" &&
    (row.chunk === null || typeof row.chunk === "string") &&
    (row.elapsed_ms === null || typeof row.elapsed_ms === "number") &&
    row.tokens &&
    typeof row.tokens === "object" &&
    !Array.isArray(row.tokens) &&
    Object.values(row.tokens).every(
      (v) => typeof v === "string" && /^\d{1,30}$/.test(v),
    )
  )
    return row;
  return { state: "unavailable" };
}

const count = (value: unknown): value is number =>
  typeof value === "number" && Number.isSafeInteger(value) && value > 0;

function readUsage(value: unknown): Usage | null {
  if (value === undefined || value === null) return null;
  if (typeof value === "object" && value !== null) {
    const row = value as Partial<Usage>;
    if (
      actionable(row.stage) &&
      typeof row.state === "string" &&
      (row.chunk === null || typeof row.chunk === "string") &&
      typeof row.requested_model === "string" &&
      typeof row.effort === "string" &&
      (row.requested_speed === "standard" ||
        row.requested_speed === "default") &&
      (row.elapsed_ms === null ||
        (typeof row.elapsed_ms === "number" &&
          Number.isFinite(row.elapsed_ms))) &&
      (row.tokens === null || usageCounts(row.tokens) !== null)
    )
      return row as Usage;
  }
  return { state: "unavailable" };
}

export function readSummaryStatus(value: unknown): SummaryStatus {
  if (typeof value !== "object" || value === null)
    throw new Error("Invalid status");
  const row = value as Partial<SummaryStatus>;
  const run = row.episode_run;
  if (
    run !== undefined &&
    (!run ||
      row.next !== "running" ||
      typeof run.run_id !== "string" ||
      !/^[\w-]{32}$/.test(run.run_id) ||
      !count(run.total) ||
      !Number.isSafeInteger(run.completed) ||
      run.completed < 0 ||
      run.completed > run.total ||
      typeof run.stopping !== "boolean")
  )
    throw new Error("Invalid episode run");
  if (
    typeof row.next !== "string" ||
    typeof row.enabled !== "boolean" ||
    (row.gateway_model != null &&
      (typeof row.gateway_live !== "boolean" ||
        typeof row.gateway_model !== "string" ||
        !/^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,199}$/.test(row.gateway_model))) ||
    (row.chunk != null && typeof row.chunk !== "string") ||
    ((row.next === "direct" || row.next === "reduce") && row.chunk !== null) ||
    (row.attempt != null && typeof row.attempt !== "string") ||
    (row.next === "map" &&
      (!row.chunk ||
        !/^c[0-9]{3,}$/.test(row.chunk) ||
        !count(row.total_chunks) ||
        typeof row.validated_maps !== "number" ||
        !Number.isSafeInteger(row.validated_maps) ||
        row.validated_maps < 0 ||
        row.validated_maps >= row.total_chunks))
  ) {
    throw new Error("Invalid status");
  }
  return {
    ...(row as SummaryStatus),
    usage: readUsage(row.usage),
    gateway_usage: readGatewayUsage(row.gateway_usage),
    gateway_totals: readGatewayTotals(row.gateway_totals),
    gateway_estimate: readEstimate(row.gateway_estimate),
  };
}

export function readApproval(
  value: unknown,
  model: string,
  effort: string | null,
): Approval {
  if (typeof value !== "object" || value === null)
    throw new Error("Invalid scope");
  const scope = value as Partial<Approval>;
  if (
    !actionable(scope.stage) ||
    typeof scope.approval !== "string" ||
    !/^[\w-]{32}$/.test(scope.approval) ||
    scope.model !== model ||
    !count(scope.bytes) ||
    (scope.stage === "map"
      ? typeof scope.chunk !== "string" || !/^c[0-9]{3,}$/.test(scope.chunk)
      : scope.chunk !== null)
  )
    throw new Error("Invalid scope");
  if (scope.provider === "gateway") {
    const batch = scope.episode;
    if (
      batch !== undefined &&
      (!batch ||
        scope.stage !== "map" ||
        !Array.isArray(batch.chunks) ||
        batch.chunks[0] !== scope.chunk ||
        batch.chunks.some(
          (id) => typeof id !== "string" || !/^c[0-9]{3,}$/.test(id),
        ) ||
        new Set(batch.chunks).size !== batch.chunks.length ||
        typeof batch.language !== "string" ||
        !/^[a-zA-Z]{2,8}(-[a-zA-Z0-9]{1,8}){0,3}$/.test(batch.language) ||
        typeof batch.transcript_hash !== "string" ||
        !/^[a-f0-9]{64}$/.test(batch.transcript_hash))
    )
      throw new Error("Invalid episode scope");
    if (
      typeof scope.gateway_live !== "boolean" ||
      effort !== null ||
      typeof scope.endpoint !== "string" ||
      !/^https?:\/\/[^/?#@\s]+\/v1\/chat\/completions$/.test(scope.endpoint) ||
      typeof scope.response_format !== "string" ||
      !["json_schema", "json_object", "text"].includes(scope.response_format) ||
      typeof scope.body_sha256 !== "string" ||
      !/^[a-f0-9]{64}$/.test(scope.body_sha256) ||
      typeof scope.task_id !== "string" ||
      !scope.task_id
    )
      throw new Error("Invalid Gateway scope");
    return scope as Approval;
  }
  if (
    scope.provider !== undefined ||
    !("effort" in scope) ||
    effort === null ||
    scope.effort !== effort ||
    (scope.speed !== "standard" && scope.speed !== "default") ||
    (scope.stage === "map"
      ? scope.raw_segments !== undefined
      : !count(scope.raw_segments)) ||
    (scope.stage === "reduce" ? !count(scope.maps) : scope.maps !== undefined)
  )
    throw new Error("Invalid scope");
  return scope as Approval;
}

export function scopeMatches(status: SummaryStatus, scope: Approval) {
  return (
    (scope.provider === "gateway"
      ? status.gateway_model === scope.model &&
        status.gateway_live === scope.gateway_live &&
        (!scope.episode ||
          (status.total_chunks !== undefined &&
            status.validated_maps !== undefined &&
            scope.episode.chunks.length ===
              status.total_chunks - status.validated_maps))
      : status.enabled === true) &&
    status.next === scope.stage &&
    status.chunk === scope.chunk
  );
}

export const speedLabel = (speed?: string) =>
  speed === "standard" ? "Standard" : "預設速度";
const numberFormat = new Intl.NumberFormat("zh-TW");
export function usageCounts(value: Usage["tokens"]): string | null {
  if (!value) return null;
  const { total, input, cached_input, output } = value;
  if (
    ![total, input, cached_input, output].every(
      (n) => typeof n === "string" && /^\d{1,30}$/.test(n),
    )
  )
    return null;
  const format = (n: string) => numberFormat.format(BigInt(n));
  return `共 ${format(total)} tokens（輸入 ${format(input)}，其中快取命中 ${format(cached_input)}；輸出 ${format(output)}）`;
}

export function summaryPost(
  endpoint: string,
  action: "prepare-summary" | "send-summary" | "stop-summary",
  body: object,
) {
  return fetch(`../${endpoint}/${action}`, {
    method: "POST",
    redirect: "error",
    signal: AbortSignal.timeout(20_000),
    headers: {
      "Content-Type": "application/json",
      "X-AutoPodcast-Import": "1",
    },
    body: JSON.stringify(body),
  });
}
