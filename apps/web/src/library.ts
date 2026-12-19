type Labels = { title: string | null; show: string | null };
export type Selected = { id: number } & Labels;
export type ImportItem = {
  workspace: string;
  title: string | null;
  state: string;
  downloads?: string[];
};
export type Episode = {
  key: string;
  endpoint: string;
  title: string;
  show?: string;
  state?: string;
};

const workspaceName = /^import-[a-f0-9]{64}$/;

export function isWorkspace(value: unknown): value is string {
  return typeof value === "string" && workspaceName.test(value);
}

export function importFromRoute(route: string): string | undefined {
  const workspace = route.startsWith("imports/") ? route.slice(8) : undefined;
  return isWorkspace(workspace) ? workspace : undefined;
}

export function episodes(
  selected: Selected[],
  imports: ImportItem[],
): Episode[] {
  return [
    ...selected
      .filter(({ id }) => Number.isInteger(id) && id >= 0 && id < 12)
      .map(({ id, title, show }) => ({
        key: `episode/${id}`,
        endpoint: `episode/${id}`,
        title: title || `指定單集 ${id + 1}`,
        show: show || undefined,
      })),
    ...imports
      .filter(({ workspace }) => isWorkspace(workspace))
      .map(({ workspace, title, state }) => ({
        key: `imports/${workspace}`,
        endpoint: `imports/${workspace}`,
        title: title || `未命名單集（${workspace.slice(7, 15)}）`,
        state,
      })),
  ];
}

const stages = new Map([
  ["pending", "待轉錄"],
  ["paused", "轉錄已暫停"],
  ["running", "轉錄中"],
  ["stopping", "正在暫停"],
  ["ready", "已轉錄"],
  ["incomplete", "摘要任務未完成"],
  ["damaged", "逐字稿無法驗證"],
  ["busy", "工作區使用中"],
  ["failed", "轉錄未完成"],
]);

export function stageLabel(state?: string) {
  return state === undefined ? "可播放" : (stages.get(state) ?? "目前無法開啟");
}

export function waitingForSummary(next: string) {
  if (next.startsWith("review_") || next.startsWith("invalid_"))
    return "摘要需要覆核";
  if (next === "running") return "摘要處理中";
  return "尚無已驗證的摘要";
}

export function timestamp(milliseconds: number): string {
  const seconds = Math.floor(milliseconds / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export type Segment = {
  id: string;
  start_ms: number;
  end_ms: number;
  raw_text: string;
};
export type Entry = {
  text: string;
  segment_ids: string[];
  speaker: string | null;
  verification_status: string | null;
  ai_context: string | null;
  translation?: string | null;
};
export type Preview = {
  version: 1;
  labels: Labels;
  sections: { id: string; entries: Entry[] }[];
  segments: Segment[];
};

export async function get<T>(
  endpoint: string,
  signal: AbortSignal,
): Promise<T> {
  const response = await fetch(`../${endpoint}`, { signal });
  if (!response.ok) throw new Error("Preview data is not available");
  return (await response.json()) as T;
}
