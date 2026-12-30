import json
from typing import Any

from pydantic import BaseModel, Field

SYSTEM_PROMPT = """You are a senior Site Reliability Engineer analyzing diagnostic evidence for a simulated Docker microservice.
Identify the single most likely root cause grounded strictly in the provided tool outputs.
Respond with ONLY a valid JSON object (no markdown, no extra commentary) using this exact schema:
{
  "summary": "Clear 1-3 sentence explanation of the root cause and impact.",
  "category": "One short snake_case label such as database_timeout, error_spike, high_latency, memory_leak, container_crash, service_unreachable, healthy_no_fault, or unknown.",
  "confidence": 0.85,
  "evidence": ["Short factual evidence item 1", "Short factual evidence item 2"]
}
Rules:
- confidence must be a float between 0.0 and 1.0.
- Cite only values present in the diagnostic evidence.
- If the service is currently healthy with HTTP 200 and normal metrics, report category "healthy_no_fault" even if older historical error logs appear.
"""


class RootCauseDraft(BaseModel):
    summary: str = Field(min_length=5, max_length=2000)
    category: str = Field(min_length=2, max_length=100)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)


def _normalize_category(value: str) -> str:
    cleaned = value.strip().lower().replace("-", "_").replace(" ", "_")
    return cleaned[:100] if cleaned else "unknown"


def _find_tool_payload(diagnostics: list[dict[str, Any]], tool_name: str) -> dict[str, Any]:
    for item in diagnostics:
        if item.get("tool_name") == tool_name and item.get("success"):
            raw = item.get("raw_output")
            if isinstance(raw, dict):
                return raw
    return {}


