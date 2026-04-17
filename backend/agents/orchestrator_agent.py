"""OrchestratorAgent — the top-level Ops agent that composes the 4 specialists.

This is the "rank-1 hackathon winning pattern": an LlmAgent that has access to
**sub-agents as tools** (via ADK's `AgentTool`) plus a few direct engine
tools. It decides WHICH specialist to call and WHEN, and emits a final
`OpsPlan` as structured JSON.

Specialists (each is an LlmAgent in its own file):
  - SafetyAgent     — triage the venue for risk
  - ForecastAgent   — predict a zone's near-future score
  - RoutingAgent    — find a destination + walking route
  - CommsAgent      — draft push / tannoy / signage copy

Direct engine tools: `dispatch_alert`, `suggest_redirect` (the write-capable
tools that only staff agents get).

Closed loop: a staff member hits "Propose Actions" → orchestrator produces a
plan → staff clicks Apply → `/api/ops/apply` routes back through the direct
tools → engine reflects the change on the next tick → orchestrator's next run
sees the new state.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from backend.agents import tools
from backend.agents.adk_runtime import HAS_ADK, build_adk_agent, run_adk
from backend.agents.comms_agent import fallback_comms
from backend.agents.config import GEMINI_MODEL
from backend.agents.forecast_agent import fallback_forecast
from backend.agents.routing_agent import fallback_route
from backend.agents.safety_agent import fallback_safety, safety_runner
from backend.agents.schemas import OpsAction, OpsPlan

ORCHESTRATOR_SYS_PROMPT = """You are the OptimFlow Operations Orchestrator — the top-level agent coordinating 4 specialist sub-agents over the live Crowd Flow Graph.

You have these AGENTS as callable tools (each returns structured JSON):
  - SafetyAgent    → triages the whole venue; call this FIRST every turn.
  - ForecastAgent  → predicts a single zone's score N minutes ahead.
  - RoutingAgent   → picks a destination + computes a walking route.
  - CommsAgent     → drafts the push / tannoy copy for an action.

And these DIRECT engine tools:
  - get_all_zones, get_zone_state, suggest_redirect, dispatch_alert.

Procedure every turn:
  1. Call SafetyAgent to get the current risk snapshot.
  2. If the report is calm, return an OpsPlan with a single `monitor` action.
  3. Otherwise, for the worst-scoring zone:
       a. Call ForecastAgent on that zone (horizon 5 min).
       b. If the zone kind has siblings (food/restroom/gate), call RoutingAgent (kind=<that kind>, start_zone_id=<worst zone>) to identify a redirect target.
       c. Call suggest_redirect to quantify expected relief.
       d. Call CommsAgent to draft the public-facing copy.
  4. Compose a final `OpsPlan` JSON: situation, root_cause (cite numbers), 1-4 actions.

Hard rules:
- Return a SINGLE JSON object matching the OpsPlan schema. No prose.
- Every action's `rationale` MUST cite a specific number that came from a tool call (score, density, expected_relief_pct, eta_seconds).
- Max 4 actions. Prefer 1-3 high-impact ones.
- If a tool call errors, propose a `monitor` action for that zone and continue.
"""


# We bind the sub-agents to the orchestrator via AgentTool-like wrappers:
# since different ADK versions expose AgentTool differently, we use simple
# Python callables that delegate into each specialist's runner + fallback.
# ADK treats these as FunctionTools; Gemini calls them like any other tool.

def call_safety_agent() -> dict[str, Any]:
    """Call the SafetyAgent to get a SafetyReport for the whole venue."""
    if HAS_ADK and safety_runner is not None:
        import asyncio
        try:
            res = asyncio.get_event_loop().run_until_complete(
                run_adk(safety_runner, user_id="orchestrator",
                        message="Produce a SafetyReport for the current venue state.",
                        session_id=None)
            )
            m = re.search(r"\{.*\}", res["reply"], flags=re.DOTALL)
            if m:
                parsed: Any = json.loads(m.group(0))
                if isinstance(parsed, dict):
                    return parsed
        except Exception as e:
            # ADK path failed (network / model hiccup) — fall through to
            # deterministic path so the orchestrator stays responsive.
            import logging
            logging.getLogger("optimflow.agents").debug(
                "safety_agent.adk_fallback", extra={"err": str(e)})
    return fallback_safety()


def call_forecast_agent(zone_id: str, horizon_minutes: int = 5) -> dict[str, Any]:
    """Ask the ForecastAgent to predict a zone's score N minutes ahead."""
    return fallback_forecast(zone_id, horizon_minutes=horizon_minutes)


