import { useState, useRef, useEffect } from "react";
import { FileText, ArrowDownRight } from "lucide-react";
import styles from "@/styles/Home.module.css";

export default function CitationPill({ index, citation, onSelect }) {
  const [showTooltip, setShowTooltip] = useState(false);
  const pillRef = useRef(null);

  const handleClick = (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (onSelect) {
      onSelect(citation);
    }
  };

  const docName = citation?.docName || "Source Document";
  const pageLabel = citation?.page || "";
  const excerpt = citation?.excerpt || "";

  return (
    <span
      className={styles.citationContainer}
      onMouseEnter={() => setShowTooltip(true)}
      onMouseLeave={() => setShowTooltip(false)}
      ref={pillRef}
    >
      <button
        type="button"
        className={styles.citationPill}
        onClick={handleClick}
        aria-label={`Citation ${index}: ${docName} ${pageLabel}`}
        title=""
      >
        <span className={styles.citationNumber}>[{index}]</span>
      </button>

      {showTooltip && (
        <span className={styles.citationTooltip} role="tooltip">
          <span className={styles.citationTooltipHeader}>
            <FileText size={12} className={styles.citationTooltipIcon} />
            <span className={styles.citationTooltipDoc} title={docName}>
              {docName}
            </span>
            {pageLabel && (
              <span className={styles.citationTooltipPage}>{pageLabel}</span>
            )}
          </span>

          {excerpt && (
            <span className={styles.citationTooltipExcerpt}>
              "{excerpt}"
            </span>
          )}

          <span className={styles.citationTooltipHint}>
            <ArrowDownRight size={10} />
            <span>Click to jump to source</span>
          </span>
        </span>
      )}
    </span>
  );
}