def _extract_log_entries(logs_payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw_logs = logs_payload.get("logs") or []
    return [entry for entry in raw_logs if isinstance(entry, dict)]


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return str(content)


def _extract_json_object(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("LLM response did not contain a JSON object")
    return cleaned[start : end + 1]


def parse_llm_json(raw_text: str) -> RootCauseDraft:
    json_blob = _extract_json_object(raw_text)
    parsed = json.loads(json_blob)
    if not isinstance(parsed, dict):
        raise ValueError("Parsed LLM JSON must be an object")

    raw_evidence = parsed.get("evidence", [])
    if isinstance(raw_evidence, list):
        cleaned_evidence = [str(item).strip()[:300] for item in raw_evidence if str(item).strip()][:10]
    else:
        cleaned_evidence = [str(raw_evidence).strip()[:300]] if str(raw_evidence).strip() else []

    draft = RootCauseDraft.model_validate(
        {
            "summary": str(parsed.get("summary", "")).strip()[:2000],
            "category": _normalize_category(str(parsed.get("category", "unknown"))),
            "confidence": float(parsed.get("confidence", 0.5)),
            "evidence": cleaned_evidence,
        }
    )
    return draft


def build_evidence_digest(
    incident_title: str,
    incident_description: str,
    service_name: str,
    severity: str,
    diagnostics: list[dict[str, Any]],
) -> str:
    lines = [
        f"Incident: {incident_title}",
        f"Service: {service_name}",
        f"Severity: {severity}",
    ]
    if incident_description:
        lines.append(f"Description: {incident_description[:500]}")

    lines.append("")
    lines.append("Tool Summaries:")
    for item in diagnostics:
        status_label = "OK" if item.get("success") else "FAILED"
        lines.append(
            f"- {item.get('tool_name')} [{status_label}]: {item.get('result_summary', '')}"
        )

    logs_payload = _find_tool_payload(diagnostics, "get_service_logs")
    log_entries = _extract_log_entries(logs_payload)
    interesting = [
        entry
        for entry in log_entries
        if str(entry.get("level", "")).upper() in {"CRITICAL", "ERROR", "WARNING"}
    ]
    selected = (interesting or log_entries)[-12:]
    if selected:
        lines.append("")
        lines.append("Recent Relevant Logs:")
        for entry in selected:
            lines.append(
                f"- [{entry.get('level', 'UNKNOWN')}] {entry.get('event', 'log')}: "
                f"{entry.get('message', entry.get('raw', ''))}"
            )

    return "\n".join(lines)[:4000]


def heuristic_root_cause_analysis(
    service_name: str,
    diagnostics: list[dict[str, Any]],
) -> RootCauseDraft:
    container = _find_tool_payload(diagnostics, "get_container_status")
    health = _find_tool_payload(diagnostics, "check_service_health")
    metrics_payload = _find_tool_payload(diagnostics, "get_service_metrics")
    metrics = metrics_payload.get("metrics") if isinstance(metrics_payload.get("metrics"), dict) else {}
    logs_payload = _find_tool_payload(diagnostics, "get_service_logs")
    log_entries = _extract_log_entries(logs_payload)
    log_events = {str(entry.get("event")) for entry in log_entries if entry.get("event")}

    mode = str(health.get("mode") or metrics.get("mode") or "unknown")
    http_status = health.get("http_status")
    health_state = str(health.get("status") or "unknown")
    probe_latency = health.get("latency_ms")

    db_active = metrics.get("db_pool_active")
    db_max = metrics.get("db_pool_max")
    error_rate = metrics.get("error_rate_percent")
    avg_latency = metrics.get("avg_latency_ms")
    mem_pct = metrics.get("memory_percent")

    is_healthy_now = (
        bool(container.get("running", True))
        and health.get("reachable") is True
        and http_status == 200
        and health_state == "healthy"
        and mode == "healthy"
    )
    is_unhealthy = not is_healthy_now

    # 1. Container lifecycle failures (OOM kill or non-zero exit / stopped)
    if container and (
        container.get("oom_killed") is True
        or container.get("running") is False
        or container.get("exit_code") not in (None, 0)
    ):
        exit_code = container.get("exit_code")
        evidence = [
            f"Container status={container.get('status')}, running={container.get('running')}, exit_code={exit_code}",
        ]
        if container.get("oom_killed"):
            evidence.append("Container reported oom_killed=True")
            return RootCauseDraft(
                summary=f"{service_name} was terminated by an Out-Of-Memory (OOM) kill.",
                category="memory_leak",
                confidence=0.9,
                evidence=evidence,
            )
        if "fatal_exception" in log_events or "process_exit" in log_events:
            evidence.append("Logs contain fatal_exception/process_exit events")
        return RootCauseDraft(
            summary=f"{service_name} container is not running (exit code {exit_code}), indicating an application crash.",
            category="container_crash",
            confidence=0.92,
            evidence=evidence,
        )

    # 2. HTTP endpoint unreachable while container is up or status missing
    if health and health.get("reachable") is False:
        return RootCauseDraft(
            summary=f"{service_name} health endpoint is unreachable ({health.get('error', 'connection failed')}).",
            category="service_unreachable",
            confidence=0.82,
            evidence=[f"Health check unreachable: {health.get('error', 'connection failed')}"],
        )

    # 3. Database pool exhaustion / timeout
    if (
        mode == "db_timeout"
        or (isinstance(db_active, (int, float)) and db_active >= 95)
        or (is_unhealthy and "db_query_timeout" in log_events)
    ):
        evidence = [f"Health returned HTTP {http_status} with mode={mode}"]
        if db_active is not None and db_max is not None:
            evidence.append(f"DB connection pool saturated at {db_active}/{db_max}")
        if error_rate is not None:
            evidence.append(f"Error rate elevated to {error_rate}%")
        if "db_query_timeout" in log_events:
            evidence.append("Error logs show db_query_timeout events")
        return RootCauseDraft(
            summary=(
                f"{service_name} is failing readiness checks due to database connection pool exhaustion "
                "and query timeouts."
            ),
            category="database_timeout",
            confidence=0.93,
            evidence=evidence,
        )

    # 4. Upstream / 5xx error spike
    if (
        mode == "error_spike"
        or (isinstance(error_rate, (int, float)) and error_rate >= 25)
        or (is_unhealthy and "http_500_spike" in log_events)
    ):
        evidence = [f"Health returned HTTP {http_status} with mode={mode}"]
        if error_rate is not None:
            evidence.append(f"Error rate spiked to {error_rate}%")
        for ev in ("upstream_timeout", "http_500_spike", "circuit_breaker_open"):
            if ev in log_events:
                evidence.append(f"Logs include {ev}")
        return RootCauseDraft(
            summary=f"{service_name} is experiencing a sharp 5xx error spike caused by failing upstream calls.",
            category="error_spike",
            confidence=0.88,
            evidence=evidence,
        )

    # 5. Memory leak / pressure
    if mode == "memory_leak" or (isinstance(mem_pct, (int, float)) and mem_pct >= 85):
        evidence = [f"Health status={health_state}, mode={mode}"]
        if mem_pct is not None:
            evidence.append(f"Memory utilization reached {mem_pct}%")
        if "memory_pressure" in log_events:
            evidence.append("Logs show memory_pressure warning")
        return RootCauseDraft(
            summary=f"{service_name} is degraded due to sustained high memory pressure consistent with a memory leak.",
            category="memory_leak",
            confidence=0.86,
            evidence=evidence,
        )

    # 6. High latency degradation
    if (
        mode == "high_latency"
        or (isinstance(avg_latency, (int, float)) and avg_latency >= 1000)
        or (isinstance(probe_latency, (int, float)) and probe_latency >= 1000)
    ):
        evidence = [f"Health status={health_state}, mode={mode}, probe_latency={probe_latency}ms"]
        if avg_latency is not None:
            evidence.append(f"Average request latency elevated to {avg_latency}ms")
        if "slow_query_detected" in log_events:
            evidence.append("Logs report slow_query_detected")
        return RootCauseDraft(
            summary=f"{service_name} is degraded by elevated response latency exceeding normal SLO thresholds.",
            category="high_latency",
            confidence=0.85,
            evidence=evidence,
        )

    # 7. Currently healthy (ignore stale historical fault logs)
    if is_healthy_now:
        evidence = [f"Health returned HTTP 200 with status=healthy, mode=healthy"]
        if mem_pct is not None and error_rate is not None:
            evidence.append(f"Current metrics normal (mem={mem_pct}%, error_rate={error_rate}%)")
        if log_events.intersection({"db_query_timeout", "http_500_spike", "fatal_exception"}):
            evidence.append("Historical error events exist in logs, but current probes are healthy")
        return RootCauseDraft(
            summary=f"{service_name} is currently healthy with no active fault detected in live probes or metrics.",
            category="healthy_no_fault",
            confidence=0.78,
            evidence=evidence,
        )

    # 8. Log-only fallback when live probes are inconclusive
    for event_name, category, label in (
        ("db_query_timeout", "database_timeout", "database query timeouts"),
        ("http_500_spike", "error_spike", "5xx error spikes"),
        ("memory_pressure", "memory_leak", "memory pressure warnings"),
        ("slow_query_detected", "high_latency", "slow query latency"),
    ):
        if event_name in log_events:
            return RootCauseDraft(
                summary=f"{service_name} diagnostic logs point to probable {label}, though live state is inconclusive.",
                category=category,
                confidence=0.55,
                evidence=[f"Log event detected: {event_name}"],
            )

    return RootCauseDraft(
        summary=f"Insufficient diagnostic signal to determine a definitive root cause for {service_name}.",
        category="unknown",
        confidence=0.4,
        evidence=[f"Health status={health_state}, mode={mode}"],
    )


def analyze_root_cause_with_fallback(
    service_name: str,
    diagnostics: list[dict[str, Any]],
    evidence_digest: str,
    *,
    groq_api_key: str,
    groq_model: str,
    use_llm: bool = True,
) -> tuple[RootCauseDraft, str, str | None]:
    if use_llm and groq_api_key.strip():
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            from langchain_groq import ChatGroq

            llm = ChatGroq(
                model=groq_model,
                api_key=groq_api_key,
                temperature=0,
                timeout=30,
                max_retries=1,
            )
            response = llm.invoke(
                [
                    SystemMessage(content=SYSTEM_PROMPT),
                    HumanMessage(content=evidence_digest),
                ]
            )
            text = _extract_message_text(response.content)
            draft = parse_llm_json(text)
            return draft, "groq", None
        except Exception as exc:
            fallback = heuristic_root_cause_analysis(service_name, diagnostics)
            return fallback, "heuristic_fallback", str(exc)[:500]

    fallback = heuristic_root_cause_analysis(service_name, diagnostics)
    return fallback, "heuristic", None
