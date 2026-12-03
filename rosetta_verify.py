"""
rosetta_verify.py
-----------------
End-to-end deployment verification for RSP Quantum's Rosetta Precompiler
on Amazon SageMaker AI (Real-Time endpoints and Enterprise Batch Transform).

Usage:
  # 1. Fast 6-target smoke test + calibration, Helios floor & L2 QPD checks
  rosetta-verify --endpoint rosetta-precompiler-endpoint --region us-west-1

  # 2. Utility-scale speed & memory check (uses Real-Time streaming up to 8 min)
  rosetta-verify --endpoint rosetta-precompiler-endpoint --region us-west-1 --mode utility

  # 3. Full suite (smoke + utility)
  rosetta-verify --endpoint rosetta-precompiler-endpoint --region us-west-1 --mode all

  # 4. Annual / Enterprise License only: SageMaker Batch Transform check (>25 MB / >8 min)
  rosetta-verify --mode batch --model-name rosetta-precompiler-v1 \
    --s3-input s3://my-bucket/in/ --s3-output s3://my-bucket/out/
"""

import argparse
import sys
import time
from typing import Any, Dict, List

import numpy as np
from qiskit import QuantumCircuit
from qiskit.circuit.library import QFTGate

from rsp_client import RSPClient


def build_ghz(num_qubits: int) -> QuantumCircuit:
    qc = QuantumCircuit(num_qubits)
    qc.h(0)
    for i in range(num_qubits - 1):
        qc.cx(i, i + 1)
    return qc


def build_qft(num_qubits: int) -> QuantumCircuit:
    qc = QuantumCircuit(num_qubits)
    qc.append(QFTGate(num_qubits), range(num_qubits))
    return qc.decompose()


def build_non_clifford_test(num_qubits: int = 4) -> QuantumCircuit:
    qc = QuantumCircuit(num_qubits)
    qc.h(0)
    for i in range(num_qubits - 1):
        qc.cx(i, i + 1)
    for i in range(num_qubits):
        qc.rz(np.pi / 7.0, i)
    return qc


def _format_val(val: Any, suffix: str = "") -> str:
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
    srv_ms = _format_val(diag.get("server_compile_ms"), " ms")
    rss_mb = _format_val(diag.get("worker_peak_rss_mb"), " MB")
    cal_src = diag.get("calibration_source", "default")
    tail = f" | {extra}" if extra else ""
    print(
        f"[PASS] {name:<30} | 2Q={str(metrics['2_qubit_gates']):<6} "
        f"| 2Q-D={str(metrics['2_qubit_depth']):<5} "
        f"| Srv={srv_ms:<10} | E2E={e2e_s:.2f}s "
        f"| RSS={rss_mb:<9} | Cal={cal_src}{tail}"
    )


