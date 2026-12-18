// React hooks over the SDK (optional: only for clients that use React).
import { useEffect, useRef, useSyncExternalStore } from "react";
import type { CosmoAuth, Session } from "./auth.js";
import type { CosmoClient, StreamHandlers, StreamOptions } from "./client.js";

/** The current session; re-renders on sign-in, refresh and sign-out. `undefined` while it is first loaded. */
export function useCosmoSession(auth: CosmoAuth): Session | null | undefined {
  useEffect(() => {
    void auth.session();
  }, [auth]);
  return useSyncExternalStore(
    (notify) => auth.onChange(() => notify()),
    () => auth.snapshot(),
    () => undefined,
  );
}

/** Keep a live-event subscription open while the component is mounted (handlers may change without reconnecting). */
export function useCosmoStream(client: CosmoClient | null, handlers: StreamHandlers, opts: Omit<StreamOptions, "signal"> = {}): void {
  const ref = useRef(handlers);
  ref.current = handlers;
  const alerts = opts.alerts ?? true;
  useEffect(() => {
    if (!client) return;
    const sub = client.subscribeStream(
      {
        onEvent: (e) => ref.current.onEvent?.(e),
        onWorkflowAlert: (e) => ref.current.onWorkflowAlert?.(e),
        onApprovalPending: (e) => ref.current.onApprovalPending?.(e),
        onApprovalCommitted: (e) => ref.current.onApprovalCommitted?.(e),
        onTurnProgress: (e) => ref.current.onTurnProgress?.(e),
        onStatus: (s, d) => ref.current.onStatus?.(s, d),
      },
      { alerts },
    );
    return () => sub.close();
  }, [client, alerts]);
}
