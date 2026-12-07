import styles from "@/styles/Home.module.css";

function Bar({ label, used, cap, unlimited }) {
  const isInf = unlimited || !Number.isFinite(cap);
  const pct = isInf ? 100 : cap > 0 ? Math.min(100, (used / cap) * 100) : 0;

  let barClass = styles.usageBarFillGreen;
  if (!isInf && pct >= 100) barClass = styles.usageBarFillRed;
  else if (!isInf && pct >= 70) barClass = styles.usageBarFillAmber;

  return (
    <div className={styles.usageRow}>
      <div className={styles.usageLabelRow}>
        <span>{label}</span>
        <span className={styles.usageCount}>
          {isInf ? `${used} / ∞` : `${used} / ${cap}`}
        </span>
      </div>
      <div className={styles.usageBarTrack}>
        <div className={`${styles.usageBarFill} ${barClass}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

export default function UsageMeter({
  filesCount = 0,
  fileCap = 2,
  pagesUsed = 0,
  pageCap = 20,
  questionsUsed = 0,
  questionCap = 15,
  tier = "anonymous",
  isPro = false,
  isAdmin = false,
}) {
  const badgeLabel = isAdmin
    ? "ADMIN"
    : tier === "pro"
    ? "PRO"
    : tier === "starter"
    ? "STARTER"
    : null;

  const headerLabel =
    isAdmin || tier === "pro" || tier === "starter"
      ? "Workspace usage"
      : tier === "sandbox"
      ? "Free sandbox usage"
      : "Trial usage";

  return (
    <div className={styles.usageMeter}>
      <div className={styles.usageMeterHeader}>
        <span>{headerLabel}</span>
        {badgeLabel && <span className={styles.proBadge}>{badgeLabel}</span>}
      </div>

      <Bar label="Files this session" used={filesCount} cap={fileCap} unlimited={isAdmin} />
      <Bar label="Pages ingested" used={pagesUsed} cap={pageCap} unlimited={isAdmin} />
      <Bar
        label="Questions asked"
        used={questionsUsed}
        cap={questionCap}
        unlimited={isAdmin || isPro}
      />
    </div>
  );
}