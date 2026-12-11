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
  chunk?: string | null;
  total_chunks?: number;
  validated_maps?: number;
  attempt?: string | null;
  usage?: Usage | null;
};
export type Approval = {
  approval: string;
  stage: Stage;
  chunk: string | null;
  speed: "standard" | "default";
  model: string;
  effort: string;
  bytes: number;
  raw_segments?: number;
  maps?: number;
};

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
  if (
    typeof row.next !== "string" ||
    typeof row.enabled !== "boolean" ||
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
  return { ...(row as SummaryStatus), usage: readUsage(row.usage) };
}

export function readApproval(
  value: unknown,
  model: string,
  effort: string,
): Approval {
  if (typeof value !== "object" || value === null)
    throw new Error("Invalid scope");
  const scope = value as Partial<Approval>;
  if (
    !actionable(scope.stage) ||
    typeof scope.approval !== "string" ||
    !/^[\w-]{32}$/.test(scope.approval) ||
    scope.model !== model ||
    scope.effort !== effort ||
    !count(scope.bytes) ||
    (scope.speed !== "standard" && scope.speed !== "default") ||
    (scope.stage === "map"
      ? typeof scope.chunk !== "string" || !/^c[0-9]{3,}$/.test(scope.chunk)
      : scope.chunk !== null) ||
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
    status.enabled === true &&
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
  action: "prepare-summary" | "send-summary",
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
