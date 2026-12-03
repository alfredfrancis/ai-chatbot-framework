import { useApp } from "../App";

/**
 * Above the message box: a quiet line once the user has used 80% of their monthly budget, and, once it is
 * all used, what happened and when it resets. Nothing while budgets are off or there is plenty left.
 */
export function BudgetNote() {
  const { budget } = useApp();
  if (!budget || (budget.state !== "warn" && budget.state !== "blocked")) return null;
  const blocked = budget.state === "blocked";
  return (
    <div className={`budget-note${blocked ? " blocked" : ""}`} role="status" data-testid="budget-note">
      <span>{budget.message}</span>
      {/* Asking for more budget arrives with the approval queue; until then an admin raises it on the Budgets page. */}
      {blocked && !budget.company_capped && <button type="button" className="btn sm" disabled title="Coming soon. For now, ask an admin.">Ask for more</button>}
    </div>
  );
}
