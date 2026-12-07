import Link from "next/link";
import { Sparkles, Check, ExternalLink, LogIn } from "lucide-react";
import { SignInButton } from "@clerk/nextjs";
import Modal from "./Modal";
import { PRO_PRICE_USD, STARTER_PRICE_USD, PRO_MAX_TOTAL_PAGES, LEMON_PRO_URL } from "@/lib/limits";
import styles from "@/styles/Home.module.css";

const PERKS = [
  "Generous query allowance across all projects",
  `${PRO_MAX_TOTAL_PAGES.toLocaleString()} page ingestion cap (up to 300 pages/file)`,
  "High-resolution (hi_res) PDF table & layout parsing",
  "Up to 5 isolated workspaces",
  "Full Qdrant + Neo4j raw data export included",
];

export default function UpgradeModal({ open, onClose, userId }) {
  const checkoutUrl = userId
    ? `${LEMON_PRO_URL}&checkout[custom][user_id]=${userId}`
    : null;

  return (
    <Modal open={open} onClose={onClose}>
      <div className={styles.modalIcon}>
        <Sparkles size={22} />
      </div>
      <h3 className={styles.modalTitle}>Upgrade to Pro Developer</h3>
      <p className={styles.modalSubtitle}>
        Unlock {PRO_MAX_TOTAL_PAGES.toLocaleString()} pages, hi-res PDF parsing, 5 workspaces, and full raw data exports — or start with{" "}
        <Link href="/pricing" onClick={onClose} style={{ color: "var(--primary)", fontWeight: 600 }}>
          Starter at ${STARTER_PRICE_USD}/mo
        </Link>
        .
      </p>

      <ul className={styles.perkList}>
        {PERKS.map((perk) => (
          <li key={perk}>
            <Check size={16} className={styles.perkIcon} />
            {perk}
          </li>
        ))}
      </ul>

      <div className={styles.priceCard}>
        <span className={styles.priceAmount}>${PRO_PRICE_USD}</span>
        <span className={styles.priceUnit}>/ month</span>
      </div>
      
      {userId ? (
        <a
          href={checkoutUrl}
          target="_blank"
          rel="noopener noreferrer"
          className={styles.modalPrimaryBtn}
          style={{ textDecoration: "none", textAlign: "center", display: "flex", alignItems: "center", justifyContent: "center", gap: 8 }}
        >
          <span>Proceed to Checkout</span>
          <ExternalLink size={16} />
        </a>
      ) : (
        <SignInButton mode="modal">
          <button className={styles.modalPrimaryBtn} style={{ display: "flex", alignItems: "center", justifyContent: "center", gap: 8 }}>
            <LogIn size={16} />
            <span>Sign In to Upgrade</span>
          </button>
        </SignInButton>
      )}

      <button className={styles.modalGhostBtn} onClick={onClose}>
        Maybe later
      </button>
    </Modal>
  );
}