def run_smoke_suite(client: RSPClient) -> None:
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
            "name": "IBM Nighthawk r3 (4Q)",
            "target_qc": qc4,
            "kwargs": dict(
                target=qc4,
                target_hardware="ibm_nighthawk_r3",
                epsilon=0.0,
                verify_digest=True,
            ),
        },
        {
            "name": "Quantinuum H1 (4Q)",
            "target_qc": qc4,
            "kwargs": dict(
                target=qc4,
                target_hardware="quantinuum_h1",
                epsilon=0.0,
                verify_digest=True,
            ),
        },
        {
            "name": "Quantinuum H2 (4Q)",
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

    print("=== Rosetta Precompiler: 6-Target Smoke Verification ===")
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
    # + Nighthawk rx-free basis guardrail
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
    assert "rx" not in hydrated[0].count_ops(), (
        "Nighthawk L2 Clifford doping should exclude continuous 'rx' from basis."
    )

    metrics_l2 = client.get_metrics(res_l2)
    _print_row(
        "Nighthawk r2 L2 Compact QPD",
        res_l2,
        metrics_l2,
        e2e_l2,
        extra=f"Kernels={len(hydrated)} gamma={metrics_l2['gamma']:.2f}",
    )


def run_utility_suite(client: RSPClient) -> None:
    print("\n=== Rosetta Precompiler: Utility-Scale Speed & Memory Verification ===")
    workloads = [
        (
            "1,000Q GHZ (IBM Heavy-Hex)",
            build_ghz(1000),
            dict(
                target_hardware="ibm_heavy_hex",
                routing_pass="single",
                epsilon=0.0,
                enable_noise_mitigation=False,
            ),
        ),
        (
            "520Q GHZ (IBM Nighthawk r3)",
            build_ghz(520),
            dict(
                target_hardware="ibm_nighthawk_r3",
                routing_pass="single",
                epsilon=0.0,
                enable_noise_mitigation=False,
            ),
        ),
        (
            "1,000Q GHZ (Quantinuum Helios)",
            build_ghz(1000),
            dict(
                target_hardware="quantinuum_helios",
                epsilon=0.0,
            ),
        ),
        (
            "56Q QFT (Quantinuum H2)",
            build_qft(56),
            dict(
                target_hardware="quantinuum_h2",
                epsilon=0.01,
                max_operator_error=0.01,
            ),
        ),
        (
            "100Q QFT (IBM Nighthawk r2)",
            build_qft(100),
            dict(
                target_hardware="ibm_nighthawk_r2",
                routing_pass="single",
                epsilon=0.01,
                max_operator_error=0.01,
                enable_noise_mitigation=False,
            ),
        ),
        (
            "98Q QFT (Quantinuum Helios)",
            build_qft(98),
            dict(
                target_hardware="quantinuum_helios",
                epsilon=0.01,
                enforce_hw_angle_floor=True,
            ),
        ),
    ]

    for name, qc, kwargs in workloads:
        t0 = time.perf_counter()
        res = client.compile(target=qc, verify_digest=True, stream=True, **kwargs)
        e2e = time.perf_counter() - t0
        assert res.get("status") == "SUCCESS", f"{name} failed: {res}"

        metrics = client.get_metrics(res)
        extra = ""
        if metrics["compressed_2q_gates"] > 0:
            extra = (
                f"Compressed={metrics['compressed_2q_gates']} "
                f"dOp<={metrics['operator_error_bound']:.4f}"
            )
        _print_row(name, res, metrics, e2e, extra=extra)


def run_batch_check(args: argparse.Namespace) -> None:
    print(
        "\n=== Rosetta Precompiler: SageMaker Batch Transform Verification "
        "(Annual / Enterprise License) ==="
    )
    client = RSPClient(region_name=args.region, aws_profile=args.profile)
    qc = build_ghz(520)
    t0 = time.perf_counter()
    res = client.compile_batch(
        target=qc,
        model_name=args.model_name,
        s3_input_uri=args.s3_input,
        s3_output_uri=args.s3_output,
        target_hardware="ibm_nighthawk_r3",
        instance_type=args.instance_type,
        routing_pass="single",
        epsilon=0.0,
        enable_noise_mitigation=False,
        verify_digest=True,
    )
    e2e = time.perf_counter() - t0
    assert res.get("status") == "SUCCESS", f"Batch Transform failed: {res}"

    metrics = client.get_metrics(res)
    _print_row("Batch 520Q Nighthawk r3", res, metrics, e2e)
    print(f"Batch Transform Job: {res.get('batch_transform_job_name')}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify Rosetta Precompiler AWS SageMaker AI deployment."
    )
    parser.add_argument(
        "--endpoint",
        help="SageMaker Real-Time endpoint name (or set RSP_SAGEMAKER_ENDPOINT).",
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
    parser.add_argument(
        "--mode",
        choices=["smoke", "utility", "all", "batch"],
        default="smoke",
        help="Verification depth (default: smoke; 'batch' requires an Annual / Enterprise license).",
    )
    parser.add_argument(
        "--model-name",
        help="SageMaker Model name (required for --mode batch).",
    )
    parser.add_argument(
        "--s3-input",
        help="S3 input prefix URI (required for --mode batch).",
    )
    parser.add_argument(
        "--s3-output",
        help="S3 output prefix URI (required for --mode batch).",
    )
    parser.add_argument(
        "--instance-type",
        default="ml.c5.2xlarge",
        help="Batch Transform instance type.",
    )
    args = parser.parse_args()

    try:
        if args.mode == "batch":
            if not (args.model_name and args.s3_input and args.s3_output):
                parser.error(
                    "--mode batch requires --model-name, --s3-input, and --s3-output."
                )
            run_batch_check(args)
            return

        client = RSPClient(
            endpoint_name=args.endpoint,
            region_name=args.region,
            aws_profile=args.profile,
        )
        if args.mode in ("smoke", "all"):
            run_smoke_suite(client)
        if args.mode in ("utility", "all"):
            run_utility_suite(client)
        print("\nAll verification checks passed.")
    except Exception as exc:
        print(f"\n[FAIL] Verification failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
