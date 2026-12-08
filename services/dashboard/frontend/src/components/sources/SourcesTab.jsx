import { useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { DateInput } from "@astryxdesign/core/DateInput";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import styles from "./SourcesTab.module.css";

const fieldNames = [
  "id",
  "timestamp",
  "severity",
  "message",
  "category",
  "event_type",
];

function isApplication(item) {
  return item.type === "application";
}

const templates = {
  application: {
    type: "application",
    id: "new-application",
    name: "New application",
    history_mode: "new_only",
    history_since: "",
    field_map: {
      id: "id",
      timestamp: "timestamp",
      severity: "severity",
      message: "message",
      category: "category",
      event_type: "type",
    },
    sources: [
      {
        id: "service-log",
        type: "file",
        path: "/application-sources/app.jsonl",
        format: "jsonl",
        max_records: 1000,
      },
    ],
  },
  redfish: {
    type: "redfish",
    id: "new-device",
    name: "New Redfish device",
    service_root_url: "https://",
    log_sources: ["/redfish/v1/Systems/1/LogServices/EventLog/Entries"],
    telemetry_sources: [],
    username_env: "",
    password_env: "",
    verify_tls: true,
    history_mode: "new_only",
    history_since: "",
  },
};

function uniqueId(base, items) {
  const used = new Set(items.map((item) => item.id));
  if (!used.has(base)) return base;
  let suffix = 2;
  while (used.has(`${base}-${suffix}`)) suffix += 1;
  return `${base}-${suffix}`;
}

function lines(value) {
  return (value || []).join("\n");
}

function parseLines(value) {
  return value
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function Input({
  label,
  value = "",
  onChange,
  type = "text",
  required = false,
  ...props
}) {
  if (type === "date") {
    return (
      <DateInput
        label={label}
        value={value || undefined}
        onChange={(next) => onChange(next || "")}
        isRequired={required}
        width="100%"
        {...props}
      />
    );
  }
  if (type === "number") {
    return (
      <NumberInput
        label={label}
        value={Number(value)}
        onChange={onChange}
        isRequired={required}
        width="100%"
        {...props}
      />
    );
  }
  return (
    <TextInput
      label={label}
      type={type}
      value={value}
      onChange={onChange}
      isRequired={required}
      width="100%"
      {...props}
    />
  );
}

function sourceBadge(item) {
  const label =
    item.type === "application"
      ? "APP"
      : item.type === "redfish"
        ? "BMC"
        : "API";
  const variant =
    item.type === "application"
      ? "success"
      : item.type === "redfish"
        ? "info"
        : "warning";
  return <Badge label={label} variant={variant} />;
}

function activityVariant(level) {
  if (level === "success") return "success";
  if (level === "warning") return "warning";
  if (level === "error") return "error";
  return "neutral";
}

function HistoryPolicy({ item, onChange }) {
  const mode = item.history_mode || "new_only";
  return (
    <>
      <label className={styles.field}>
        <span>Historical events</span>
        <select
          value={mode}
          onChange={(event) => {
            const nextMode = event.target.value;
            onChange({
              ...item,
              history_mode: nextMode,
              history_since:
                nextMode === "all"
                  ? ""
                  : nextMode === "new_only"
                    ? new Date().toISOString()
                    : item.history_since ||
                      new Date().toISOString().slice(0, 10),
            });
          }}
        >
          <option value="new_only">Start now — ignore current history</option>
          <option value="since">Events since a date</option>
          <option value="all">All available events</option>
        </select>
      </label>
      {mode === "since" && (
        <Input
          label="Include events since"
          type="date"
          value={(item.history_since || "").slice(0, 10)}
          onChange={(value) => onChange({ ...item, history_since: value })}
        />
      )}
      <p className={styles.credentialNote}>
        {mode === "new_only"
          ? "Existing records are checkpointed without analysis. Only records discovered after the source is saved are ingested."
          : mode === "since"
            ? "Only dated records on or after the selected date are ingested. Undated historical records are excluded."
            : "All available history is ingested. Choose this only when you explicitly want a full backfill."}
      </p>
    </>
  );
}

function AppInput({ source, onChange, onRemove }) {
  const set = (key, value) => onChange({ ...source, [key]: value });
  return (
    <Card className={styles.inputCard} variant="muted" padding={3}>
      <div className={styles.inputHead}>
        <select
          value={source.type}
          onChange={(event) => {
            const type = event.target.value;
            const base = {
              id: source.id,
              type,
              max_records: source.max_records || 1000,
            };
            onChange(
              type === "file"
                ? {
                    ...base,
                    path: "/application-sources/app.jsonl",
                    format: "jsonl",
                  }
                : type === "http"
                  ? { ...base, url: "https://", records_path: "" }
                  : {
                      ...base,
                      driver: "sqlite",
                      path: "/application-sources/app.db",
                      table: "",
                      order_column: "id",
                    },
            );
          }}
        >
          <option value="file">File</option>
          <option value="http">HTTP</option>
          <option value="database">SQLite</option>
        </select>
        <Button
          label="Remove input"
          variant="ghost"
          size="sm"
          onClick={onRemove}
        />
      </div>
      <div className={styles.fieldGrid}>
        <Input
          label="Input ID"
          value={source.id}
          onChange={(value) => set("id", value)}
        />
        {source.type === "file" && (
          <>
            <Input
              label="Container path"
              value={source.path}
              onChange={(value) => set("path", value)}
            />
            <label className={styles.field}>
              <span>Format</span>
              <select
                value={source.format || "auto"}
                onChange={(event) => set("format", event.target.value)}
              >
                <option value="auto">Auto</option>
                <option value="json">JSON</option>
                <option value="jsonl">JSONL</option>
              </select>
            </label>
          </>
        )}
        {source.type === "http" && (
          <>
            <Input
              label="Endpoint URL"
              type="url"
              value={source.url}
              onChange={(value) => set("url", value)}
            />
            <Input
              label="Records path"
              value={source.records_path}
              placeholder="payload.events"
              onChange={(value) => set("records_path", value)}
            />
            <Input
              label="Headers environment variable"
              value={source.headers_env}
              onChange={(value) => set("headers_env", value)}
            />
          </>
        )}
        {source.type === "database" && (
          <>
            <Input
              label="Database path"
              value={source.path}
              onChange={(value) => set("path", value)}
            />
            <Input
              label="Table"
              value={source.table}
              onChange={(value) => set("table", value)}
            />
            <Input
              label="Order column"
              value={source.order_column || "id"}
              onChange={(value) => set("order_column", value)}
            />
          </>
        )}
        <Input
          label="Max records"
          type="number"
          min="1"
          max="10000"
          value={source.max_records || 1000}
          onChange={(value) => set("max_records", Number(value))}
        />
      </div>
    </Card>
  );
}

function IngestionActivity({ sourceId }) {
  const [items, setItems] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    async function refresh() {
      try {
        const response = await fetch(
          `/api/sources/${encodeURIComponent(sourceId)}/activity?limit=100`,
          { cache: "no-store" },
        );
        const body = await response.json();
        if (!response.ok || body.error)
          throw new Error(body.error || "Unable to load ingestion activity");
        if (active) {
          setItems(body.items || []);
          setError("");
        }
      } catch (requestError) {
        if (active) setError(requestError.message);
      }
    }
    setItems([]);
    setError("");
    refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [sourceId]);

  return (
    <Card className={styles.activity} padding={0} variant="muted">
      <div className={styles.activityHeader}>
        <div>
          <h3>Ingestion activity</h3>
          <p>Latest 100 operational events since the forwarder started.</p>
        </div>
        <span className={styles.live}>
          <StatusDot variant="success" label="Live" isPulsing />
          Live · {items.length}
        </span>
      </div>
      {error && (
        <Banner
          status="error"
          title="Unable to load activity"
          description={error}
          container="section"
        />
      )}
      <div className={styles.activityFeed}>
        {items.map((event) => {
          const failures = event.details?.failures || [];
          const detail =
            event.details?.error ||
            (failures.length ? failures.join("; ") : "");
          return (
            <div
              className={styles.activityRow}
              data-level={event.level}
              key={event.id}
            >
              <StatusDot
                variant={activityVariant(event.level)}
                label={event.level || "Activity"}
              />
              <time title={event.timestamp}>
                {new Date(event.timestamp).toLocaleTimeString()}
              </time>
              <span>
                <strong>{event.message}</strong>
                {detail && <small>{detail}</small>}
              </span>
            </div>
          );
        })}
        {!items.length && !error && (
          <EmptyState
            title="Waiting for activity"
            description="This source has not completed an ingestion poll since the forwarder started."
            isCompact
          />
        )}
      </div>
    </Card>
  );
}

function SourceEditor({ item, onChange, onRemove, onSave }) {
  const set = (key, value) => onChange({ ...item, [key]: value });
  const device = !isApplication(item);
  const [logDraft, setLogDraft] = useState(lines(item.log_sources));
  const [telemetryDraft, setTelemetryDraft] = useState(
    (item.telemetry_sources || [])
      .map((source) => `${source.type || "resource"} | ${source.path || ""}`)
      .join("\n"),
  );
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [reanalyzing, setReanalyzing] = useState(false);
  const reanalyzeSince = (item.history_since || "").slice(0, 10);

  useEffect(() => {
    setLogDraft(lines(item.log_sources));
    setTelemetryDraft(
      (item.telemetry_sources || [])
        .map((source) => `${source.type || "resource"} | ${source.path || ""}`)
        .join("\n"),
    );
  }, [item.id]);

  function updateLogs(value) {
    setLogDraft(value);
    set("log_sources", parseLines(value));
  }

  function updateTelemetry(value) {
    setTelemetryDraft(value);
    const resources = parseLines(value)
      .map((line) => {
        const separator = line.indexOf("|");
        if (separator === -1) return { type: "resource", path: line };
        return {
          type: line.slice(0, separator).trim() || "resource",
          path: line.slice(separator + 1).trim(),
        };
      })
      .filter((source) => source.path);
    set("telemetry_sources", resources);
  }

  async function testConnection() {
    setTesting(true);
    setTestResult(null);
    try {
      const response = await fetch(
        `/api/sources/${encodeURIComponent(item.id)}/test`,
        { method: "POST" },
      );
      const body = await response.json();
      if (!response.ok || body.error)
        throw new Error(body.error || "Connection test failed");
      setTestResult(body);
    } catch (error) {
      setTestResult({ ok: false, error: error.message, checks: [] });
    } finally {
      setTesting(false);
    }
  }

  async function reanalyzeHistory() {
    const windowDescription = reanalyzeSince
      ? ` dated ${reanalyzeSince} or later`
      : "";
    if (
      !window.confirm(
        `Re-analyze existing Graylog events${windowDescription} for this source? This queues them through the current scoring and model flow again.`,
      )
    )
      return;
    setReanalyzing(true);
    try {
      await onSave();
      const response = await fetch(
        `/api/sources/${encodeURIComponent(item.id)}/reanalyze`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ history_since: reanalyzeSince }),
        },
      );
      const body = await response.json();
      if (!response.ok || body.error)
        throw new Error(body.error || "Unable to queue source re-analysis");
      setTestResult({
        ok: true,
        title: "Source re-analysis queued",
        duration_ms: 0,
        checks: [
          {
            name: "Existing Graylog history",
            target: item.id,
            ok: true,
            detail: `${body.events_queued} event(s) queued; ${body.jobs_removed} completed reasoning result(s) cleared`,
            duration_ms: 0,
          },
        ],
      });
    } catch (error) {
      setTestResult({
        ok: false,
        title: "Source re-analysis failed",
        error: error.message,
        checks: [],
      });
    } finally {
      setReanalyzing(false);
    }
  }
  const addInput = (type) => {
    const number = (item.sources || []).length + 1;
    const base =
      type === "file"
        ? {
            id: `file-${number}`,
            type,
            path: "/application-sources/app.jsonl",
            format: "jsonl",
          }
        : type === "http"
          ? { id: `http-${number}`, type, url: "https://" }
          : {
              id: `database-${number}`,
              type,
              driver: "sqlite",
              path: "/application-sources/app.db",
              table: "",
              order_column: "id",
            };
    set("sources", [...(item.sources || []), base]);
  };
  return (
    <Card className={styles.card} padding={0}>
      <div className={styles.editorHeader}>
        {sourceBadge(item)}
        <span>
          <strong>{item.name || item.id}</strong>
          <small>
            {item.id} · {item.type}
          </small>
        </span>
        <Button
          label="Test connection"
          variant="secondary"
          size="sm"
          isLoading={testing}
          onClick={testConnection}
        />
      </div>
      {testResult && (
        <Banner
          status={testResult.ok ? "success" : "error"}
          title={
            testResult.title ||
            (testResult.ok ? "Connection successful" : "Connection failed")
          }
          description={
            testResult.error ||
            (testResult.duration_ms !== undefined
              ? `${testResult.duration_ms} ms`
              : undefined)
          }
          container="section"
          collapsible={false}
        >
          {(testResult.checks || []).map((check, index) => (
            <div className={styles.testCheck} key={`${check.name}-${index}`}>
              <StatusDot
                variant={check.ok ? "success" : "error"}
                label={check.ok ? "Passed" : "Failed"}
              />
              <span>
                <strong>{check.name}</strong>
                <small>{check.target}</small>
                <small>
                  {check.detail} · {check.duration_ms} ms
                </small>
              </span>
            </div>
          ))}
        </Banner>
      )}
      <div className={styles.editor}>
        <div className={styles.fieldGrid}>
          <Input
            label="Name"
            value={item.name}
            onChange={(value) => set("name", value)}
          />
          <Input
            label="Source ID"
            value={item.id}
            pattern="[A-Za-z0-9](?:[A-Za-z0-9._]|-)*"
            onChange={(value) => set("id", value)}
          />
        </div>
        <div className={styles.historyPolicy}>
          <HistoryPolicy item={item} onChange={onChange} />
        </div>

        {item.type === "application" && (
          <>
            <div className={styles.sectionHead}>
              <div>
                <h3>Inputs</h3>
                <p>
                  Files, JSON endpoints, and SQLite tables polled for this
                  application.
                </p>
              </div>
              <div className={styles.addGroup}>
                <Button
                  label="Add file"
                  variant="secondary"
                  size="sm"
                  onClick={() => addInput("file")}
                />
                <Button
                  label="Add HTTP"
                  variant="secondary"
                  size="sm"
                  onClick={() => addInput("http")}
                />
                <Button
                  label="Add SQLite"
                  variant="secondary"
                  size="sm"
                  onClick={() => addInput("database")}
                />
              </div>
            </div>
            <div className={styles.inputs}>
              {(item.sources || []).map((source, sourceIndex) => (
                <AppInput
                  key={`${source.id}-${sourceIndex}`}
                  source={source}
                  onChange={(next) =>
                    set(
                      "sources",
                      item.sources.map((current, i) =>
                        i === sourceIndex ? next : current,
                      ),
                    )
                  }
                  onRemove={() =>
                    set(
                      "sources",
                      item.sources.filter((_, i) => i !== sourceIndex),
                    )
                  }
                />
              ))}
            </div>
            <details className={styles.advanced}>
              <summary>Field mapping</summary>
              <div className={styles.fieldGrid}>
                {fieldNames.map((name) => (
                  <Input
                    key={name}
                    label={name.replace("_", " ")}
                    value={(item.field_map || {})[name] || ""}
                    onChange={(value) =>
                      set("field_map", {
                        ...(item.field_map || {}),
                        [name]: value,
                      })
                    }
                  />
                ))}
              </div>
            </details>
          </>
        )}

        {item.type === "redfish" && (
          <>
            <div className={styles.fieldGrid}>
              <Input
                label="Service root URL"
                type="url"
                value={item.service_root_url}
                placeholder="https://redfish.example.com/redfish/v1"
                onChange={(value) => set("service_root_url", value)}
              />
              <Input
                label="Username environment variable"
                value={item.username_env}
                onChange={(value) => set("username_env", value)}
              />
              <Input
                label="Password environment variable"
                value={item.password_env}
                onChange={(value) => set("password_env", value)}
              />
              <Input
                label="CA file"
                value={item.ca_file}
                placeholder="/config/certs/device-ca.pem"
                onChange={(value) => set("ca_file", value)}
              />
            </div>
            <CheckboxInput
              label="Verify TLS certificate"
              value={item.verify_tls !== false}
              onChange={(checked) => set("verify_tls", checked)}
            />
            <div className={styles.textareas}>
              <TextArea
                label="Log collection paths"
                description="One path per line"
                rows={4}
                value={logDraft}
                placeholder={
                  "/redfish/v1/Systems/1/LogServices/EventLog/Entries\n/redfish/v1/Managers/1/LogServices/SEL/Entries"
                }
                onChange={updateLogs}
              />
              <TextArea
                label="Telemetry resources"
                description="Type | path, one per line"
                rows={4}
                value={telemetryDraft}
                placeholder={
                  "thermal | /redfish/v1/Chassis/1/Thermal\npower | /redfish/v1/Chassis/1/Power"
                }
                onChange={updateTelemetry}
              />
            </div>
          </>
        )}

        <section className={styles.reanalyzePanel}>
          <div>
            <h3>Re-analyze existing Graylog data</h3>
            <p>
              Run this source’s completed raw events through the current
              analyzer and model rules again. Changing the date also updates and
              saves this source’s history-since policy.
            </p>
          </div>
          <div className={styles.reanalyzeControls}>
            <Input
              label="History since date"
              type="date"
              required
              width="180px"
              value={reanalyzeSince}
              onChange={(value) =>
                onChange({
                  ...item,
                  history_mode: "since",
                  history_since: value,
                })
              }
            />
            <Button
              label="Re-analyze Graylog history"
              variant="secondary"
              size="sm"
              isLoading={reanalyzing}
              onClick={reanalyzeHistory}
            />
          </div>
        </section>
        <IngestionActivity sourceId={item.id} />
        <div className={styles.dangerRow}>
          <Button
            label={`Remove ${device ? "device" : "application"}`}
            variant="destructive"
            size="sm"
            onClick={onRemove}
          />
        </div>
      </div>
    </Card>
  );
}