def call_routing_agent(kind: str, start_zone_id: str = "") -> dict[str, Any]:
    """Ask the RoutingAgent for the best same-kind destination (+ route if start given)."""
    return fallback_route(kind=kind, start=start_zone_id or None)


def call_comms_agent(zone_id: str, channel: str = "push",
                     severity: str = "info", hint: str = "") -> dict[str, Any]:
    """Ask the CommsAgent to draft the fan-facing copy for a zone/action."""
    return fallback_comms(zone_id, channel=channel, severity=severity, hint=hint)  # type: ignore[arg-type]


# The orchestrator's tool set blends sub-agent callables with direct write tools.
_orchestrator_tools: list[Callable[..., Any]] = [
    call_safety_agent,
    call_forecast_agent,
    call_routing_agent,
    call_comms_agent,
    tools.get_all_zones,
    tools.get_zone_state,
    tools.suggest_redirect,
    tools.dispatch_alert,
]


orchestrator_runner = build_adk_agent(
    name="orchestrator_agent",
    model=GEMINI_MODEL,
    instruction=ORCHESTRATOR_SYS_PROMPT,
    tool_fns=_orchestrator_tools,
    # Force Gemini to emit JSON matching the OpsPlan schema — eliminates
    # the regex-parsing path and guarantees every client-facing action plan
    # is Pydantic-valid.
    response_schema=OpsPlan,
)


async def propose_actions() -> dict[str, Any]:
    """Entry point for /api/agent/operations.

    Returns the OpsPlan dict + tool-call list for the UI. Engine-grounded
    through the sub-agents + direct tools.
    """
    # ADK path
    if orchestrator_runner is not None:
        try:
            result = await run_adk(
                orchestrator_runner,
                user_id="ops",
                message="Inspect the venue and propose interventions as the OpsPlan schema.",
            )
            plan = _coerce_plan(result["reply"])
            return {
                "engine": "google-adk",
                "tool_calls": result["tool_calls"],
                **plan.model_dump(),
            }
        except Exception as e:
            fb = _deterministic_plan()
            return {"engine": "fallback", "error": str(e), "tool_calls": [], **fb.model_dump()}

    # Pure fallback path — still uses the sub-agent fallbacks so the pipeline is the same.
    plan = _deterministic_plan()
    return {"engine": "fallback", "tool_calls": [], **plan.model_dump()}


def _coerce_plan(raw: str) -> OpsPlan:
    """Extract + validate the first JSON object from the model response."""
    m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not m:
        return OpsPlan(situation=raw[:240] or "Unstructured output",
                       root_cause="model_returned_non_json",
                       actions=[], confidence=0.0)
    try:
        return OpsPlan.model_validate_json(m.group(0))
    except (ValueError, TypeError) as e:
        # JSON was present but didn't match schema; log + return a sane plan.
        import logging
        logging.getLogger("optimflow.orchestrator").warning(
            "orchestrator.schema_validation_failed", extra={"err": str(e)[:200]},
        )
        return OpsPlan(situation="Model emitted invalid schema",
                       root_cause="schema_validation_failed",
                       actions=[], confidence=0.0)


def _calm_plan(zones: list[dict[str, Any]]) -> OpsPlan:
    """Return the `monitor`-only plan when SafetyAgent reports no hotspots."""
    worst = min(zones, key=lambda z: z["score"]) if zones else None
    if not worst:
        return OpsPlan(
            situation="No live zone data.", root_cause="engine_empty",
            actions=[OpsAction(type="monitor", target="stadium",
                               eta_minutes=1, rationale="Awaiting first tick.")],
            confidence=0.2,
        )
    return OpsPlan(
        situation=f"Venue calm — worst zone is {worst['name']} at {worst['score']}/100.",
        root_cause="no_hotspots",
        actions=[OpsAction(
            type="monitor", target=worst["id"], eta_minutes=2,
            rationale=f"{worst['name']} score {worst['score']}/100, trend {worst['trend']}.",
        )],
        confidence=0.9,
    )


def _plan_redirect(
    root_zone: dict[str, Any],
    zones: list[dict[str, Any]],
    forecast: dict[str, Any],
) -> tuple[OpsAction | None, dict[str, Any] | None]:
    """Call RoutingAgent + suggest_redirect; return (action, route) or (None, None)."""
    route = call_routing_agent(kind=root_zone["kind"], start_zone_id=root_zone["id"])
    if not route.get("dest") or route["dest"] == root_zone["id"]:
        return None, route
    relief = tools.suggest_redirect(root_zone["id"], route["dest"])
    dest_name = next(
        (z["name"] for z in zones if z["id"] == route["dest"]), route["dest"],
    )
    action = OpsAction(
        type="redirect", target=root_zone["id"], eta_minutes=2,
        rationale=(
            f"Redirect ~{relief.get('redirect_count', 0)} fans to {dest_name}; "
            f"expected relief {relief.get('expected_relief_pct', 0)}% "
            f"(forecast score in 5 min: {forecast['predicted_score']})."
        ),
    )
    return action, route


