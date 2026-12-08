# Application source files

Place application log files and SQLite databases in this directory. Docker
mounts it read-only at `/application-sources` inside the forwarder container.

Use paths under `/application-sources` in `config/devices.json`; do not use the
Windows host path there. For example:

- Host file: `config/application-sources/orders.jsonl`
- Config path: `/application-sources/orders.jsonl`

## Files in this directory

- `example.devices-entry.json` is a copyable `devices.json` entry showing all
  three supported source types. It is documentation only and is not loaded by
  the forwarder.
- Your `.json`, `.jsonl`, log, and SQLite database files can live beside it.

## Shared event fields

Every source record is normalized to these fields before scoring:

| Field | Purpose | Common fallback names |
| --- | --- | --- |
| `id` | Stable deduplication identity | `event_id`, `uuid` |
| `timestamp` | When the application event occurred | `time`, `created`, `date` |
| `severity` | Log level used by deterministic scoring | `level`, `log_level` |
| `message` | Human-readable event text | `msg`, `event`, `description` |
| `category` | Component used for group/burst scoring | `logger`, `component`, `service` |
| `event_type` | Pattern used for repeat scoring | `name` |

Define `field_map` on the application for shared mappings. Define it again on
one source only when that source uses a different schema; source mappings take
precedence.

To keep GELF submissions below this project's 64 KiB Graylog input limit,
messages default to a 4,096-character preview and raw records to a
20,000-character preview.
Truncated records include `raw_truncated`, their original `raw_size`, and a
`raw_sha256` digest of the complete record. Configure the limits with
`APPLICATION_MAX_MESSAGE_CHARS` and `APPLICATION_MAX_RAW_CHARS`.

The raw preview is stored once in `details`; `full_message` contains the bounded
human-readable message. This avoids multiplying large records across duplicate
GELF fields.

## Source-specific options

### File

- `path`: required container path.
- `format`: `json`, `jsonl`, or `auto` (default).
- `encoding`: text encoding, default `utf-8`.
- `records_path`: dot-separated path to a nested JSON array.
- `max_records`: maximum recent records examined per poll, default `1000`.

Non-JSON lines are accepted as message-only events.

### HTTP

- `url`: required HTTP or HTTPS endpoint.
- `records_path`: dot-separated path to the event array, such as
  `payload.events`.
- `headers`: non-secret request headers.
- `headers_env`: environment variable containing a JSON object of secret
  headers, such as `{"Authorization":"Bearer ..."}`.
- `timeout_seconds`: request timeout, default `10`.
- `max_records`: maximum recent records examined per poll, default `1000`.

### Database

- `driver`: currently `sqlite`.
- `path`: required container path to the database.
- `table`: required table name.
- `order_column`: column used to select newest records, default `id`.
- `max_records`: maximum recent rows examined per poll, default `1000` and
  capped at `10000`.

The SQLite connection is opened read-only. PostgreSQL and MySQL are not yet
included.
