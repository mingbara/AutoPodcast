export const replyLimit = 512 * 1024;
export type ReviewStage = "review_direct" | "review_map" | "review_reduce";
export function isReviewStage(value: unknown): value is ReviewStage {
  return (
    value === "review_direct" ||
    value === "review_map" ||
    value === "review_reduce"
  );
}

export type RetainedReply = {
  version: string;
  limit: number;
  diagnostic: string;
};

export function replyDiagnostic(value: unknown): string {
  if (typeof value === "object" && value !== null && "issue" in value) {
    if (
      value.issue === "quote_mismatch" &&
      "quote_index" in value &&
      typeof value.quote_index === "number" &&
      Number.isSafeInteger(value.quote_index) &&
      value.quote_index >= 0
    ) {
      return `第 ${value.quote_index + 1} 條引文（quotes[${value.quote_index}]）不符合所引用段落的原文。請核對逐字稿，再修正引文或段落 ID。`;
    }
    if (value.issue === "valid")
      return "保留回覆已通過目前的檢查，可開啟副本後匯入。";
  }
  return "JSON 格式、任務識別、涵蓋範圍或引用驗證未通過。尚未匯入。";
}

export function readRetained(
  value: unknown,
  stage: ReviewStage,
  chunk: string | null,
): RetainedReply {
  if (
    typeof value !== "object" ||
    value === null ||
    !("version" in value) ||
    typeof value.version !== "string" ||
    !/^[a-f0-9]{64}$/.test(value.version) ||
    !("stage" in value) ||
    value.stage !== stage ||
    !("chunk" in value) ||
    value.chunk !== chunk ||
    !("max_bytes" in value) ||
    typeof value.max_bytes !== "number" ||
    !Number.isSafeInteger(value.max_bytes) ||
    value.max_bytes <= 0 ||
    value.max_bytes > replyLimit
  )
    throw new Error("Unexpected retained reply");
  return {
    version: value.version,
    limit: value.max_bytes,
    diagnostic: replyDiagnostic(value),
  };
}

export function decodeReply(bytes: ArrayBuffer, limit: number): string {
  if (!bytes.byteLength || bytes.byteLength > limit)
    throw new Error("Invalid reply size");
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}

export async function readBoundedReply(
  stream: ReadableStream<Uint8Array> | null,
  limit: number,
): Promise<string> {
  if (!stream) throw new Error("No reply body");
  const reader = stream.getReader();
  const buffer = new Uint8Array(limit);
  let size = 0;
  try {
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      if (part.value.byteLength > limit - size) {
        void reader.cancel().catch(() => {});
        throw new Error("Reply exceeds limit");
      }
      buffer.set(part.value, size);
      size += part.value.byteLength;
    }
    if (!size) throw new Error("Empty reply");
    return new TextDecoder("utf-8", { fatal: true }).decode(
      buffer.subarray(0, size),
    );
  } finally {
    reader.releaseLock();
  }
}

export function encodeReply(
  text: string,
  limit: number,
): Uint8Array<ArrayBuffer> {
  // UTF-8 cannot use fewer bytes than UTF-16 code units. Refuse enormous pastes before encoding.
  if (!text.length || text.length > limit)
    throw new Error("Invalid draft size");
  const bytes = new TextEncoder().encode(text);
  if (bytes.length > limit) throw new Error("Invalid draft size");
  return bytes;
}
