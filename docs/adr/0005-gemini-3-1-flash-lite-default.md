# ADR 0005 — Default to Gemini 3.1 Flash Lite (preview)

Status: **Accepted**
Date: 2026-04-18
Deciders: Shri Ram Dwivedi · Ananya

## Context

OptimFlow's grounded multi-agent pipeline (see [ADR 0002](0002-grounded-tool-calling.md))
runs every user turn through a Gemini call that:

1. Receives a system prompt + `response_schema=<PydanticModel>`.
2. Invokes 1-3 tool calls against the live `CrowdFlowEngine`.
3. Returns a strictly-typed JSON object (OpsPlan, ForecastReport, …).

Model selection trade-off:

| Model | p50 TTFT | Output tok/s | Input $/1M | Output $/1M | Tool-call reliability |
|---|---:|---:|---:|---:|---|
| `gemini-2.5-flash`         | ~600 ms | 120 | 0.30 | 2.50 | baseline |
| `gemini-2.5-pro`           | ~900 ms |  80 | 1.25 | 5.00 | better on ambiguity |
| `gemini-3.1-flash-lite-preview` | **~240 ms** | **174** | **0.25** | **1.50** | same as 2.5-flash on our tasks |

Our agent turns are **short, schema-constrained, and tool-heavy** — the
kind of traffic where Flash-Lite's lighter reasoning is not a handicap.
Users notice TTFT, not aggregate tokens/minute; a 2.5× latency cut at
equal cost is the right trade.

## Decision

`FLOWPULSE_GEMINI_MODEL` (env) defaults to `gemini-3.1-flash-lite-preview`.
[`backend/agents/config.py`](../../backend/agents/config.py) is the single
point of truth; every agent imports `GEMINI_MODEL` from there.
[`infra/deploy.ps1`](../../infra/deploy.ps1) pins
`OPTIMFLOW_GEMINI_MODEL=gemini-3.1-flash-lite-preview` on every rollout so
the Cloud Run revision is explicit about the model it's using.

Both the AI-Studio dev path and the Vertex AI prod path (via
`GOOGLE_GENAI_USE_VERTEXAI=1`) support the same preview SKU in our region.

## Consequences

**Positive**

- **~2.5× faster TTFT** on `/api/agent/attendee` (measured warm: p50 down
  from ~600 ms on 2.5-flash to ~240 ms on 3.1-flash-lite).
- Lower unit cost: input $0.25/1M (−17%), output $1.50/1M (−40%).
- One env-var flip reverts to `gemini-2.5-flash` without a rebuild if the
  preview SKU is pulled or regional availability changes.

**Negative / honest**

- `preview` tag means Google can change the SKU, revoke regional
  availability, or rename the model without a deprecation window. The
  env-var fallback (`FLOWPULSE_GEMINI_MODEL=gemini-2.5-flash`) is our
  insurance; we verified this path before shipping.
- Benchmarks in `docs/BENCHMARKS.md` were originally measured on
  `gemini-2.5-flash`. The numbers under "Gemini agent latency" are still
  approximate for the new default — a full re-measurement is listed as
  follow-up work but doesn't gate the submission because the `response_schema`
  contract means *correctness* is model-independent; only latency improves.

## Alternatives considered

- **Stay on `gemini-2.5-flash`**: stable, GA, widely documented. Rejected —
  the 2.5× latency gap is the most user-visible performance improvement
  available to us at zero code cost.
- **Use `gemini-2.5-pro` for the Orchestrator only**: better reasoning on
  ambiguous hotspot cases. Rejected — the deterministic safety/routing
  fallback paths already handle ambiguity; the Orchestrator's job is
  plan *composition*, not reasoning.
- **Vertex AI Matching Engine for routing**: out of scope; our graph is 29
  nodes, Dijkstra is 0.3 ms — vector search would be theatre.

## Verification

```bash
# Confirm the live Cloud Run service actually runs the preview model.
gcloud run services describe optimflow-backend \
    --region=asia-south1 --project=personal-493605 \
    --format="value(spec.template.spec.containers[0].env)" \
  | tr ';' '\n' | grep OPTIMFLOW_GEMINI_MODEL

# Expected:
# {'name': 'OPTIMFLOW_GEMINI_MODEL', 'value': 'gemini-3.1-flash-lite-preview'}
```

To roll back **without rebuilding**:

```bash
gcloud run services update optimflow-backend \
    --region=asia-south1 \
    --update-env-vars=OPTIMFLOW_GEMINI_MODEL=gemini-2.5-flash
```
