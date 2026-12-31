import argparse
import json
import sys

import httpx

ALLOWED_SERVICES = {
    "sim-order-service": "http://127.0.0.1:8101",
    "sim-auth-service": "http://127.0.0.1:8102",
}

ALLOWED_FAULTS = (
    "healthy",
    "high_latency",
    "error_spike",
    "db_timeout",
    "memory_leak",
    "crash",
)


def print_status() -> None:
    print("\n=== Simulated Services Status ===")
    with httpx.Client(timeout=5.0) as client:
        for name, base_url in ALLOWED_SERVICES.items():
            try:
                state_resp = client.get(f"{base_url}/simulate/state")
                health_resp = client.get(f"{base_url}/health")
                state_data = state_resp.json() if state_resp.status_code == 200 else {}
                print(
                    f"- {name:20s} | health={health_resp.status_code} "
                    f"| state={json.dumps(state_data)}"
                )
            except Exception as exc:
                print(f"- {name:20s} | UNREACHABLE ({exc})")
    print()


def inject_fault(service: str, fault: str) -> int:
    base_url = ALLOWED_SERVICES[service]
    with httpx.Client(timeout=5.0) as client:
        resp = client.post(
            f"{base_url}/simulate/fault",
            json={"mode": fault},
        )
    print(f"[{service}] POST /simulate/fault ({fault}) -> {resp.status_code}: {resp.text}")
    return 0 if resp.status_code == 200 else 1


def recover_service(service: str) -> int:
    base_url = ALLOWED_SERVICES[service]
    with httpx.Client(timeout=5.0) as client:
        resp = client.post(f"{base_url}/simulate/recover")
    print(f"[{service}] POST /simulate/recover -> {resp.status_code}: {resp.text}")
    return 0 if resp.status_code == 200 else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safe fault injector for local DevOps simulation services only."
    )
    parser.add_argument(
        "--service",
        choices=sorted(ALLOWED_SERVICES.keys()),
        help="Allowlisted simulation service name.",
    )
    parser.add_argument(
        "--fault",
        choices=ALLOWED_FAULTS,
        help="Fault mode to inject.",
    )
    parser.add_argument(
        "--recover",
        action="store_true",
        help="Recover the specified service back to healthy.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show health & fault state of both simulation services.",
    )

    args = parser.parse_args()

    if args.status:
        print_status()
        return 0

    if not args.service:
        parser.error("--service is required unless --status is used.")

    if args.recover:
        return recover_service(args.service)

    if args.fault:
        return inject_fault(args.service, args.fault)

    parser.error("Provide --fault <mode>, --recover, or --status.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
