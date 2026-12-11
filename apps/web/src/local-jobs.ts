import { get, isWorkspace, type ImportItem } from "./library.ts";

export type Inbox = {
  items: ImportItem[];
  truncated: boolean;
  can_transcribe: boolean;
  active: boolean;
};

export function readInbox(signal: AbortSignal, workspace?: string) {
  return get<Inbox>(
    workspace && isWorkspace(workspace)
      ? `imports.json?workspace=${workspace}`
      : "imports.json",
    signal,
  );
}

export function localPost(endpoint: string, body?: File, title = "") {
  return fetch(`../${endpoint}`, {
    method: "POST",
    headers: {
      "X-AutoPodcast-Import": "1",
      ...(body && {
        "Content-Type": "application/octet-stream",
        "X-AutoPodcast-Title": encodeURIComponent(title.trim()),
      }),
    },
    body,
    redirect: "error",
  });
}

export function uploadReceipt(value: unknown) {
  if (
    typeof value !== "object" ||
    value === null ||
    !("workspace" in value) ||
    !isWorkspace(value.workspace) ||
    !("state" in value) ||
    value.state !== "transcription_pending" ||
    !("inbox_moved" in value) ||
    typeof value.inbox_moved !== "boolean"
  )
    throw new Error("Invalid import receipt");
  return { workspace: value.workspace, moved: value.inbox_moved };
}

export function transcriptText(value: unknown): string {
  if (
    typeof value !== "object" ||
    value === null ||
    !("segments" in value) ||
    !Array.isArray(value.segments)
  ) {
    throw new Error("Invalid transcript");
  }
  return value.segments
    .map((part: unknown) => {
      if (
        typeof part !== "object" ||
        part === null ||
        !("raw_text" in part) ||
        typeof part.raw_text !== "string"
      ) {
        throw new Error("Invalid transcript segment");
      }
      return part.raw_text;
    })
    .join("\n\n");
}

export function jobControl(state: string, enabled: boolean, active: boolean) {
  if (state === "running")
    return { action: "pause", label: "暫停轉錄", disabled: false } as const;
  if (!["pending", "paused", "failed", "incomplete"].includes(state))
    return null;
  return {
    action: "start",
    label: state === "pending" ? "開始轉錄" : "繼續轉錄",
    disabled: !enabled || active,
  } as const;
}
