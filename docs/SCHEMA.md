# Normalized error-event schema (v1.0)

The canonical shape every source collapses into. Aligned with
[OpenTelemetry exception semantic conventions](https://opentelemetry.io/docs/specs/semconv/exceptions/).

## `ErrorEvent`

| Field | Type | Notes |
|---|---|---|
| `exception_type` | string (required) | e.g. `KeyError`, `TypeError`. Alias `type` accepted on input. |
| `message` | string | Exception message. |
| `frames` | `Frame[]` | Ordered **outermost → innermost** (crash site last). |
| `release` | string? | e.g. `myapp@1.2.3`. |
| `commit` | string? | Git SHA — links the error to exact source (drives the fix pipeline). |
| `repo` | string? | Repository identifier/URL. |
| `language` | string? | `python`, `javascript`, … |
| `runtime` | string? | e.g. `CPython 3.11`, `node v20`. |
| `environment` | string | Default `production`. |
| `server_name` | string? | Host that produced the error. |
| `timestamp` | string? | ISO-8601. |
| `breadcrumbs` | `Breadcrumb[]` | Events leading up to the error (repro fuel). |
| `tags` | `{string: string}` | Indexable key/values. |
| `extra` | object | Arbitrary extra context. |
| `sdk_name` / `sdk_version` | string? | Provenance. |
| `source` | string | `native` \| `sentry` \| `otel`. |
| `schema_version` | string | `1.0`. |

## `Frame`

| Field | Type | Notes |
|---|---|---|
| `function` | string? | |
| `filename` / `abs_path` | string? | |
| `lineno` / `colno` | int? | |
| `module` | string? | |
| `in_app` | bool | `true` = customer code (preferred for diagnosis/fingerprint). |
| `pre_context` / `context_line` / `post_context` | string(s)? | Captured source lines (lets diagnosis skip disk access). |

## `Breadcrumb`

| Field | Type |
|---|---|
| `timestamp` | string? |
| `category` | string? |
| `level` | string (default `info`) |
| `message` | string |
| `data` | object |

## Minimal native payload

```json
{
  "exception_type": "KeyError",
  "message": "'port'",
  "frames": [
    {"function": "parse_config", "filename": "app.py", "lineno": 26, "in_app": true}
  ],
  "release": "myapp@1.2.3",
  "commit": "abc1234"
}
```

POST to `/events?source=native` (or `native`/`sentry`/`otel`, or `auto`).
