import { useState, type FormEvent } from "react";
import { api, dollars, toMicros, type Budget, type BudgetRequest } from "../api";
import { useApp } from "../App";
import { Dialog } from "./Dialog";

export function AskBudgetDialog({ onClose, onDone }: { onClose: () => void; onDone: (msg: string) => void }) {
  const { refresh } = useApp();
  const [amount, setAmount] = useState("10");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const micros = toMicros(amount);
  const valid = micros !== null && !Number.isNaN(micros) && micros > 0 && micros <= 10 ** 13;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid || micros === null) { setError("Enter an amount in dollars, like 10 or 25.50."); return; }
    setError("");
    setBusy(true);
    try {
      const res = await api.post<{ request: BudgetRequest; budget: Budget }>("/budget/requests", {
        amount_micros: micros,
        reason,
      });
      refresh();
      onDone(
        res.request.status === "approved"
          ? `Approved automatically: added ${dollars(res.request.amount_micros)} to this month's budget.`
          : `Request for ${dollars(res.request.amount_micros)} sent to your admins.`,
      );
      onClose();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog title="Ask for more budget" onClose={onClose} actions={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="submit" form="ask-budget-form" className="btn primary" disabled={busy || !valid}>
        {busy ? "Sending…" : "Send request"}
      </button>
    </>}>
      <form id="ask-budget-form" className="stack" onSubmit={submit}>
        <div className="field">
          <label htmlFor="ask-amount">Extra amount for this month</label>
          <span className="money">
            <span className="unit" aria-hidden="true">$</span>
            <input id="ask-amount" className="input" inputMode="decimal" autoComplete="off" maxLength={20}
              value={amount} onChange={(e) => setAmount(e.target.value)} data-autofocus />
          </span>
        </div>
        <div className="field">
          <label htmlFor="ask-reason">Reason <span className="hint">(optional)</span></label>
          <textarea id="ask-reason" className="input" rows={3} maxLength={500} value={reason}
            placeholder="What are you working on?" onChange={(e) => setReason(e.target.value)} />
        </div>
        {error && <div className="banner" role="alert">{error}</div>}
      </form>
    </Dialog>
  );
}

/**
 * Above the message box: a quiet line once the user has used 80% of their monthly budget, and, once it is
 * all used, what happened and when it resets. Keeps the status region mounted so changes are announced.
 */
export function BudgetNote() {
  const { budget } = useApp();
  const [asking, setAsking] = useState(false);
  const [notice, setNotice] = useState("");
  const shown = (!!budget && (budget.state === "warn" || budget.state === "blocked")) || !!notice;
  const blocked = budget?.state === "blocked";
  return (
    <>
      <div className={shown ? `budget-note${blocked ? " blocked" : ""}` : "sr-only"} role="status" data-testid="budget-note">
        {shown && (
          <>
            <span>{notice && !blocked ? notice : budget?.message}{notice && blocked ? ` (${notice})` : ""}</span>
            {blocked && !budget?.company_capped && budget?.allowance_micros != null && (
              <button type="button" className="btn sm" onClick={() => setAsking(true)}>Ask for more</button>
            )}
          </>
        )}
      </div>
      {asking && <AskBudgetDialog onClose={() => setAsking(false)} onDone={setNotice} />}
    </>
  );
}
