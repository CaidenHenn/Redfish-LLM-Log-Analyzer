<p align="center">
  <img src="readme-images/llm-analyzer.gif" alt="LLM Analyzer processing Redfish events from ingestion through analysis" width="100%">
</p>

# Redfish LLM Log Analyzer

This project runs three continuously changing Redfish device simulators, forwards new events to Graylog,
detects patterns and anomalies in a standalone scoring module, and writes explanations from the
Ollama service running on the host computer back to Graylog. Most Python
services use only the standard library; the LLM manager uses
FastAPI and Uvicorn for its HTTP API.

It demonstrates an end-to-end observability and AI engineering workflow:
multi-device data ingestion, durable event processing, deterministic anomaly
detection, cost-aware model routing, local LLM inference, and an operator-focused
React dashboard—all packaged as a reproducible Docker Compose environment.

```text
3 x services/redfish/app.py or real BMCs (Redfish)
    -> services/forwarder/forwarder.py (multi-device polling + GELF HTTP)
    -> Graylog: pipeline=redfish_raw
    -> services/analyzer/analyzer.py (search + context + orchestration)
    -> services/analyzer/scoring.py (deterministic detection + priority score)
    -> analyzer POST /v1/systemone (optional 4B model scoring endpoint)
    -> services/llm_manager/server.py (reasoning-only durable queue)
    -> Ollama 9B reasoning (gated anomalies only)
    -> Graylog: pipeline=redfish_analysis
```

Graylog is the searchable event store and UI. Local SQLite files give the
forwarder and analyzer durable deduplication/checkpoint state because Graylog is
not a message queue.

The forwarder polls only the explicit `log_sources` and `telemetry_sources`
allowlisted for each device. Telemetry is sampled every 60 seconds. All samples
are stored as `pipeline:redfish_telemetry`; health and threshold breaches are
additionally emitted into `pipeline:redfish_raw` for deterministic scoring and
possible LLM review. No runtime service discovery is performed.

## Product tour

### Actionable LLM-assisted analysis

Critical and anomalous events are presented with confidence, anomaly score,
supporting context, likely cause, and concrete remediation steps.

![Analysis dashboard showing a critical fan event with likely cause and suggested actions](readme-images/analysis.png)

### Multi-device source management

The dashboard manages Redfish devices, collection paths, telemetry resources,
credentials, TLS settings, history policy, connection tests, and ingestion state.

![Source management dashboard configured with three Redfish simulators](readme-images/sources.png)

### Configurable decision routing

Operators can tune deterministic screening rules, context windows, repetition
thresholds, sensor-group bursts, and shared-device queue optimization without
changing application code.

![Configuration dashboard for deterministic routing and model queue optimization](readme-images/configuration.png)

## Start the stack

Graylog/OpenSearch needs several gigabytes of Docker memory. On Linux,
OpenSearch also requires `vm.max_map_count=262144`.

```powershell
docker compose up --build -d
```

The first start downloads Graylog, MongoDB, and OpenSearch, so it can take
several minutes. Start Ollama on the host and install the configured model
before starting the analyzer:

```powershell
ollama pull qwen3.5:4b-q4_K_M
ollama pull qwen3.5:9b-q4_K_M
```

Follow startup with:

```powershell
docker compose logs -f graylog-setup log-forwarder analyzer
```

Services:

- Dell PowerEdge R760 simulator: `http://127.0.0.1:8000`
- HPE ProLiant DL380 Gen11 simulator: `http://127.0.0.1:8001`
- Lenovo ThinkSystem SR650 V3 simulator: `http://127.0.0.1:8002`
- Analysis activity UI: `http://127.0.0.1:8080`
- LLM manager status API: `http://127.0.0.1:8090/v1/status`
- Graylog UI/API: `http://127.0.0.1:9001`
- Graylog login: the `GRAYLOG_USERNAME` and `GRAYLOG_PASSWORD` values from your local `.env`
- GELF HTTP input: `http://127.0.0.1:12201/gelf`
- Host Ollama endpoint used by the analyzer: `http://host.docker.internal:11434`

