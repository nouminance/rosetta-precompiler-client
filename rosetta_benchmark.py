"""
rosetta_benchmark.py
--------------------
Head-to-head benchmark runner comparing a live Amazon SageMaker AI Rosetta
Precompiler endpoint against isolated local subprocesses of Vanilla Qiskit
Optimization Level 3 (and optional PyTKET Standard) on identical hardware
topologies and native gate sets.

Usage:
  # Fast standard suite (Heavy-Hex, Nighthawk r2, Quantinuum H2, Quantinuum Helios)
  rosetta-benchmark --endpoint rosetta-precompiler-endpoint --region us-west-1 --suite standard

  # Utility-scale suite (56Q H2, 100Q QFT, 120Q 2D Trotter, 520Q Nighthawk r3, 1,000Q GHZ)
  rosetta-benchmark --endpoint rosetta-precompiler-endpoint --region us-west-1 --suite utility

  # Include PyTKET baseline and export JSON report
  rosetta-benchmark --endpoint rosetta-precompiler-endpoint --suite all --include-pytket \
    --output benchmark_results.json
"""

import argparse
import base64
import io
import json
import os
import platform
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from qiskit import QuantumCircuit, qpy, transpile
from qiskit.circuit.library import QFTGate
from qiskit.transpiler import CouplingMap

from rsp_client import RSPClient

IBM_HEAVY_HEX_BASIS = ["ecr", "cz", "id", "rz", "sx", "x"]
IBM_NIGHTHAWK_BASIS = ["cz", "rzz", "rx", "rz", "sx", "x", "id"]
QUANTINUUM_QISKIT_BASIS = ["rzz", "rx", "ry", "rz"]


@dataclass
class WorkloadSpec:
    name: str
    family: str
    num_qubits: int
    target_hardware: str
    routing_pass: str
    epsilon: float
    timeout_s: int
    enforce_hw_angle_floor: bool = False
    max_operator_error: Optional[float] = None
    stream: bool = False


# ==========================================
# 1. DETERMINISTIC CIRCUIT GENERATORS
# ==========================================


def build_ghz(n: int) -> QuantumCircuit:
    qc = QuantumCircuit(n)
    qc.h(0)
    for i in range(n - 1):
        qc.cx(i, i + 1)
    return qc


def build_qft(n: int) -> QuantumCircuit:
    qc = QuantumCircuit(n)
    qc.append(QFTGate(n), range(n))
    return qc.decompose()


def build_tfim_1d(n: int, steps: int = 5) -> QuantumCircuit:
    qc = QuantumCircuit(n)
    for _ in range(steps):
        for i in range(0, n - 1, 2):
            qc.rzz(0.35, i, i + 1)
        for i in range(1, n - 1, 2):
            qc.rzz(0.35, i, i + 1)
        for i in range(n):
            qc.rx(0.25, i)
    return qc


def build_trotter_2d(n: int, steps: int = 3) -> QuantumCircuit:
    cols = int(np.ceil(np.sqrt(n)))
    rows = int(np.ceil(n / cols))
    qc = QuantumCircuit(n)
    edges: List[Tuple[int, int]] = []
    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u >= n:
                continue
            if c + 1 < cols and (u + 1) < n:
                edges.append((u, u + 1))
            if r + 1 < rows and (u + cols) < n:
                edges.append((u, u + cols))
    for _ in range(steps):
        for u, v in edges:
            qc.rzz(0.25, u, v)
        for q in range(n):
            qc.rx(0.15, q)
    return qc


def build_qaoa_3reg(n: int, p: int = 2, seed: int = 42) -> QuantumCircuit:
    import networkx as nx

    g = nx.random_regular_graph(3, n, seed=seed)
    qc = QuantumCircuit(n)
    for q in range(n):
        qc.h(q)
    for layer in range(p):
        gamma = 0.31 * (layer + 1)
        beta = 0.22 * (layer + 1)
        for u, v in g.edges():
            qc.rzz(gamma, int(u), int(v))
        for q in range(n):
            qc.rx(beta, q)
    return qc


def build_circuit(family: str, num_qubits: int) -> QuantumCircuit:
    if family == "ghz":
        return build_ghz(num_qubits)
    if family == "qft":
        return build_qft(num_qubits)
    if family == "tfim":
        return build_tfim_1d(num_qubits, steps=5)
    if family == "trotter2d":
        return build_trotter_2d(num_qubits, steps=3)
    if family == "qaoa":
        return build_qaoa_3reg(num_qubits, p=2)
    raise ValueError(f"Unknown circuit family: {family}")


# ==========================================
# 2. MATCHING TOPOLOGY BUILDERS
# ==========================================