export default function SourcesTab() {
  const [document, setDocument] = useState({ devices: [] });
  const [filter, setFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [selectedIndex, setSelectedIndex] = useState(null);
  const [message, setMessage] = useState("Loading sources…");
  const [saving, setSaving] = useState(false);
  const [ingestion, setIngestion] = useState({ running: false, loading: true });
  const pageSize = 50;

  useEffect(() => {
    fetch("/api/sources", { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json();
        if (!response.ok || body.error)
          throw new Error(body.error || "Unable to load sources");
        setDocument(body);
        setSelectedIndex(body.devices.length ? 0 : null);
        setMessage("");
      })
      .catch((error) => setMessage(error.message));
    fetch("/api/ingestion", { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json();
        if (!response.ok)
          throw new Error(body.error || "Unable to load ingestion state");
        setIngestion({ running: Boolean(body.running), loading: false });
        if (body.error) setMessage(body.error);
      })
      .catch((error) => {
        setIngestion({ running: false, loading: false });
        setMessage(error.message);
      });
  }, []);

  const counts = useMemo(
    () => ({
      applications: document.devices.filter(isApplication).length,
      devices: document.devices.filter((item) => !isApplication(item)).length,
    }),
    [document.devices],
  );
  const matched = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return document.devices
      .map((item, index) => ({ item, index }))
      .filter(
        ({ item }) =>
          filter === "all" ||
          (filter === "applications"
            ? isApplication(item)
            : !isApplication(item)),
      )
      .filter(
        ({ item }) =>
          !needle ||
          `${item.name || ""} ${item.id || ""} ${item.type || ""}`
            .toLowerCase()
            .includes(needle),
      );
  }, [document.devices, filter, query]);
  const pages = Math.max(1, Math.ceil(matched.length / pageSize));
  const currentPage = Math.min(page, pages);
  const visible = matched.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize,
  );
  const selected =
    selectedIndex === null ? null : document.devices[selectedIndex];

  function add(type) {
    const id = uniqueId(templates[type].id, document.devices);
    const index = document.devices.length;
    const next = { ...templates[type], id };
    next.history_since = new Date().toISOString();
    setDocument({ ...document, devices: [...document.devices, next] });
    setFilter(type === "redfish" ? "devices" : "applications");
    setQuery("");
    setPage(Math.floor(index / pageSize) + 1);
    setSelectedIndex(index);
    setMessage("Unsaved changes");
  }

  function change(index, next) {
    setDocument({
      ...document,
      devices: document.devices.map((item, i) => (i === index ? next : item)),
    });
    setMessage("Unsaved changes");
  }

  async function save(rethrow = false) {
    setSaving(true);
    setMessage("Saving…");
    try {
      const response = await fetch("/api/sources", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(document),
      });
      const body = await response.json();
      if (!response.ok || body.error)
        throw new Error(body.error || "Unable to save sources");
      setDocument(body);
      setMessage(
        body.poll_triggered
          ? "Saved. Polling sources now."
          : "Saved. Ingestion remains paused until you start it.",
      );
      return body;
    } catch (error) {
      setMessage(error.message);
      if (rethrow) throw error;
      return null;
    } finally {
      setSaving(false);
    }
  }

  async function toggleIngestion() {
    const starting = !ingestion.running;
    setIngestion((current) => ({ ...current, loading: true }));
    setMessage(
      starting
        ? "Saving sources before ingestion starts…"
        : "Pausing ingestion…",
    );
    try {
      if (starting) await save(true);
      const response = await fetch(
        `/api/ingestion/${starting ? "start" : "pause"}`,
        { method: "POST" },
      );
      const body = await response.json();
      if (!response.ok || body.error)
        throw new Error(
          body.error || `Unable to ${starting ? "start" : "pause"} ingestion`,
        );
      setIngestion({ running: Boolean(body.running), loading: false });
      setMessage(
        body.running
          ? "Ingestion started. New records and explicitly selected history will be processed."
          : "Ingestion paused. No new source polling will begin.",
      );
    } catch (error) {
      setIngestion((current) => ({ ...current, loading: false }));
      setMessage(error.message);
    }
  }

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div>
          <p className={styles.eyebrow}>Ingestion</p>
          <h1>Sources</h1>
          <p>
            Configure the applications and infrastructure devices that feed the
            analysis pipeline.
          </p>
        </div>
        <div className={styles.actions}>
          <span className={styles.ingestionState}>
            <StatusDot
              variant={ingestion.running ? "success" : "warning"}
              label={ingestion.running ? "Running" : "Paused"}
              isPulsing={ingestion.running}
            />
            {ingestion.running ? "Ingestion running" : "Ingestion paused"}
          </span>
          <Button
            label={ingestion.running ? "Pause ingestion" : "Start ingestion"}
            variant={ingestion.running ? "secondary" : "primary"}
            size="sm"
            isLoading={ingestion.loading}
            isDisabled={saving}
            onClick={toggleIngestion}
          />
          <Button
            label="Add application"
            variant="secondary"
            size="sm"
            onClick={() => add("application")}
          />
          <Button
            label="Add Redfish device"
            variant="secondary"
            size="sm"
            onClick={() => add("redfish")}
          />
          <Button
            label="Save changes"
            variant="primary"
            size="sm"
            isLoading={saving}
            onClick={() => save()}
          />
        </div>
      </header>
      <div className={styles.toolbar}>
        <div className={styles.filters}>
          {[
            ["all", "All", counts.applications + counts.devices],
            ["applications", "Applications", counts.applications],
            ["devices", "Devices", counts.devices],
          ].map(([key, label, count]) => (
            <Button
              label={
                <>
                  {label}
                  <Badge
                    label={count}
                    variant={filter === key ? "info" : "neutral"}
                  />
                </>
              }
              variant={filter === key ? "secondary" : "ghost"}
              size="sm"
              key={key}
              onClick={() => {
                setFilter(key);
                setPage(1);
              }}
            />
          ))}
        </div>
        <div className={styles.search}>
          <TextInput
            label="Search sources"
            type="search"
            value={query}
            placeholder="Name, ID, or type"
            hasClear
            width="100%"
            onChange={(value) => {
              setQuery(value);
              setPage(1);
            }}
          />
        </div>
        {message && (
          <p
            className={
              message.includes("failed") ||
              message.includes("requires") ||
              message.includes("Unable")
                ? styles.error
                : styles.message
            }
          >
            {message}
          </p>
        )}
      </div>
      <div className={styles.workspace}>
        <Card
          className={styles.sourcePanel}
          padding={0}
          aria-label="Source list"
        >
          <div className={styles.listHeader}>
            <span>{matched.length.toLocaleString()} sources</span>
            <span>
              Showing {visible.length ? (currentPage - 1) * pageSize + 1 : 0}–
              {Math.min(currentPage * pageSize, matched.length)}
            </span>
          </div>
          <div className={styles.compactList}>
            {visible.map(({ item, index }) => (
              <button
                type="button"
                key={`${item.id}-${index}`}
                className={styles.sourceRow}
                data-selected={selectedIndex === index}
                onClick={() => setSelectedIndex(index)}
              >
                {sourceBadge(item)}
                <span className={styles.rowIdentity}>
                  <strong>{item.name || item.id}</strong>
                  <small>{item.id}</small>
                </span>
                <span className={styles.rowType}>{item.type}</span>
                <span className={styles.rowArrow}>›</span>
              </button>
            ))}
            {visible.length === 0 && (
              <EmptyState
                title="No matching sources"
                description="Try another search or source type."
                isCompact
              />
            )}
          </div>
          {pages > 1 && (
            <div className={styles.pagination}>
              <Button
                label="Previous"
                variant="ghost"
                size="sm"
                isDisabled={currentPage === 1}
                onClick={() => setPage(currentPage - 1)}
              />
              <span>
                Page {currentPage} of {pages}
              </span>
              <Button
                label="Next"
                variant="ghost"
                size="sm"
                isDisabled={currentPage === pages}
                onClick={() => setPage(currentPage + 1)}
              />
            </div>
          )}
        </Card>
        <div className={styles.detailPanel}>
          {selected ? (
            <SourceEditor
              item={selected}
              onChange={(next) => change(selectedIndex, next)}
              onSave={() => save(true)}
              onRemove={() => {
                const nextDevices = document.devices.filter(
                  (_, i) => i !== selectedIndex,
                );
                setDocument({ ...document, devices: nextDevices });
                setSelectedIndex(
                  nextDevices.length
                    ? Math.min(selectedIndex, nextDevices.length - 1)
                    : null,
                );
                setMessage("Unsaved changes");
              }}
            />
          ) : (
            <Card>
              <EmptyState
                title="Select a source"
                description="Choose a source from the list to configure it."
                isCompact
              />
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
