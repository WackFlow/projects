export function verdictLabel(verdict: string | null | undefined): string {
  if (!verdict) return "—";
  const map: Record<string, string> = {
    allow: "allow · пропустить",
    review: "review · на проверку",
    quarantine: "quarantine · карантин",
    block: "block · заблокировать",
    global_ban: "global_ban · глобальный бан",
  };
  return map[verdict] ?? verdict;
}

export function verdictTone(verdict: string | null | undefined): string {
  if (!verdict) return "review";
  if (verdict === "allow") return "allow";
  if (verdict === "block" || verdict === "global_ban") return "block";
  if (verdict === "quarantine") return "quarantine";
  return "review";
}

export function verdictClass(verdict: string | null | undefined): string {
  return `verdict-badge verdict-${verdictTone(verdict)}`;
}

interface VerdictBadgeProps {
  verdict: string | null | undefined;
}

export function VerdictBadge({ verdict }: VerdictBadgeProps) {
  return <span className={verdictClass(verdict)}>{verdictLabel(verdict)}</span>;
}