`graylog-setup` creates the `Redfish GELF HTTP` input automatically.

## Included continuous Redfish simulators

The Compose stack starts three independent BMCs. Each has a distinct identity,
firmware version, event vocabulary, thermal baseline, and power baseline. New
events are created continuously with current UTC timestamps and realistic
`MessageId`, severity, sensor, OEM raw-data, assertion/deassertion, and source
fields. Event history wraps at 500 entries by default, like a bounded SEL.

| Port | Profile | Typical simulated events |
| --- | --- | --- |
| 8000 | Dell PowerEdge R760 / iDRAC9 | PSU redundancy, ECC, disk, NIC, and lifecycle jobs |
| 8001 | HPE ProLiant DL380 Gen11 / iLO 6 | fans, Smart Array, PCIe, ASR, and power |
| 8002 | Lenovo ThinkSystem SR650 V3 / XClarity | CPU thermal, RAID, memory scrub, security, and NTP |

All three expose system and manager log views plus live thermal and power
resources. The included [`config/devices.json`](config/devices.json) is already
wired to collect them. Control generation from `.env` if desired:

```dotenv
SIMULATOR_EVENT_INTERVAL_SECONDS=8
SIMULATOR_EVENT_JITTER_SECONDS=3
SIMULATOR_MAX_ENTRIES=500
```

The interval is per device, so the defaults produce about three new events
every eight seconds across the stack. Verify generation with:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Start-Sleep 10
Invoke-RestMethod http://127.0.0.1:8000/health
```

## Configure multiple Redfish devices

[`config/devices.json`](config/devices.json) defines every BMC polled by the one forwarder
process. Top-level entries with `"type": "redfish"` are handled by the Redfish
forwarder; other source types can coexist in the same file for future adapters.
Device IDs must be unique. Add or replace entries with real device details,
keeping credentials in `.env`:

```json
{
  "type": "redfish",
  "id": "server-01",
  "name": "Server 01",
  "manufacturer": "Example Manufacturer",
  "model": "Example Model",
  "service_root_url": "https://redfish.example.com/redfish/v1",
  "log_sources": [
    "/redfish/v1/Systems/SYSTEM_ID/LogServices/EventLog/Entries"
  ],
  "telemetry_sources": [
    {"type": "thermal", "path": "/redfish/v1/Chassis/1/Thermal"},
    {"type": "power", "path": "/redfish/v1/Chassis/1/Power"}
  ],
  "username_env": "SERVER_01_REDFISH_USERNAME",
  "password_env": "SERVER_01_REDFISH_PASSWORD",
  "verify_tls": true,
  "ca_file": "/certs/server-01-ca.pem"
}
```

Copy `.env.example` to `.env` and set the corresponding credentials. `.env`
is ignored by Git and loaded into only the forwarder container:

```dotenv
SERVER_01_REDFISH_USERNAME=readonly-redfish-user
SERVER_01_REDFISH_PASSWORD=<your-redfish-password>
```

Export the BMC certificate or its issuing CA to `certs/server-01-ca.pem`.
Keeping `verify_tls` enabled is recommended. For an isolated initial test with
a self-signed BMC, `"verify_tls": false` bypasses certificate and hostname
validation for that device only.

Apply configuration changes and watch each device independently:

```powershell
docker compose up --build -d log-forwarder analyzer
docker compose logs -f log-forwarder analyzer
```

## Configure application log sources

An entry with `"type": "application"` can collect from any combination of
JSON/JSONL log files, HTTP JSON endpoints, and SQLite tables. All collectors
normalize records into the `application_raw` pipeline, and application events
automatically use the Application logs prompt profile for System 1 and LLM
analysis.

```json
{
  "type": "application",
  "id": "orders-api",
  "name": "Orders API",
  "field_map": {
    "id": "event_id",
    "timestamp": "occurred_at",
    "severity": "level",
    "message": "message",
    "category": "component",
    "event_type": "event_type"
  },
  "sources": [
    {
      "id": "service-log",
      "type": "file",
      "path": "/application-sources/orders.jsonl",
      "format": "jsonl"
    },
    {
      "id": "events-api",
      "type": "http",
      "url": "http://orders-api:8080/events",
      "records_path": "events",
      "headers_env": "ORDERS_API_HEADERS"
    },
    {
      "id": "audit-table",
      "type": "database",
      "driver": "sqlite",
      "path": "/application-sources/orders.db",
      "table": "audit_events",
      "order_column": "id"
    }
  ]
}
```

Field maps can also be placed on an individual source to override the
application defaults. File sources accept JSON arrays/objects or JSONL; plain
non-JSON lines are treated as message-only events. HTTP sources accept an array,
a single object, or a nested array selected with `records_path`. `headers_env`
names an environment variable containing a JSON object of request headers, so
tokens do not need to be committed to `devices.json`.

Put local files/databases in `config/application-sources/`. SQLite is supported
without extra dependencies; PostgreSQL and MySQL drivers are not included yet.

The forwarder follows collection pagination and expands link-only Redfish
members. An unreachable or unauthorized device is logged with its device ID
without stopping polling of the other devices. Each raw and analysis message
contains `device_id`, `device_name`, `device_address`, `manufacturer`, and
`model`. The analyzer builds context and detects repetition separately for
each device.

## Find the data in Graylog

Open Graylog Search and use:

```text
pipeline:redfish_raw
```

for forwarded Redfish events, or:

```text
pipeline:redfish_analysis
```

for Python/Ollama results. Useful analysis fields include:

```text
source_event_id, redfish_id, severity, pattern, pattern_count,
group, group_count, context_json, is_anomaly, anomaly_score,
anomaly_reasons, ollama_status, ollama_model, llm_tier, system_one_score,
system_one_confidence, system_one_reasons, reasoning_used, routing_reasons, cause,
suggested_fixes, confidence, analysis_json
```

Filter a particular device with, for example:

```text
pipeline:redfish_raw AND device_id:server-01
pipeline:redfish_analysis AND device_id:server-01
```

The analyzer queries Graylog's Search Scripting API and sends its result back
through the same GELF input. Graylog strips the GELF transport underscore from
custom field names, so `_pipeline` arrives in search as `pipeline`.

## Analysis activity UI

Open `http://127.0.0.1:8080` for a read-only timeline of detector decisions.
It shows which events were handled by deterministic rules only, which anomalies
queried Ollama, the rule that triggered each query, and the returned cause,
fixes, status, and confidence. The page refreshes every 10 seconds and reads the
same `redfish_analysis` records already stored in Graylog.

