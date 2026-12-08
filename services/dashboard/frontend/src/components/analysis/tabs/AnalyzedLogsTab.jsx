import { useCallback, useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Pagination } from "@astryxdesign/core/Pagination";
import {
  Workspace,
  WorkspaceDetail,
  WorkspaceList,
} from "../../common/workspace/Workspace.jsx";
import { Toolbar } from "../components/toolbar.jsx";
import styles from "../components/LogWorkspace.module.css";

const pageSize = 25;
const filters = { llm_status: "complete", actionable: "false" };

function formatTime(value) {
  if (!value) return "Unknown time";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function percent(value) {
  return value === null || value === undefined
    ? "Not reported"
    : `${Math.round(Number(value) * 100)}%`;
}

function severityClass(value = "") {
  const normalized = value.toLowerCase();
  if (normalized.includes("critical") || normalized.includes("error"))
    return "critical";
  if (normalized.includes("warn")) return "warning";
  return "normal";
}

function severityVariant(value = "") {
  const level = severityClass(value);
  return level === "critical"
    ? "error"
    : level === "warning"
      ? "warning"
      : "neutral";
}

export default function AnalyzedLogsTab() {
  const isEmbedded = true;
  const title = "Analyzed Logs";
  const description = "Events that completed reasoning-model analysis and do not require action.";
  const resultLabel = "analyzed logs";
  const itemFallback = "Analyzed log";
  const emptyTitle = "No analyzed logs";
  const emptyDescription = "The reasoning model has not completed any non-actionable analyses yet.";
  const [items, setItems] = useState([]);
  const [pagination, setPagination] = useState({ page: 1, pages: 1, total: 0 });
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [sort, setSort] = useState("newest");
  const [sourceInput, setSourceInput] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [sourceOptions, setSourceOptions] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [status, setStatus] = useState(`Loading ${resultLabel}…`);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(
    async ({ quiet = false } = {}) => {
      if (!quiet) setRefreshing(true);
      try {
        const [sortField, sortDirection] =
          sort === "source-desc"
            ? ["source", "desc"]
            : sort === "source-asc"
              ? ["source", "asc"]
              : ["newest", "desc"];
        const parameters = new URLSearchParams({
          ...filters,
          page: String(page),
          page_size: String(pageSize),
          q: submittedQuery,
          device_id: sourceId,
          sort: sortField,
          sort_direction: sortDirection,
        });
        const response = await fetch(`/api/analyses?${parameters}`, {
          cache: "no-store",
        });
        const body = await response.json();
        if (!response.ok || body.error)
          throw new Error(body.error || `Unable to load ${resultLabel}`);
        const nextItems = body.items || [];
        setItems(nextItems);
        setPagination(body.pagination || { page: 1, pages: 1, total: 0 });
        setSourceOptions(body.source_options || []);
        setSelectedId((current) =>
          nextItems.some((item) => item.source_event_id === current)
            ? current
            : nextItems[0]?.source_event_id || null,
        );
        setStatus("");
      } catch (error) {
        if (!quiet) setStatus(error.message);
      } finally {
        if (!quiet) setRefreshing(false);
      }
    },
    [filters, page, resultLabel, submittedQuery, sort, sourceId],
  );

  useEffect(() => {
    load();
    const timer = window.setInterval(() => load({ quiet: true }), 10000);
    return () => window.clearInterval(timer);
  }, [load]);

  const selected =
    items.find((item) => item.source_event_id === selectedId) || null;

  function search(event) {
    event.preventDefault();
    setPage(1);
    setSubmittedQuery(query.trim());
  }

  function filterSource(event) {
    event.preventDefault();
    const entered = sourceInput.trim();
    const option = sourceOptions.find(
      (candidate) =>
        candidate.id === entered ||
        candidate.name.toLowerCase() === entered.toLowerCase(),
    );
    setSourceId(option?.id || entered);
    if (option) setSourceInput(option.name);
    setPage(1);
  }

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div>
          {!isEmbedded && <p className={styles.eyebrow}>Analysis</p>}
          {isEmbedded ? <h2>{title}</h2> : <h1>{title}</h1>}
          <p>{description}</p>
        </div>
        <Button
          label="Refresh"
          variant="secondary"
          isLoading={refreshing}
          onClick={() => load()}
        />
      </header>
      <Toolbar
        pagination={pagination}
        query={query}
        submittedQuery={submittedQuery}
        onQueryChange={setQuery}
        onSearch={search}
        onClearSearch={() => {
          setQuery("");
          setSubmittedQuery("");
          setPage(1);
        }}
        sourceInput={sourceInput}
        sourceOptions={sourceOptions}
        sourceId={sourceId}
        onSourceInputChange={setSourceInput}
        onSourceFilter={filterSource}
        onClearSource={() => {
          setSourceInput("");
          setSourceId("");
          setPage(1);
        }}
        sort={sort}
        onSortChange={(value) => {
          setSort(value);
          setPage(1);
        }}
        status={status}
        resultLabel={resultLabel}
      />

      <Workspace>
        <WorkspaceList
          ariaLabel={resultLabel}
          headerStart="Log"
          headerEnd={
            pagination.total
              ? `${(pagination.page - 1) * pageSize + 1}–${Math.min(pagination.page * pageSize, pagination.total)}`
              : "0"
          }
          footer={
            pagination.pages > 1 ? (
              <Pagination
                page={pagination.page}
                totalPages={pagination.pages}
                onChange={setPage}
                variant="compact"
                size="sm"
                label={`${title} pagination`}
              />
            ) : null
          }
        >
          {items.map((item, index) => {
            const id = item.source_event_id || `${item.timestamp}-${index}`;
            return (
              <button
                type="button"
                key={id}
                className={styles.row}
                data-selected={selectedId === item.source_event_id}
                onClick={() => setSelectedId(item.source_event_id)}
              >
                <span
                  className={styles.severity}
                  data-level={severityClass(item.severity)}
                />
                <span className={styles.identity}>
                    <strong>{item.message || itemFallback}</strong>
                  <small>
                    {item.device_name || item.device_id || "Unknown source"} ·{" "}
                    {formatTime(item.timestamp)}
                  </small>
                </span>
                <Badge
                  className={styles.badge}
                  variant={severityVariant(item.severity)}
                  label={item.severity || "Unknown"}
                />
                <span className={styles.arrow}>›</span>
              </button>
            );
          })}
          {!items.length && !status && (
            <EmptyState
              className={styles.empty}
                title={emptyTitle}
                description={emptyDescription}
              isCompact
            />
          )}
        </WorkspaceList>

        <WorkspaceDetail>
          {selected ? (
            <>
              <div className={styles.detailHeader}>
                <div>
                  <span className={styles.sourceType}>
                    {selected.source_type || "source"}
                  </span>
                  <h2>{selected.message || itemFallback}</h2>
                  <p>
                    {selected.device_name ||
                      selected.device_id ||
                      "Unknown source"}{" "}
                    · {formatTime(selected.timestamp)}
                  </p>
                </div>
                <Badge
                  className={styles.largeBadge}
                  variant={severityVariant(selected.severity)}
                  label={selected.severity || "Unknown"}
                />
              </div>
              <div className={styles.metrics}>
                <div>
                  <span>Confidence</span>
                  <strong>{percent(selected.confidence)}</strong>
                </div>
                <div>
                  <span>Anomaly score</span>
                  <strong>{percent(selected.score)}</strong>
                </div>
                <div>
                  <span>Model tier</span>
                  <strong>{selected.llm_tier || "Rules"}</strong>
                </div>
                <div>
                  <span>Context events</span>
                  <strong>{selected.context_count ?? 0}</strong>
                </div>
              </div>
              <div className={styles.section}>
                <h3>Likely cause</h3>
                <p>{selected.cause || "No cause was provided."}</p>
              </div>
              <div className={styles.section}>
                <h3>Suggested actions</h3>
                {selected.fixes?.length ? (
                  <ol>
                    {selected.fixes.map((fix, index) => (
                      <li key={`${fix}-${index}`}>{fix}</li>
                    ))}
                  </ol>
                ) : (
                  <p>No remediation steps were provided.</p>
                )}
              </div>
              {selected.reasons?.length || selected.routing_reasons?.length ? (
                <div className={styles.section}>
                  <h3>Why it was flagged</h3>
                  <div className={styles.tags}>
                    {[
                      ...(selected.reasons || []),
                      ...(selected.routing_reasons || []),
                    ].map((reason, index) => (
                      <span key={`${reason}-${index}`}>
                        {String(reason).replaceAll("_", " ")}
                      </span>
                    ))}
                  </div>
                </div>
              ) : null}
              {selected.llm_error && (
                <Banner
                  status="warning"
                  title="Analysis warning"
                  description={selected.llm_error}
                />
              )}
            </>
          ) : (
            <EmptyState
              className={styles.empty}
              title={`Select a ${itemFallback.toLowerCase()}`}
              description="Choose a log to view its details."
              isCompact
            />
          )}
        </WorkspaceDetail>
      </Workspace>
    </div>
  );
}
