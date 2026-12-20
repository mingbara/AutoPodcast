import { useRef, useState } from "react";
import { isWorkspace } from "./library";
import { summaryPost, type Approval } from "./summary-api";

export type SummaryWrite = {
  phase: "sending" | "accepted" | "refused" | "uncertain";
  message: string;
  submitted?: Pick<Approval, "stage" | "chunk">;
};

export function useSummarySend() {
  const active = useRef(false);
  const uncertain = useRef(new Set<string>());
  const [writes, setWrites] = useState<ReadonlyMap<string, SummaryWrite>>(
    new Map(),
  );
  const [sending, setSending] = useState(false);

  async function send(
    workspace: string,
    scope: Approval,
    includedOnly: boolean,
  ) {
    if (
      !includedOnly ||
      !isWorkspace(workspace) ||
      active.current ||
      uncertain.current.has(workspace)
    )
      return;
    active.current = true;
    setSending(true);
    const publish = (write: SummaryWrite) =>
      setWrites((previous) => new Map(previous).set(workspace, write));
    publish({ phase: "sending", message: "正在送出這次確認…" });
    try {
      const response = await summaryPost(
        `imports/${workspace}`,
        "send-summary",
        scope.provider === "gateway"
          ? {
              approval: scope.approval,
              gateway_no_paid: true,
              gateway_live: scope.gateway_live,
              ...(scope.episode ? { whole_episode: true } : {}),
            }
          : { approval: scope.approval, included_only: true },
      );
      if (response.status === 202)
        publish({
          phase: "accepted",
          submitted: { stage: scope.stage, chunk: scope.chunk },
          message: "本機已受理，正在檢查或處理。這次請求不會自動重送。",
        });
      else if ([400, 403, 404, 409, 415, 503].includes(response.status)) {
        publish({
          phase: "refused",
          message: "這次送出未受理。請重新預覽範圍並確認。",
        });
      } else throw new Error("Unknown send result");
    } catch {
      uncertain.current.add(workspace);
      publish({
        phase: "uncertain",
        message: "未能確認送出結果。請重新整理頁面並檢查狀態；不會自動重送。",
      });
    } finally {
      active.current = false;
      setSending(false);
    }
  }

  return { writes, sending, send };
}
