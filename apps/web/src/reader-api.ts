import type { Preview } from "./library.ts";

export type Labels = { id: string; title: string | null; show: string | null };
export type Version = { id: string; created: string };
export type Page<T> = { items: T[]; next: string | null };
export type Content = Labels & {
  segments: { id: string; text: string; start: number }[] | null;
  sections: Preview["sections"];
};

export function listing(query: string, after: string) {
  return "?" + new URLSearchParams({ q: query, after });
}

export async function read<T>(
  token: string,
  path: string,
  signal: AbortSignal,
  expire: (seconds: number) => void,
): Promise<T> {
  const start = performance.now();
  const response = await fetch("/v1/library" + path, {
    headers: { Authorization: "Bearer " + token },
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
    signal,
  });
  if (response.status === 401 || response.status === 403) {
    if (!signal.aborted) expire(0);
    throw new Error("denied");
  }
  if (!response.ok) throw new Error("unavailable");
  const data = (await response.json()) as T & { ttl: number };
  const remaining = data.ttl - (performance.now() - start) / 1000;
  if (!Number.isSafeInteger(data.ttl) || remaining <= 0) {
    if (!signal.aborted) expire(0);
    throw new Error("expired");
  }
  if (!signal.aborted) expire(remaining);
  return data;
}