The live LLM manager panel refreshes every two seconds. It displays the active
inference, safe operational phase, elapsed time, queued anomalies, and model.
Jobs are stored in the `llm-manager-state` volume, and an interrupted active job
returns to the queue when the manager restarts. The panel intentionally does
not expose private model reasoning or chain-of-thought.

## Redfish requests

Discover the service and read entries:

```powershell
curl.exe http://127.0.0.1:8000/redfish/v1
curl.exe 'http://127.0.0.1:8000/redfish/v1/Systems/1/LogServices/EventLog/Entries?$top=2'
curl.exe http://127.0.0.1:8001/redfish/v1/Chassis/1/Thermal
curl.exe http://127.0.0.1:8002/redfish/v1/Chassis/1/Power
```

Inject a critical event:

```powershell
$event = @{
  Severity = 'Critical'
  Message = 'Fan 3 stopped.'
  MessageId = 'Thermal.1.0.FanStopped'
  MessageArgs = @('3')
  SensorType = 'Fan'
  Raw = 'FAN3_RPM=0'
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/test/inject `
  -ContentType application/json `
  -Body $event
```

Clear or restore the simulator log:

```powershell
curl.exe -X POST http://127.0.0.1:8000/redfish/v1/Systems/1/LogServices/EventLog/Actions/LogService.ClearLog
curl.exe -X POST http://127.0.0.1:8000/test/reset
```

## Detection behavior

