"""
smoke_test.py
-------------
Standalone 6-target SageMaker Real-Time endpoint smoke test for
RSP Quantum's Rosetta Precompiler.

Run:
    python smoke_test.py
    python smoke_test.py --endpoint rosetta-precompiler-test-ep --region us-west-1
"""

import argparse
import sys
import time
from typing import Any, Dict, List

import numpy as np
from qiskit import QuantumCircuit
from rsp_client import RSPClient


def build_ghz(num_qubits: int = 4) -> QuantumCircuit:
    qc = QuantumCircuit(num_qubits)
    qc.h(0)
    for i in range(num_qubits - 1):
        qc.cx(i, i + 1)
    return qc


def build_non_clifford_test(num_qubits: int = 4) -> QuantumCircuit:
    qc = QuantumCircuit(num_qubits)
    qc.h(0)
    for i in range(num_qubits - 1):
        qc.cx(i, i + 1)
    for i in range(num_qubits):
        qc.rz(np.pi / 7.0, i)
    return qc


def _fmt(val: Any, suffix: str = "") -> str:
    if val is None or val == "N/A":
        return "N/A"
    return f"{val}{suffix}"


def _print_row(
    name: str,
    res: Dict[str, Any],
    metrics: Dict[str, Any],
    e2e_s: float,
    extra: str = "",
) -> None:
    diag = res.get("diagnostics") or {}
    srv_ms = _fmt(diag.get("server_compile_ms"), " ms")
    rss_mb = _fmt(diag.get("worker_peak_rss_mb"), " MB")
    cal_src = diag.get("calibration_source", "default")
    tail = f" | {extra}" if extra else ""
    print(
        f"[PASS] {name:<30} | 2Q={str(metrics['2_qubit_gates']):<6} "
        f"| 2Q-D={str(metrics['2_qubit_depth']):<5} "
        f"| Srv={srv_ms:<10} | E2E={e2e_s:.2f}s "
        f"| RSS={rss_mb:<9} | Cal={cal_src}{tail}"
    )


def run_smoke_test(endpoint_name: str, region_name: str, aws_profile: str | None) -> None:
    client = RSPClient(
        endpoint_name=endpoint_name,
        region_name=region_name,
        aws_profile=aws_profile,
    )

    qc4 = build_ghz(4)
    qc_nc = build_non_clifford_test(4)

    ibm_cal = {
        "t1_us": {"0": 185.0, "1": 210.0, "2": 175.0, "3": 190.0},
        "t2_us": {"0": 120.0, "1": 145.0, "2": 115.0, "3": 130.0},
    }
    nighthawk_cal = {
        **ibm_cal,
        "edge_errors": {"0-1": 0.0021, "1-2": 0.0030, "2-3": 0.0025},
    }

    tests: List[Dict[str, Any]] = [
        {
            "name": "IBM Heavy-Hex (4Q + Cal)",
            "target_qc": qc4,
            "expect_cal": "request",
            "kwargs": dict(
                target=qc4,
                target_hardware="ibm_heavy_hex",
                epsilon=0.0,
                calibration=ibm_cal,
                verify_digest=True,
            ),
        },
        {
            "name": "IBM Nighthawk r2 (4Q + Edge)",
            "target_qc": qc4,
            "expect_cal": "request",
            "kwargs": dict(
                target=qc4,
                target_hardware="ibm_nighthawk_r2",
                epsilon=0.0,
                calibration=nighthawk_cal,
                verify_digest=True,
            ),
        },
        {
            "name": "IBM Nighthawk r3 (4Q Default)",
            "target_qc": qc4,
            "kwargs": dict(
                target=qc4,
                target_hardware="ibm_nighthawk_r3",
                epsilon=0.0,
                verify_digest=True,
            ),
        },
        {
            "name": "Quantinuum H1 (4Q Default)",
            "target_qc": qc4,
            "kwargs": dict(
                target=qc4,
                target_hardware="quantinuum_h1",
                epsilon=0.0,
                verify_digest=True,
            ),
        },
        {
            "name": "Quantinuum H2 (4Q Default)",
            "target_qc": qc4,
            "kwargs": dict(
                target=qc4,
                target_hardware="quantinuum_h2",
                epsilon=0.0,
                verify_digest=True,
            ),
        },
        {
            "name": "Quantinuum Helios (Floor)",
            "target_qc": qc4,
            "expect_cal": "request",
            "kwargs": dict(
                target=qc4,
                target_hardware="quantinuum_helios",
                epsilon=0.01,
                enforce_hw_angle_floor=True,
                calibration={"zzphase_fidelity": 0.99921},
                verify_digest=True,
            ),
        },
    ]

    print(f"=== Rosetta Precompiler 6-Target Smoke Test ({endpoint_name} / {region_name}) ===")
    for item in tests:
        t0 = time.perf_counter()
        res = client.compile(**item["kwargs"])
        e2e = time.perf_counter() - t0
        assert res.get("status") == "SUCCESS", f"{item['name']} failed: {res}"

        if item.get("expect_cal"):
            actual_cal = (res.get("diagnostics") or {}).get("calibration_source")
            if actual_cal is not None and actual_cal != item["expect_cal"]:
                raise AssertionError(
                    f"{item['name']}: expected calibration_source='{item['expect_cal']}', "
                    f"got '{actual_cal}'"
                )

        metrics = client.get_metrics(res, target=item["target_qc"])
        _print_row(
            item["name"],
            res,
            metrics,
            e2e,
            extra=f"Fid={metrics['fidelity_score']}",
        )

    # Verify L2 Compact Clifford Doping + Client-Side Delta-Patch Hydration
    t0 = time.perf_counter()
    res_l2 = client.compile(
        target=qc_nc,
        target_hardware="ibm_nighthawk_r2",
        routing_pass="doped_clifford",
        pec_samples=16,
        max_gamma=4.0,
        compact_ensemble=True,
        epsilon=0.0,
        verify_digest=True,
    )
    e2e_l2 = time.perf_counter() - t0
    assert res_l2.get("status") == "SUCCESS", f"L2 Doped Clifford failed: {res_l2}"

    hydrated = client.deserialize_result(res_l2, hydrate_ensemble=True)
    assert isinstance(hydrated, list) and len(hydrated) == 16, (
        f"Expected 16 hydrated QPD kernels, got {type(hydrated).__name__}"
    )

    metrics_l2 = client.get_metrics(res_l2)
    _print_row(
        "Nighthawk r2 L2 Compact QPD",
        res_l2,
        metrics_l2,
        e2e_l2,
        extra=f"Kernels={len(hydrated)} gamma={metrics_l2['gamma']:.2f}",
    )

    print("\nAll 7 smoke checks passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 6-target Rosetta SageMaker smoke test.")
    parser.add_argument(
        "--endpoint",
        default="rosetta-precompiler-test-ep",
        help="SageMaker endpoint name (default: rosetta-precompiler-test-ep).",
    )
    parser.add_argument(
        "--region",
        default="us-west-1",
        help="AWS region (default: us-west-1).",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Optional AWS CLI profile name.",
    )
    args = parser.parse_args()

    try:
        run_smoke_test(args.endpoint, args.region, args.profile)
    except Exception as exc:
        print(f"\n[FAIL] Smoke test failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
