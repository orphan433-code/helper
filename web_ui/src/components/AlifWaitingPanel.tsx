import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { Loader2 } from "lucide-react";
import { BentoCard } from "@/components/ui/bento-grid";
import { RippleButton } from "@/components/ui/ripple-button";
import { api, apiCall } from "@/lib/api";
import { useConsole } from "@/store/console";

type WaitingRow = {
  order_id?: string;
  card?: string;
  holder_name?: string;
  amount_tjs?: string;
  amount_target?: string;
  give_fiat?: string;
  needs_video?: boolean;
  index?: number;
};

function asRows(raw: unknown): WaitingRow[] {
  if (!Array.isArray(raw)) return [];
  return raw.map((item) => (item || {}) as WaitingRow).filter((row) => row.order_id);
}

export function AlifWaitingPanel() {
  const running = useConsole((st) => st.running);
  const appendLog = useConsole((st) => st.appendLog);
  const openDialog = useConsole((st) => st.openDialog);
  const [deals, setDeals] = useState<WaitingRow[]>([]);
  const [busy, setBusy] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const pendingOrder = useRef("");

  const err = (e: string) => {
    appendLog(`[ОШИБКА] ${e}`);
    void openDialog({ title: "Ошибка", body: e, danger: true, alert: true });
  };

  const refresh = async () => {
    const result = await apiCall(() => api().alif_waiting_list(), err);
    if (result && !result.error) setDeals(asRows(result.deals));
  };

  useEffect(() => {
    void refresh();
    const id = window.setInterval(() => void refresh(), 4000);
    return () => window.clearInterval(id);
  }, []);

  const cancel = async (row: WaitingRow) => {
    if (!row.order_id || running || busy) return;
    const ok = await openDialog({
      title: "Отменить из ожидания",
      body: `${row.card || row.order_id}: уйдёт в отмену на площадке`,
      danger: true,
      confirmLabel: "Отменить",
    });
    if (!ok) return;
    setBusy(row.order_id);
    try {
      const result = await apiCall(() => api().alif_waiting_cancel(row.order_id!), err);
      if (result && !result.error) setDeals(asRows(result.deals));
    } finally {
      setBusy("");
    }
  };

  const pickFiles = (orderId: string) => {
    if (running || busy) return;
    pendingOrder.current = orderId;
    if (fileRef.current) {
      fileRef.current.value = "";
      fileRef.current.click();
    }
  };

  const onFiles = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files;
    const oid = pendingOrder.current;
    pendingOrder.current = "";
    if (!files || !files.length || !oid) return;
    setBusy(oid);
    try {
      const body = new FormData();
      body.append("order_id", oid);
      for (const file of Array.from(files)) body.append("files", file);
      const response = await fetch("/api/alif_waiting_confirm", {
        method: "POST",
        credentials: "same-origin",
        body,
      });
      const data = (await response.json().catch(() => ({}))) as {
        ok?: boolean;
        error?: string;
        deals?: unknown;
      };
      if (!response.ok || data.ok === false) {
        err(data.error || `HTTP ${response.status}`);
        return;
      }
      setDeals(asRows(data.deals));
    } catch (exc) {
      err(String(exc));
    } finally {
      setBusy("");
    }
  };

  return (
    <BentoCard
      className="col-span-3"
      name="Ожидание Alif"
      muted={deals.length === 0}
      description={
        deals.length
          ? "Без чека. Прикрепи скрин или отмени."
          : "Сделки без чека появятся здесь"
      }
    >
      <input
        ref={fileRef}
        type="file"
        className="hidden"
        accept="image/*,video/*,.heic,.heif,.mov,.mp4"
        multiple
        onChange={(e) => void onFiles(e)}
      />
      {deals.length === 0 ? (
        <p className="text-sm text-muted-foreground">Пока пусто</p>
      ) : (
        <ul className="space-y-2">
          {deals.map((row) => {
            const oid = row.order_id || "";
            const rowBusy = busy === oid;
            return (
              <li
                key={oid}
                className="rounded-xl border border-border/60 bg-background/80 p-3"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-semibold">
                      {row.card || "????"} · {row.holder_name || "—"}
                    </div>
                    <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">
                      {oid}
                      {row.amount_tjs ? ` · ${row.amount_tjs}` : ""}
                      {row.amount_target ? ` · ${row.amount_target}` : ""}
                    </div>
                    {row.needs_video && (
                      <div className="mt-1 text-[11px] text-amber-800">
                        Крупная: нужен чек и видео
                      </div>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <RippleButton
                      disabled={running || rowBusy}
                      onClick={() => pickFiles(oid)}
                      className="h-8 border-primary/20 bg-primary/10 px-2.5 text-xs text-primary"
                    >
                      {rowBusy ? <Loader2 className="size-3.5 animate-spin" /> : "Чек"}
                    </RippleButton>
                    <RippleButton
                      disabled={running || rowBusy}
                      onClick={() => void cancel(row)}
                      rippleColor="#fecaca"
                      className="h-8 border-danger/20 bg-danger-soft px-2.5 text-xs text-danger"
                    >
                      Отмена
                    </RippleButton>
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </BentoCard>
  );
}