def build_matching_coupling_map(
    target_hardware: str, num_qubits: int
) -> Optional[CouplingMap]:
    if target_hardware == "ibm_heavy_hex":
        d = 3
        while True:
            cmap = CouplingMap.from_heavy_hex(distance=d)
            if cmap.size() >= max(num_qubits, 1):
                cmap.make_symmetric()
                return cmap
            d += 2

    if target_hardware == "ibm_nighthawk_r2":
        if num_qubits <= 120:
            cmap = CouplingMap.from_grid(10, 12)
        else:
            side = int(np.ceil(np.sqrt(num_qubits)))
            cmap = CouplingMap.from_grid(side, side)
        cmap.make_symmetric()
        return cmap

    if target_hardware == "ibm_nighthawk_r3":
        if num_qubits <= 520:
            cmap = CouplingMap.from_grid(20, 26)
        else:
            side = int(np.ceil(np.sqrt(num_qubits)))
            cmap = CouplingMap.from_grid(side, side)
        cmap.make_symmetric()
        return cmap

    return None  # All-to-all Quantinuum targets


def _peak_ram_mb() -> Optional[float]:
    if platform.system() == "Linux" and os.path.exists("/proc/self/status"):
        try:
            with open("/proc/self/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmHWM:"):
                        kb = float(line.split()[1])
                        return round(kb / 1024.0, 1)
        except Exception:
            pass

    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if platform.system() == "Darwin":
            return round(rss / (1024.0 * 1024.0), 1)
        return round(rss / 1024.0, 1)
    except Exception:
        return None


def _count_qiskit_2q(qc: QuantumCircuit) -> Tuple[int, int]:
    two_q = 0
    for inst in qc.data:
        name = inst.operation.name
        if name in ("barrier", "measure", "delay", "reset"):
            continue
        if len(inst.qubits) == 2:
            two_q += 3 if name == "swap" else 1

    two_q_depth = int(
        qc.depth(
            filter_function=lambda inst: len(inst.qubits) == 2
            and inst.operation.name not in ("barrier", "measure", "delay", "reset")
        )
    )
    return int(two_q), two_q_depth


# ==========================================
# 3. ISOLATED LOCAL BASELINE SUBPROCESS WORKER
# ==========================================


def _run_internal_worker() -> None:
    req = json.loads(sys.stdin.read())
    engine = req["engine"]
    target_hardware = req["target_hardware"]
    qc = list(qpy.load(io.BytesIO(base64.b64decode(req["qpy_b64"]))))[0]

    t0 = time.perf_counter()
    if engine == "qiskit":
        cmap = build_matching_coupling_map(target_hardware, qc.num_qubits)
        if target_hardware == "ibm_heavy_hex":
            basis = IBM_HEAVY_HEX_BASIS
        elif target_hardware.startswith("ibm_nighthawk"):
            basis = IBM_NIGHTHAWK_BASIS
        else:
            basis = QUANTINUUM_QISKIT_BASIS

        compiled = transpile(
            qc,
            basis_gates=basis,
            coupling_map=cmap,
            optimization_level=3,
            seed_transpiler=42,
        )
        elapsed = time.perf_counter() - t0
        two_q, two_q_d = _count_qiskit_2q(compiled)
        out = {
            "status": "OK",
            "two_q": two_q,
            "two_q_depth": two_q_d,
            "time_s": round(elapsed, 3),
            "peak_ram_mb": _peak_ram_mb(),
        }

    elif engine == "pytket":
        from pytket.architecture import Architecture
        from pytket.circuit import OpType
        from pytket.extensions.qiskit import qiskit_to_tk
        from pytket.passes import (
            AutoRebase,
            DefaultMappingPass,
            FullPeepholeOptimise,
            RemoveRedundancies,
            SequencePass,
        )

        tk = qiskit_to_tk(qc)
        if target_hardware.startswith("quantinuum"):
            SequencePass(
                [
                    FullPeepholeOptimise(),
                    AutoRebase({OpType.ZZPhase, OpType.PhasedX, OpType.Rz}),
                    RemoveRedundancies(),
                ]
            ).apply(tk)
        else:
            cmap = build_matching_coupling_map(target_hardware, qc.num_qubits)
            arch = Architecture(list(cmap.get_edges()))
            basis = (
                {OpType.CZ, OpType.Rz, OpType.SX, OpType.X}
                if target_hardware.startswith("ibm_nighthawk")
                else {OpType.ECR, OpType.Rz, OpType.SX, OpType.X}
            )
            SequencePass(
                [
                    DefaultMappingPass(arch),
                    AutoRebase(basis),
                    RemoveRedundancies(),
                ]
            ).apply(tk)

        elapsed = time.perf_counter() - t0
        two_q = sum(
            1
            for cmd in tk.get_commands()
            if len(cmd.qubits) == 2 and cmd.op.type != OpType.Barrier
        )
        out = {
            "status": "OK",
            "two_q": int(two_q),
            "two_q_depth": int(tk.depth_2q()),
            "time_s": round(elapsed, 3),
            "peak_ram_mb": _peak_ram_mb(),
        }
    else:
        raise ValueError(f"Unknown engine: {engine}")

    print(json.dumps(out))


