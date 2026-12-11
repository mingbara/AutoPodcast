import { useRef, useState } from "react";
import { jobControl, localPost, readInbox } from "./local-jobs";

export type JobWrite = {
  phase: "sending" | "done" | "unknown";
  message: string;
};

export function useJobWrites() {
  const locks = useRef(new Set<string>());
  const [writes, setWrites] = useState<ReadonlyMap<string, JobWrite>>(
    new Map(),
  );

  async function run(workspace: string, action: "start" | "pause") {
    if (locks.current.has(workspace)) return;
    locks.current.add(workspace);
    const publish = (write: JobWrite) => {
      if (write.phase === "done") locks.current.delete(workspace);
      setWrites((previous) => new Map(previous).set(workspace, write));
    };
    publish({ phase: "sending", message: "正在確認本機工作區…" });
    try {
      const latest = await readInbox(AbortSignal.timeout(10_000), workspace);
      const row = latest.items.find((entry) => entry.workspace === workspace);
      const control =
        row && jobControl(row.state, latest.can_transcribe, latest.active);
      if (!control || control.disabled || control.action !== action) {
        publish({ phase: "done", message: "本機狀態已變更；未送出操作。" });
        return;
      }
    } catch {
      publish({ phase: "done", message: "目前無法確認本機狀態；未送出操作。" });
      return;
    }
    try {
      const response = await localPost(`imports/${workspace}/${action}`);
      if (![202, 409, 403, 404].includes(response.status))
        throw new Error("Unknown job result");
      publish({
        phase: "done",
        message:
          response.status === 202
            ? "本機已接受操作。"
            : "目前無法執行；請確認最新工作區狀態。",
      });
    } catch {
      publish({
        phase: "unknown",
        message: "無法確認操作結果。請重新整理，不會自動重送。",
      });
    }
  }

  return { writes, run };
}
