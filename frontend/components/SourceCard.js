import { useState, useEffect } from "react";
import { ChevronDown, ChevronUp } from "lucide-react";
import styles from "@/styles/Home.module.css";

const GRAPH_LABELS = {
  graph_edge: "Knowledge Graph",
  graph_facts: "Graph Facts",
  graph_evidence: "Graph Evidence",
  graph_summary: "Graph Summary",
};

const formatPage = (page) => {
  if (page === undefined || page === null || page === "") return null;
  return /^\d+$/.test(String(page)) ? `Page ${page}` : String(page);
};

export default function SourceCard({
  source,
  id,
  citationNumbers = [],
  isHighlighted = false,
  forceExpand = false,
}) {
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    if (forceExpand || isHighlighted) {
      setExpanded(true);
    }
  }, [forceExpand, isHighlighted]);

  const metadata = source.metadata || {};
  const chunkType = metadata.chunk_type;
  const isGraph = Boolean(GRAPH_LABELS[chunkType]);
  const pageLabel = formatPage(metadata.page_number);
  const graphStats = metadata.graph_stats;

  const getBadgeClass = (type) => {
    if (GRAPH_LABELS[type]) return styles.labelGraph;
    switch (type) {
      case "raptor_summary":
      case "raptor_root_summary": return styles.labelRaptor;
      case "table": return styles.labelTable;
      default: return styles.labelText;
    }
  };

  const getLabel = (type) => {
    if (GRAPH_LABELS[type]) return GRAPH_LABELS[type];
    if (type?.includes("raptor")) return "RAPTOR Tree";
    if (type === "table") return "Data Table";
    return "Document Text";
  };

  const textClasses = [styles.sourceText];
  if (!expanded) textClasses.push(styles.collapsed);
  if (chunkType === "graph_facts") textClasses.push(styles.sourcePreformatted);

  const cardClasses = [styles.sourceCard];
  if (isHighlighted) cardClasses.push(styles.sourceCardHighlighted);

  return (
    <div id={id} className={cardClasses.join(" ")}>
      <div className={styles.sourceHeader}>
        <div className={styles.sourceMeta}>
          {citationNumbers && citationNumbers.length > 0 && (
            <span
              className={styles.sourceCitationTag}
              title={`Referenced as citation ${citationNumbers.join(", ")} in answer`}
            >
              {citationNumbers.map((n) => `[${n}]`).join(" ")}
            </span>
          )}
          <span className={`${styles.sourceLabel} ${getBadgeClass(chunkType)}`}>
            {getLabel(chunkType)}
          </span>
          <span className={styles.sourceDocName}>{metadata.source}</span>
          {pageLabel && <span className={styles.sourcePage}>{pageLabel}</span>}
        </div>
        <button
          className={styles.sourceToggle}
          onClick={() => setExpanded(!expanded)}
          aria-label={expanded ? "Collapse source" : "Expand source"}
        >
          {expanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
        </button>
      </div>

      <div className={textClasses.join(" ")}>
        {source.text}
      </div>

      {expanded && typeof source.cross_encoder_score === "number" && (
        <div className={styles.sourceScore}>
          Relevance Score: {source.cross_encoder_score.toFixed(4)}
        </div>
      )}

      {expanded && isGraph && graphStats && (
        <div className={styles.sourceScore}>
          Graph retrieval: {graphStats.mode} mode · {graphStats.facts} facts · {graphStats.edges} edges explored · {graphStats.elapsed_ms} ms
        </div>
      )}
    </div>
  );
}
