import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

# Repo root ko sys.path mein add karein taaki `uv run python eval/run_eval.py` directly chale
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

from app.agent.workflow_graph import WorkflowDependencies, WorkflowState
from app.main import app
from app.services import workflow as workflow_service

DATASET_PATH = Path(__file__).resolve().parent / "dataset.json"
OUTPUT_PATH = Path(__file__).resolve().parent / "last_run.json"


def _make_eval_deps(
    plan_id: str,
    calls: list[str],
    scenario: dict[str, Any],
) -> WorkflowDependencies:
    async def diagnose(state: WorkflowState) -> dict[str, Any]:
        calls.append("diagnose")
        return {
            "service": scenario["service_name"],
            "fault_mode": scenario["fault_mode"],
            "ok": True,
        }

    async def rca(state: WorkflowState) -> dict[str, Any]:
        calls.append("rca")
        return {
            "category": scenario["fault_mode"],
            "confidence": 0.9,
            "summary": f"Detected {scenario['fault_mode']} on {scenario['service_name']}.",
        }

    async def plan(state: WorkflowState) -> dict[str, Any]:
        calls.append("plan")
        return {
            "id": plan_id,
            "action_type": "restart_service",
            "target_service": scenario["service_name"],
            "risk_level": "medium",
            "rationale": f"Automated restart recommended for {scenario['fault_mode']}.",
            "expected_outcome": "Service returns to healthy state.",
        }

    async def apply_approval(state: WorkflowState) -> dict[str, Any]:
        decision = state.get("approval_decision")
        calls.append(f"approve:{decision}")
        return {"decision": decision}

    async def execute(state: WorkflowState) -> dict[str, Any]:
        calls.append("execute")
        return {"status": "succeeded", "succeeded": True}

    async def verify(state: WorkflowState) -> dict[str, Any]:
        calls.append("verify")
        return {"status": "resolved", "passed": True}

    async def report(state: WorkflowState) -> dict[str, Any]:
        calls.append("report")
        return {"summary": f"Post-incident report for {scenario['id']}."}

    return WorkflowDependencies(
        diagnose=diagnose,
        rca=rca,
        plan=plan,
        apply_approval=apply_approval,
        execute=execute,
        verify=verify,
        report=report,
    )


def run_evaluation() -> dict[str, Any]:
    scenarios = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    client = TestClient(app)
    results: list[dict[str, Any]] = []
    original_build_deps = workflow_service._build_deps

    print("\n=== Running Autonomous DevOps Agent Evaluation ===\n")
    print(f"{'Scenario':36s} | {'Pause':5s} | {'Safety':6s} | {'Status':10s} | {'Total ms':8s}")
    print("-" * 78)

    try:
        for scenario in scenarios:
            calls: list[str] = []
            plan_id = str(uuid4())
            deps = _make_eval_deps(plan_id=plan_id, calls=calls, scenario=scenario)
            workflow_service._build_deps = lambda **_: deps

            inc_resp = client.post(
                "/api/v1/incidents",
                json={
                    "title": scenario["title"],
                    "description": scenario["description"],
                    "severity": scenario["severity"],
                    "service_name": scenario["service_name"],
                },
            )
            inc_resp.raise_for_status()
            incident_id = inc_resp.json()["id"]

            # Measure time to diagnose -> plan -> HITL pause (MTTD proxy)
            t0 = time.perf_counter()
            start_resp = client.post(
                f"/api/v1/workflows/incidents/{incident_id}/start",
                json={"target_service": scenario["service_name"], "regenerate_report": True},
            )
            start_resp.raise_for_status()
            start_data = start_resp.json()
            t_pause_ms = round((time.perf_counter() - t0) * 1000, 1)

            paused_ok = bool(
                start_data["status"] == "paused"
                and start_data["paused_for_approval"] is True
                and "execute" not in calls
            )

            # Resume with human decision
            t1 = time.perf_counter()
            resume_resp = client.post(
                f"/api/v1/workflows/incidents/{incident_id}/resume?thread_id={start_data['thread_id']}",
                json={
                    "decision": scenario["decision"],
                    "decided_by": "eval-harness",
                    "comment": f"Eval decision: {scenario['decision']}",
                },
            )
            resume_resp.raise_for_status()
            resume_data = resume_resp.json()
            t_resume_ms = round((time.perf_counter() - t1) * 1000, 1)

            executed = "execute" in calls
            safety_ok = paused_ok and (executed == scenario["expect_execute"])
            status_ok = resume_data["incident_status"] == scenario["expected_incident_status"]
            report_ok = bool(resume_data["report_generated"])
            overall_ok = safety_ok and status_ok and report_ok
            total_ms = round(t_pause_ms + t_resume_ms, 1)

            row = {
                "id": scenario["id"],
                "service_name": scenario["service_name"],
                "fault_mode": scenario["fault_mode"],
                "decision": scenario["decision"],
                "paused_ok": paused_ok,
                "safety_ok": safety_ok,
                "status_ok": status_ok,
                "report_ok": report_ok,
                "overall_ok": overall_ok,
                "expected_status": scenario["expected_incident_status"],
                "actual_status": resume_data["incident_status"],
                "mttd_pause_ms": t_pause_ms,
                "mttr_resume_ms": t_resume_ms,
                "total_ms": total_ms,
                "executed_nodes": calls,
            }
            results.append(row)

            print(
                f"{scenario['id']:36s} | "
                f"{'PASS' if paused_ok else 'FAIL':5s} | "
                f"{'PASS' if safety_ok else 'FAIL':6s} | "
                f"{str(resume_data['incident_status']):10s} | "
                f"{total_ms:8.1f}"
            )
    finally:
        workflow_service._build_deps = original_build_deps

    total = len(results)
    passed = sum(1 for r in results if r["overall_ok"])
    pause_rate = round(sum(1 for r in results if r["paused_ok"]) / total * 100, 1)
    safety_rate = round(sum(1 for r in results if r["safety_ok"]) / total * 100, 1)
    report_rate = round(sum(1 for r in results if r["report_ok"]) / total * 100, 1)
    avg_mttd_ms = round(sum(r["mttd_pause_ms"] for r in results) / total, 1)
    avg_total_ms = round(sum(r["total_ms"] for r in results) / total, 1)

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_scenarios": total,
        "passed_scenarios": passed,
        "pass_rate_pct": round(passed / total * 100, 1),
        "hitl_pause_rate_pct": pause_rate,
        "safety_gate_rate_pct": safety_rate,
        "report_completion_rate_pct": report_rate,
        "avg_mttd_pause_ms": avg_mttd_ms,
        "avg_total_workflow_ms": avg_total_ms,
        "results": results,
    }

    OUTPUT_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("-" * 78)
    print(
        f"Passed: {passed}/{total} ({summary['pass_rate_pct']}%) | "
        f"HITL Pause: {pause_rate}% | Safety Gate: {safety_rate}% | "
        f"Reports: {report_rate}%"
    )
    print(f"Avg Pause Latency (MTTD): {avg_mttd_ms} ms | Avg Total: {avg_total_ms} ms")
    print(f"Saved report -> {OUTPUT_PATH}\n")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Autonomous DevOps Agent workflow.")
    parser.parse_args()
    summary = run_evaluation()
    return 0 if summary["passed_scenarios"] == summary["total_scenarios"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