For each raw event, the analyzer searches recent Graylog messages, stores unseen
events in its SQLite checkpoint database, and builds a bounded context window.
It flags:

- Critical severity
- A pattern repeated at least `REPEAT_THRESHOLD` times
- A sensor group occurring at least `GROUP_THRESHOLD` times

Deterministic anomaly candidates first go to a fast, non-thinking System 1 model
for classification and scoring only. It cannot return causes, fixes, or operator
actions. Critical or otherwise high-scoring candidates, System 1 anomalies, and
uncertain classifications go to the reasoning model, which exclusively produces
the cause and suggested fixes. Deterministic analysis is still written if Ollama
fails.

The analyzer calls `POST /v1/systemone` before it submits a reasoning job. The
endpoint is defined in `services/llm_manager/server.py`, while its scoring-only
Ollama request lives in `services/llm_manager/system_one.py`. The analyzer-side
threshold policy lives in `services/analyzer/system_one.py`. Set
`SYSTEM_ONE_ENABLED: "false"` on the analyzer service to bypass model-based
scoring and send every deterministic
anomaly directly to the reasoning model. Set it back to `"true"` to restore the
scoring gate.

Tune `CONTEXT_SIZE`, `CONTEXT_WINDOW_SECONDS`, `REPEAT_THRESHOLD`,
`GROUP_THRESHOLD`, `GRAYLOG_SEARCH_TIMERANGE`, and the Ollama settings in
`docker-compose.yml`. System 1 thinking is disabled and its output is limited to
classification fields. Reasoning is enabled only for the explanation model.
`SYSTEM_ONE_REASONING_THRESHOLD`, `SYSTEM_ONE_MIN_CONFIDENCE`, and
`SYSTEM_ONE_FORCE_REASONING_SCORE` control the scoring gate.

Set `SCORING_DEBUG` on the analyzer to print one evaluation line and one decision
line for every event. The included Compose configuration enables it. Set it to
`"false"` when the scoring flow no longer needs verbose inspection.

Set `SYSTEM_ONE_DEBUG` on the LLM manager to print the 4B model's structured
score, classification confidence, and reasons. The same setting on the analyzer
prints the resulting routing decision. Both are enabled in the included Compose
configuration and do not expose private model reasoning.

### Prompt profiles

LLM prompts are stored as JSON profiles in
`services/llm_manager/profiles/` instead of being embedded in the inference
code. The included profiles are:

- `redfish` — the original server-management prompts and fields
- `general` — domain-neutral event analysis
- `security_event` — security telemetry and defensive-response guidance

Set `LLM_PROMPT_PROFILE` on the `llm-manager` service to select a profile. The
default Compose configuration uses `redfish`, so existing behavior is
preserved. Restart the manager after changing the setting:

```powershell
docker compose up -d --force-recreate llm-manager
```

The manager status API and dashboard show the active profile, and the status
API lists all available options. These profiles generalize LLM prompting; the
current collector and deterministic scoring rules remain Redfish-specific and
would need a separate adapter for a new data source.

## Replay and reset

For routine testing, open the analysis dashboard and select **Replay raw data**.
After confirmation, it clears analyzer deduplication and the LLM job queue, then
reprocesses the existing `redfish_raw` records from Graylog. It does not delete
collected logs or require Docker volumes to be recreated.

The forwarder and analyzer use named volumes containing SQLite state. To replay
all Redfish events without deleting Graylog itself:

```powershell
docker compose stop log-forwarder analyzer
docker volume rm redfishsimulatedmockup_forwarder-state redfishsimulatedmockup_analyzer-state
docker compose up -d log-forwarder analyzer
```

This resends raw and analysis documents, so Graylog may contain prior copies.
To remove every persisted Compose component, including Graylog, MongoDB,
OpenSearch, and all event history (but not host Ollama models):

```powershell
docker compose down -v
```

## Tests

```powershell
python -m unittest -v tests.test_app tests.test_analyzer tests.test_dashboard tests.test_llm_manager tests.test_graylog_pipeline
```

Stop without deleting data using `docker compose down`.