def run_local_baseline(
    engine: str,
    qc: QuantumCircuit,
    target_hardware: str,
    timeout_s: int,
) -> Dict[str, Any]:
    buf = io.BytesIO()
    qpy.dump(qc, buf)
    payload = json.dumps(
        {
            "engine": engine,
            "target_hardware": target_hardware,
            "qpy_b64": base64.b64encode(buf.getvalue()).decode("utf-8"),
        }
    )
    try:
        proc = subprocess.run(
            [sys.executable, os.path.abspath(__file__), "--_internal-worker"],
            input=payload,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip().splitlines()[-1]
            return {"status": f"ERROR ({err[:40]})"}
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {"status": f"TIMEOUT (>{timeout_s}s)"}


# ==========================================
# 4. SUITE DEFINITIONS & REPORTING
# ==========================================

STANDARD_SUITE = [
    WorkloadSpec("16Q QFT", "qft", 16, "ibm_heavy_hex", "double", 0.0, 45),
    WorkloadSpec("16Q QFT", "qft", 16, "ibm_nighthawk_r2", "double", 0.0, 45),
    WorkloadSpec("16Q QFT", "qft", 16, "quantinuum_h2", "double", 0.0, 45),
    WorkloadSpec("16Q QFT", "qft", 16, "quantinuum_helios", "double", 0.0, 45),
    WorkloadSpec("40Q TFIM", "tfim", 40, "ibm_nighthawk_r2", "double", 0.0, 45),
    WorkloadSpec("40Q TFIM", "tfim", 40, "quantinuum_h2", "double", 0.0, 45),
    WorkloadSpec("40Q TFIM", "tfim", 40, "quantinuum_helios", "double", 0.0, 45),
]

UTILITY_SUITE = [
    WorkloadSpec(
        "56Q QFT (dOp<=0.01)",
        "qft",
        56,
        "quantinuum_h2",
        "single",
        0.01,
        60,
        max_operator_error=0.01,
        stream=True,
    ),
    WorkloadSpec(
        "56Q GHZ",
        "ghz",
        56,
        "quantinuum_h2",
        "single",
        0.0,
        45,
        stream=True,
    ),
    WorkloadSpec(
        "100Q QFT (dOp<=0.01)",
        "qft",
        100,
        "ibm_nighthawk_r2",
        "single",
        0.01,
        60,
        max_operator_error=0.01,
        stream=True,
    ),
    WorkloadSpec(
        "98Q QFT (Helios Floor)",
        "qft",
        98,
        "quantinuum_helios",
        "single",
        0.01,
        60,
        enforce_hw_angle_floor=True,
        stream=True,
    ),
    WorkloadSpec(
        "120Q 2D Trotter",
        "trotter2d",
        120,
        "ibm_nighthawk_r2",
        "single",
        0.0,
        60,
        stream=True,
    ),
    WorkloadSpec(
        "520Q GHZ",
        "ghz",
        520,
        "ibm_nighthawk_r3",
        "single",
        0.0,
        45,
        stream=True,
    ),
    WorkloadSpec(
        "1,000Q GHZ",
        "ghz",
        1000,
        "ibm_heavy_hex",
        "single",
        0.0,
        45,
        stream=True,
    ),
    WorkloadSpec(
        "1,000Q GHZ",
        "ghz",
        1000,
        "quantinuum_helios",
        "single",
        0.0,
        45,
        stream=True,
    ),
]


def _fmt_engine(data: Dict[str, Any]) -> Tuple[str, str, str]:
    if data.get("status") != "OK":
        return data.get("status", "ERR"), "—", "—"
    gates = f"{data['two_q']} / {data['two_q_depth']}"
    t_str = f"{data['time_s']:.2f} s"
    ram = f"{data['peak_ram_mb']} MB" if data.get("peak_ram_mb") is not None else "N/A"
    return gates, t_str, ram


def _print_table(headers: List[str], rows: List[List[str]]) -> None:
    try:
        from tabulate import tabulate

        print("\n" + tabulate(rows, headers=headers, tablefmt="github"))
        return
    except ImportError:
        pass

    widths = [max(len(h), *(len(str(r[i])) for r in rows)) for i, h in enumerate(headers)]
    sep = " | ".join("-" * w for w in widths)
    print("\n" + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    print(sep)
    for row in rows:
        print(" | ".join(str(row[i]).ljust(widths[i]) for i, _ in enumerate(headers)))


def main() -> None:
    if "--_internal-worker" in sys.argv:
        _run_internal_worker()
        return

    parser = argparse.ArgumentParser(
        description="Benchmark SageMaker Rosetta Precompiler against local Qiskit L3 / PyTKET."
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
        "--suite",
        choices=["standard", "utility", "all"],
        default="standard",
        help="Benchmark suite to run (default: standard).",
    )
    parser.add_argument(
        "--include-pytket",
        action="store_true",
        help="Also benchmark local PyTKET Standard in isolated subprocesses.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional path to save full JSON benchmark telemetry.",
    )
    args = parser.parse_args()

    client = RSPClient(
        endpoint_name=args.endpoint,
        region_name=args.region,
        aws_profile=args.profile,
    )

    specs: List[WorkloadSpec] = []
    if args.suite in ("standard", "all"):
        specs.extend(STANDARD_SUITE)
    if args.suite in ("utility", "all"):
        specs.extend(UTILITY_SUITE)

    records: List[Dict[str, Any]] = []
    table_rows: List[List[str]] = []
    headers = [
        "Workload",
        "Target",
        "Rosetta (2Q/2Q-D)",
        "Rosetta Srv (E2E)",
        "Rosetta RSS",
        "Qiskit L3 (2Q/2Q-D)",
        "Qiskit Time / RAM",
    ]
    if args.include_pytket:
        headers.extend(["PyTKET (2Q/2Q-D)", "PyTKET Time / RAM"])

    print(
        f"Running {len(specs)} benchmark workload(s) against SageMaker endpoint "
        f"'{client.endpoint_name}'..."
    )

    for spec in specs:
        print(f" -> {spec.name} on {spec.target_hardware} ...", flush=True)
        qc = build_circuit(spec.family, spec.num_qubits)

        # 1. Live SageMaker Rosetta Precompiler
        t0 = time.perf_counter()
        res = client.compile(
            target=qc,
            target_hardware=spec.target_hardware,
            routing_pass=spec.routing_pass,
            epsilon=spec.epsilon,
            max_operator_error=spec.max_operator_error,
            enable_noise_mitigation=False,
            enforce_hw_angle_floor=spec.enforce_hw_angle_floor,
            verify_digest=True,
            stream=spec.stream,
        )
        e2e_s = round(time.perf_counter() - t0, 3)
        metrics = client.get_metrics(res)
        diag = res.get("diagnostics") or {}
        srv_ms = diag.get("server_compile_ms")
        worker_rss = diag.get("worker_peak_rss_mb")

        # 2. Isolated Local Qiskit L3
        qk = run_local_baseline("qiskit", qc, spec.target_hardware, spec.timeout_s)
        qk_gates, qk_time, qk_ram = _fmt_engine(qk)

        # 3. Optional Isolated Local PyTKET
        tk: Optional[Dict[str, Any]] = None
        if args.include_pytket:
            tk = run_local_baseline("pytket", qc, spec.target_hardware, spec.timeout_s)

        srv_label = f"{srv_ms} ms ({e2e_s:.2f} s)" if srv_ms is not None else f"{e2e_s:.2f} s E2E"
        rss_label = f"{worker_rss} MB" if worker_rss is not None else "N/A"

        row = [
            spec.name,
            spec.target_hardware,
            f"{metrics['2_qubit_gates']} / {metrics['2_qubit_depth']}",
            srv_label,
            rss_label,
            qk_gates,
            f"{qk_time} / {qk_ram}" if qk.get("status") == "OK" else qk_gates,
        ]
        if args.include_pytket and tk is not None:
            tk_gates, tk_time, tk_ram = _fmt_engine(tk)
            row.extend(
                [
                    tk_gates,
                    f"{tk_time} / {tk_ram}" if tk.get("status") == "OK" else tk_gates,
                ]
            )

        table_rows.append(row)
        records.append(
            {
                "workload": spec.name,
                "target_hardware": spec.target_hardware,
                "num_qubits": spec.num_qubits,
                "epsilon": spec.epsilon,
                "max_operator_error": spec.max_operator_error,
                "stream": spec.stream,
                "rosetta": {
                    "two_q": metrics["2_qubit_gates"],
                    "two_q_depth": metrics["2_qubit_depth"],
                    "compressed_2q_gates": metrics["compressed_2q_gates"],
                    "operator_error_bound": metrics["operator_error_bound"],
                    "server_compile_ms": srv_ms,
                    "e2e_s": e2e_s,
                    "worker_peak_rss_mb": worker_rss,
                },
                "qiskit_l3": qk,
                "pytket": tk,
            }
        )

    _print_table(headers, table_rows)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(records, f, indent=2)
        print(f"\nSaved benchmark report to {args.output}")


if __name__ == "__main__":
    main()
