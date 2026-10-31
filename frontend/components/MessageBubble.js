import { useState, useMemo, useRef, useCallback } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Zap, Network, BookOpen } from "lucide-react";
import SourceCard from "./SourceCard";
import CitationPill from "./CitationPill";
import InteractiveChart from "./InteractiveChart";
import { parseCitations } from "@/lib/citations";
import styles from "@/styles/Home.module.css";

const markdownPlugins = [remarkGfm];

export default function MessageBubble({ message, onOpenGraph }) {
  const isUser = message.role === "user";
  const rowClass = isUser ? styles.rowUser : styles.rowAi;
  let bubbleClass = isUser ? styles.bubbleUser : styles.bubbleAi;
  if (message.isError) bubbleClass = styles.bubbleError;

  const bubbleIdRef = useRef(`msg-${Math.random().toString(36).slice(2, 8)}`);
  const bubbleId = bubbleIdRef.current;

  const [highlightedSourceIdx, setHighlightedSourceIdx] = useState(null);
  const [forcedExpandIdx, setForcedExpandIdx] = useState(null);

  // Parse inline citations and format markdown
  const { processedMarkdown, citationMap, uniqueCitations, sourceCitationMap } = useMemo(() => {
    if (isUser || message.isError || !message.content) {
      return {
        processedMarkdown: message.content || "",
        citationMap: {},
        uniqueCitations: [],
        sourceCitationMap: {},
      };
    }
    return parseCitations(message.content, message.sources || []);
  }, [isUser, message.isError, message.content, message.sources]);

  const handleJumpToSource = useCallback(
    (citation) => {
      if (!citation) return;
      let targetIdx = citation.sourceIndex;

      // Fallback matching by document name if sourceIndex is -1
      if ((targetIdx === undefined || targetIdx < 0) && message.sources && message.sources.length > 0) {
        const docLower = (citation.docName || "").toLowerCase();
        targetIdx = message.sources.findIndex((s) => {
          const sName = (s?.metadata?.source || "").toLowerCase();
          return sName && (sName === docLower || sName.includes(docLower) || docLower.includes(sName));
        });
      }

      if (targetIdx !== undefined && targetIdx >= 0) {
        setForcedExpandIdx(targetIdx);
        setHighlightedSourceIdx(targetIdx);

        const cardElem = document.getElementById(`${bubbleId}-source-${targetIdx}`);
        if (cardElem) {
          cardElem.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }

        setTimeout(() => {
          setHighlightedSourceIdx((prev) => (prev === targetIdx ? null : prev));
        }, 2500);
      }
    },
    [bubbleId, message.sources]
  );

  const markdownComponents = useMemo(
    () => ({
      table({ node, ...props }) {
        return (
          <div className={styles.tableWrapper}>
            <table className={styles.markdownTable} {...props} />
          </div>
        );
      },
      a({ node, href, children, ...props }) {
        if (href && href.startsWith("#citation-")) {
          const citIndex = parseInt(href.replace("#citation-", ""), 10);
          const citation = citationMap[citIndex];
          return (
            <CitationPill
              key={citIndex}
              index={citIndex}
              citation={citation}
              onSelect={handleJumpToSource}
            />
          );
        }
        return <a target="_blank" rel="noopener noreferrer" href={href} {...props}>{children}</a>;
      },
      code({ node, className, children, ...props }) {
        const match = /language-(\w+)/.exec(className || "");
        const rawCode = String(children).replace(/\n$/, "");
        const isBlock = Boolean(match) || rawCode.includes("\n");

        if (match && match[1] === "chart") {
          try {
            const chartSpec = JSON.parse(rawCode);
            return <InteractiveChart chartSpec={chartSpec} />;
          } catch {
            // Fall back to standard code block if JSON is incomplete or invalid
          }
        }

        if (isBlock) {
          return (
            <pre className={styles.codeBlock}>
              <code className={className} {...props}>
                {children}
              </code>
            </pre>
          );
        }

        return (
          <code className={styles.inlineCode} {...props}>
            {children}
          </code>
        );
      },
    }),
    [citationMap, handleJumpToSource]
  );

  const handleOpenGraph = () => {
    if (onOpenGraph) {
      onOpenGraph(message.traversed_graph);
    }
  };

  return (
    <div className={`${styles.messageRow} ${rowClass}`}>
      <div className={`${styles.bubble} ${bubbleClass}`}>
        {message.strategy_used && (
          <div className={styles.strategyBadge}>
            <Zap size={12} />
            Routed via {message.strategy_used}
            {message.fallback_strategy && ` → ${message.fallback_strategy} fallback`}
          </div>
        )}

        <div className={styles.bubbleContent}>
          {isUser || message.isError ? (
            message.content
          ) : (
            <ReactMarkdown
              remarkPlugins={markdownPlugins}
              components={markdownComponents}
            >
              {processedMarkdown}
            </ReactMarkdown>
          )}
        </div>

        {/* References Summary Bar - quick glance for cited sources */}
        {!isUser && !message.isError && uniqueCitations.length > 0 && (
          <div className={styles.referencesBar}>
            <span className={styles.referencesBarLabel}>
              <BookOpen size={11} style={{ marginRight: 4, verticalAlign: -1 }} />
              Sources Referenced:
            </span>
            <div className={styles.referencesBarList}>
              {uniqueCitations.map((cit) => (
                <button
                  key={cit.index}
                  type="button"
                  className={styles.referenceChip}
                  onClick={() => handleJumpToSource(cit)}
                  title={`View source: ${cit.docName} ${cit.page}`}
                >
                  <span className={styles.referenceChipIndex}>[{cit.index}]</span>
                  <span className={styles.referenceChipName}>{cit.docName}</span>
                  {cit.page && <span className={styles.referenceChipPage}>{cit.page}</span>}
                </button>
              ))}
            </div>
          </div>
        )}

        {message.traversed_graph?.nodes?.length > 0 && (
          <button
            type="button"
            className={styles.graphTriggerBtn}
            onClick={handleOpenGraph}
          >
            <Network size={13} />
            <span>
              View Traversed Subgraph ({message.traversed_graph.nodes.length} nodes)
            </span>
          </button>
        )}

        {message.sources && message.sources.length > 0 && (
          <div className={styles.sourcesSection}>
            <h4 className={styles.sourcesTitle}>Grounding Sources ({message.sources.length})</h4>
            <div>
              {message.sources.map((source, sIdx) => (
                <SourceCard
                  key={sIdx}
                  id={`${bubbleId}-source-${sIdx}`}
                  source={source}
                  citationNumbers={sourceCitationMap[sIdx] || []}
                  isHighlighted={highlightedSourceIdx === sIdx}
                  forceExpand={forcedExpandIdx === sIdx}
                />
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}