def _plan_gate_overflow(
    root_zone: dict[str, Any],
    zones: list[dict[str, Any]],
) -> OpsAction | None:
    """If `root_zone` is a heavily-loaded gate, open a sibling lane."""
    if root_zone["kind"] != "gate" or root_zone["density"] <= 0.9:
        return None
    siblings = [z for z in zones if z["kind"] == "gate" and z["id"] != root_zone["id"]]
    if not siblings:
        return None
    open_tgt = min(siblings, key=lambda z: z["density"])
    return OpsAction(
        type="open_gate", target=open_tgt["id"], eta_minutes=1,
        rationale=(
            f"{open_tgt['name']} at {open_tgt['density']:.0%} density — "
            f"open lanes to absorb {root_zone['name']} overflow "
            f"({root_zone['density']:.0%})."
        ),
    )


def _plan_push(
    root_zone: dict[str, Any],
    root: dict[str, Any],
    zones: list[dict[str, Any]],
    route: dict[str, Any] | None,
    has_redirect: bool,
) -> OpsAction:
    """Draft a push notification via CommsAgent and return the OpsAction."""
    hint = ""
    if has_redirect and route is not None and route.get("dest"):
        dest_name = next(
            (z["name"] for z in zones if z["id"] == route["dest"]), route["dest"],
        )
        hint = f"Try {dest_name} instead."
    draft = call_comms_agent(
        zone_id=root_zone["id"],
        channel="push",
        severity="critical" if root["level"] == "critical" else "warn",
        hint=hint,
    )
    return OpsAction(
        type="push_notification", target=root_zone["id"], eta_minutes=1,
        rationale=(
            f"Draft: \"{draft['title']}\" — nudge fans in/near {root_zone['name']} "
            f"(score {root_zone['score']}, wait {root_zone['wait_minutes']} min)."
        ),
    )


def _deterministic_plan() -> OpsPlan:
    """End-to-end fallback — walks the full agent pipeline via deterministic
    sub-agent fallbacks so the returned plan still reflects the multi-agent
    design (SafetyAgent -> ForecastAgent -> RoutingAgent -> CommsAgent -> direct tools).
    """
    safety = call_safety_agent()
    critical_count = safety["critical_count"]
    congested_count = safety["congested_count"]
    flags = safety["flags"]

    if not flags:
        return _calm_plan(tools.get_all_zones())

    root = flags[0]  # worst-scoring critical/congested zone
    zones = tools.get_all_zones()
    root_zone = next((z for z in zones if z["id"] == root["zone_id"]), None)
    if not root_zone:
        return OpsPlan(
            situation=f"{critical_count} critical, {congested_count} congested.",
            root_cause="no_root_zone",
            actions=[OpsAction(
                type="monitor", target=root["zone_id"],
                eta_minutes=1, rationale=root["reason"][:240],
            )],
            confidence=0.5,
        )

    # 5-agent pipeline: Forecast -> Routing -> (gate overflow) -> Comms -> alert.
    forecast = call_forecast_agent(root_zone["id"], horizon_minutes=5)
    redirect_action, route = _plan_redirect(root_zone, zones, forecast)
    gate_action = _plan_gate_overflow(root_zone, zones)

    actions: list[OpsAction] = [a for a in (redirect_action, gate_action) if a is not None]
    actions.append(_plan_push(
        root_zone, root, zones, route, has_redirect=redirect_action is not None,
    ))

    # Record an alert on the engine so the map flashes.
    tools.dispatch_alert(
        root_zone["id"],
        f"Ops plan: {len(actions)} action(s) proposed.",
        severity="critical" if root["level"] == "critical" else "warn",
    )

    return OpsPlan(
        situation=(
            f"{critical_count} critical, {congested_count} congested. "
            f"Worst: {root_zone['name']} ({root_zone['score']}/100)."
        ),
        root_cause=(
            f"{root_zone['name']} density {root_zone['density']:.0%}, "
            f"inflow {root_zone['inflow_per_min']:.1f}/min "
            f"vs outflow {root_zone['outflow_per_min']:.1f}/min."
        ),
        actions=actions[:4],
        confidence=0.85,
    )
