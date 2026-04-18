"""Central agent configuration.

One place to pin the Gemini model + any future agent-wide knobs. All 5
specialists import `GEMINI_MODEL` from here so switching models is a single
env var away.

Default: `gemini-3.1-flash-lite-preview` — Google's latest cost-efficient
model (2.5x faster TTFT + 45% faster output speed vs. Gemini 2.5 Flash at
$0.25/1M input tokens). Available on both AI Studio and Vertex AI.

If the preview model returns a 404 in your region or hits a rate limit,
override via `OPTIMFLOW_GEMINI_MODEL` (e.g. `gemini-2.5-flash`,
`gemini-3-flash`, `gemini-2.5-pro`). No rebuild required — a single
`gcloud run services update ... --update-env-vars=...` flips it live.
"""

from __future__ import annotations

import os
from typing import Final

GEMINI_MODEL: str = os.environ.get(
    "OPTIMFLOW_GEMINI_MODEL",
    "gemini-3.1-flash-lite-preview",
)

# ---- Forecast recommendation thresholds -----------------------------------
# Maps a `predicted_score` to an action band:
#   score <  SCORE_INTERVENE_THRESHOLD              -> "intervene"
#   SCORE_INTERVENE <= score < SCORE_MONITOR         -> "monitor"
#   score >= SCORE_MONITOR_THRESHOLD                 -> "hold"
# Shared by ForecastAgent (prompt + fallback) and the Orchestrator so the
# numbers live in one place.
SCORE_INTERVENE_THRESHOLD: Final[int] = 50
SCORE_MONITOR_THRESHOLD: Final[int] = 75
