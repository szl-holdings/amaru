# amaru (rebuilt organ v2)

A rebuilt SZL five-space organ for the szl-build-env five-organ acceptance
stack. See [HONEST_PROVENANCE.md](HONEST_PROVENANCE.md) for the exact
provenance statement: the historical amaru source repository is unavailable,
and this repository is a new, separately owned rebuild - not a restoration.

## Scope and data boundary

amaru is a rebuilt SZL five-space organ for the szl-build-env five-organ acceptance stack. No clinical or patient-data policy is stated; non-clinical status and any PHI or patient-data restrictions are UNKNOWN. OTLP span export is admitted only to loopback or cluster-local (`*.svc`, `*.svc.cluster.local`) destinations configured through the endpoint variables below. No other egress exists in the service.

## Contract

- A plain `GET /healthz` checks process reachability. HTTP 200 with
  `trace_context: false` carries no span acknowledgment.
- For a tracing check, send one sampled W3C `traceparent` with fresh, nonzero
  trace and parent span IDs. Invalid or duplicate headers return HTTP 400.
  Require HTTP 200, `trace_context: true`, `span_exported: true` and one
  response `traceparent` with the same trace ID and a new sampled span ID.
  A failed export returns HTTP 503 with `trace_export_unavailable` and no
  successful trace acknowledgment. Check the collector and its acknowledgment
  before retrying. A plain health check cannot clear this failure.
- The exporter accepts only loopback or cluster-local destinations
  (`*.svc` or `*.svc.cluster.local`). Keep the collector within this boundary.
- Stdlib plus pinned `cryptography==50.0.2` and vendored `szl_dsse` receipt-signing modules.

## Configuration

| Variable | Meaning |
|---|---|
| `PORT` | Listen port (default 7860) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Preferred OTLP/HTTP base URL, for example `http://opentelemetry-collector.szl.svc:4318`. The exporter appends `/v1/traces`. |
| `SZL_OTLP_ENDPOINT` | Used only if the preferred variable is absent or empty. |

## Tests

```
python -m unittest discover -s tests -v
```

## Publication

Pushes to protected main run `.github/workflows/ghcr-build-push.yml`, which
builds the root Dockerfile, pushes by immutable digest to
`ghcr.io/szl-holdings/amaru`, and keyless-signs it with the exact workflow
identity the szl-build-env supply-chain gate verifies.

## Khipu receipt-signing contract (added 2026-12-12)

- `GET /healthz` behavior is unchanged.
- `GET /khipu/pubkey` returns the active PEM public key as 200 `text/plain`, or a generic 503 when unavailable.
- `GET /metrics` returns Prometheus text counters.
- `POST /khipu/sign` and `POST /khipu/verify` require exactly one ASCII-decimal `Content-Length`, reject `Transfer-Encoding`, cap request bodies at 16 KiB, and reject duplicate JSON keys and non-finite constants. Sign returns a DSSE envelope signed with the runtime persistent key; verify returns `{"verified": bool}`. Both return honest 503s when the crypto stack is unavailable; healthz is unaffected.



## Organ hologram (added 2026-12-26)

- `GET /` serves a self-contained WebGL khipu hologram page (`holo.html`):
  no external scripts, styles, fonts, or assets; the only network activity is
  same-origin `/metrics` polling for live counters. All readiness-contract
  routes keep the behavior described above, including separate plain and
  traced health checks.
- If `holo.html` is absent at runtime, `GET /` fails closed to the previous
  `404 route_not_found` behavior.


## What this is NOT

- amaru is not a restoration: the historical source repository is unavailable, and this repository is a new, separately owned rebuild.
- It is not a service with unrestricted egress: span export is limited to the configured loopback or cluster-local OTLP destinations.
- `POST /khipu/sign` and `POST /khipu/verify` are not unrestricted body parsers: they require exactly one ASCII-decimal `Content-Length`, reject `Transfer-Encoding`, cap bodies at 16 KiB, and reject duplicate JSON keys and non-finite constants.
- Khipu signing and verification are not available when the crypto stack is unavailable; both return honest 503s, while `/healthz` is unaffected.
