# Rosetta Precompiler

**By RSP Quantum**

A hardware-aware quantum precompiler deployed privately inside your AWS account via **Amazon SageMaker AI (AWS Marketplace)**. Engineered for utility-scale compilation across planar superconducting (**IBM Heavy-Hex**), 4-connected square-lattice (**IBM Nighthawk r2 / r3**), and all-to-all trapped-ion (**Quantinuum H1, H2, and Helios**) architectures.

Rosetta Precompiler combines structure-aware algebraic pre-passes (logarithmic-depth GHZ synthesis, hardware-native spanning trees, and fidelity-budgeted **Rosetta Core Compression**) with native gate-set optimization (`{ecr, cz, rz, sx, x}` on IBM Heavy-Hex; `{cz, rzz, rx, rz, sx, x}` on IBM Nighthawk; `{ZZPhase, PhasedX, Rz}` via noise-aware TK2-Weyl decomposition on Quantinuum) and multi-tier error mitigation (Spacetime QEC and Configurable-Gamma Clifford Doping with compact delta-patch QPD serialization).

> **Executive Benchmark Dossier:** Download the full technical evaluation summary (IBM Nighthawk r2/r3, IBM Heavy-Hex, and Quantinuum H2) at `https://<YOUR_DOMAIN>/benchmarks`.

---

## Supported Hardware Profiles

| Target Key | Architecture | Qubits / Topology | Native Gate Set | Special Capabilities |
| :--- | :--- | :--- | :--- | :--- |
| **`ibm_heavy_hex`** | IBM Heavy-Hex | Dynamic Heavy-Hex lattice | `ecr`, `cz`, `rz`, `sx`, `x` | BFS spanning-tree GHZ, lookahead routing, L1–L4 mitigation |
| **`ibm_nighthawk_r2`** | IBM Nighthawk r2 | 120Q (`10×12` 4-connected grid) | `cz`, `rzz`, `rx`, `rz`, `sx`, `x` | Degree-4 crosstalk & edge-error-aware layout, fractional `rzz`/`rx` |
| **`ibm_nighthawk_r3`** | IBM Nighthawk r3 | 520Q (`20×26` 4-connected grid) | `cz`, `rzz`, `rx`, `rz`, `sx`, `x` | Utility-scale 4-connected square-lattice routing & QEC |
| **`quantinuum_h1`** | Quantinuum H1 | 20Q all-to-all (5 gate zones) | `ZZPhase`, `PhasedX`, `Rz` | Noise-aware TK2-Weyl optimization, log-depth GHZ |
| **`quantinuum_h2`** | Quantinuum H2 | 56Q all-to-all (4 gate zones) | `ZZPhase`, `PhasedX`, `Rz` | Noise-aware TK2-Weyl optimization, log-depth GHZ, non-halting 56Q capacity warnings |
| **`quantinuum_helios`** | Quantinuum Helios | 98Q all-to-all (8 gate zones / 4 parallel 2Q) | `ZZPhase`, `PhasedX`, `Rz` | `0.99921` default 2Q fidelity, deterministic hardware angle-floor enforcement (`Rzz >= 1e-4 rad`, `Rxy >= 3e-4 rad`) |

*(Target aliases `"h1"`, `"h2"`, `"helios"`, and `"helios-1"` are also accepted.)*

---

## Core Architecture & Capabilities

### IBM Nighthawk Pipeline (`ibm_nighthawk_r2` & `ibm_nighthawk_r3`)
* **Native 4-Connected Square-Lattice Topology:** Compiles directly onto exact `10×12` (120Q) and `20×26` (520Q) 2D square grids (or a live buyer-supplied coupling map), with automatic square-grid scaling if circuits exceed chip dimensions.
* **Native Fractional Gate Support (`cz`, `rzz`, `rx`):** Preserves hardware-native fractional `rzz` and `rx` rotations for lower 2Q depth. During L2/L4 Clifford doping (`doped_clifford` / `doped_clifford_spacetime`), continuous `rx` is automatically excluded from the basis so all non-Clifford 1Q angles stay on virtual `rz` and are captured by the Clifford QPD orchestrator.
* **Degree-4 Noise Mitigation & QEC:** Replaces Heavy-Hex degree-3 junction heuristics with interior degree-4 hub crosstalk penalties (`SquareLatticeDenseTNPass`, `SquareLatticeNoiseLayoutPass` with per-edge error scoring via `edge_errors`), interior-hub patch locking (`SquareLatticeSpacetimeLayout`), and degree-3/4 neighbor ancilla scheduling (`SquareLatticeSyndromeScheduler`).

### Quantinuum H-Series & Helios Pipeline (`quantinuum_h1`, `quantinuum_h2`, `quantinuum_helios`)
* **Noise-Aware Native `{ZZPhase, PhasedX, Rz}` TK2-Weyl Optimization:** Eliminates the 2× `RZZ` gate inflation of standard CX-based compilation through native TK2-Weyl synthesis, commutation, and redundancy elimination calibrated to daily `zzphase_fidelity` (strictly locked to `1.0` on lossless `epsilon=0.0` runs unless overridden).
* **Helios 98Q Profile & Hardware Angle-Floor Enforcement:** Supports Quantinuum Helios (98 qubits, 8 gate zones / 4 parallel 2Q zones, `0.99921` default 2Q fidelity). Set `enforce_hw_angle_floor=True` to deterministically remove rotations below Helios control-system minimums (`Rzz < 1e-4 rad`, `Rxy < 3e-4 rad`) while folding their exact analytical operator-norm error bound (`hw_angle_floor_error_bound`) into `operator_error_bound`.
* **Verified Logarithmic-Depth GHZ Synthesis:** Synthesizes $N$-qubit GHZ circuits into a balanced binary tree with exact two-qubit depth $\lceil \log_2 N \rceil$ (`56Q H2 GHZ` in **2Q depth 6**; `1,000Q GHZ` in **2Q depth 10**), guarded by equivalence checks.
* **Fidelity-Budgeted Rosetta Core Compression:** Driven by `epsilon` (strictly lossless at `epsilon=0.0`) with optional hard analytical error ceiling `max_operator_error`, leaving standalone Clifford entanglers untouched.
* **Utility-Scale Linear-Time Fast Path & Dynamic QEC Safety:** Automatically switches to linear-time TK2 synthesis above 40 qubits or 1,500 2Q gates and disables implicit wire swaps whenever mid-circuit measurements, resets, or classical conditionals are present.

### IBM Heavy-Hex Pipeline (`ibm_heavy_hex`) & Multi-Tier Error Mitigation
* **Topology-Aware Spanning-Tree GHZ Synthesis:** Maps GHZ circuits onto an exact $N-1$ SWAP-free BFS spanning tree centered on the Heavy-Hex lattice (`1,000Q GHZ` in **402 ms server time / 0.67 s E2E** at 2Q depth 57).
* **Compact Delta-Patch QPD Ensembles (L2/L4):** Configurable `max_gamma` and `max_doped_gates` ceilings with `compact_ensemble=True` (default), transmitting one ISA-routed skeleton plus a compact delta-patch manifest (~100× smaller than serializing $N$ full QPY circuits) hydrated locally via `client.deserialize_result()` and recombined with `client.recombine_qpd_expectation()`.

| Level | `routing_pass` | Mechanism | Best For |
| :---: | :--- | :--- | :--- |
| **L1** | `"single"` / `"double"` | High-speed planar routing (`single` for utility-scale width; `double` for dense mid-scale circuits) | Maximum throughput & lowest gate count |
| **L2** | `"doped_clifford"` | Exact quadrant-aware Clifford doping with configurable `max_gamma` / `max_doped_gates` and compact QPD hydration | Non-Clifford variational & phase workloads |
| **L3** | `"spacetime_qec"` | Crosstalk-aware patch locking with periodic ancilla syndrome extraction | Crosstalk avoidance & live syndrome telemetry |
| **L4** | `"doped_clifford_spacetime"` | Unified Clifford doping over a locked Spacetime QEC patch | High-noise hardware runs requiring suppression + mitigation |

---

## Installation & Cloud Notebook Setup

### Local Installation (via `pyproject.toml`)

```bash
# Core SageMaker AI client SDK
pip install .

# Include benchmark/verification utilities, cloud notebook packages, or hardware connectors
pip install ".[benchmarks]"
pip install ".[notebooks]"
pip install ".[hardware]"
pip install ".[all]"
```

### Cloud Notebook Environments (Amazon SageMaker Studio / Amazon Braket / JupyterLab)

Rosetta Precompiler runs 100% inside your AWS account with zero external network calls from the container.

#### 1. Amazon SageMaker Studio (Recommended)
1. Launch **JupyterLab** using the **Data Science 3.0** image (`Python 3 (ipykernel)`).
2. Confirm the Studio Space execution IAM role includes:
   * `sagemaker:InvokeEndpoint` (Real-Time endpoints)
   * `sagemaker:CreateTransformJob` & `sagemaker:DescribeTransformJob` (Annual / Enterprise Batch Transform)
   * `s3:PutObject` & `s3:GetObject` on your input/output bucket (Annual / Enterprise Batch Transform)
3. Install the companion SDK inside a notebook cell:
   ```python
   %pip install -q "git+[https://github.com/](https://github.com/)<YOUR_ORG>/rosetta-client.git#egg=rsp-rosetta-client[notebooks,benchmarks]"
   ```
   *(Or if cloned locally inside Studio: `%pip install -q -e ".[notebooks,benchmarks]"`.)*
4. Set your endpoint environment variable once per session:
   ```python
   import os
   os.environ["RSP_SAGEMAKER_ENDPOINT"] = "rosetta-precompiler-endpoint"
   ```

#### 2. Amazon Braket Managed Notebooks
1. Select the `conda_braket` kernel.
2. Attach `sagemaker:InvokeEndpoint` (and Batch Transform permissions if using `compile_batch()` on an Annual / Enterprise license) to your Braket notebook execution role.
3. Install with hardware extras (`%pip install -q ".[hardware,benchmarks]"`) to compile on SageMaker and dispatch directly to Braket QPUs via `client.submit_to_hardware(..., braket_device_arn=...)`.

#### 3. External Notebooks (Local Jupyter / Google Colab)
Configure AWS credentials (`aws configure` or `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION`) matching the region of your SageMaker endpoint (e.g., `us-west-1`), then pass `aws_profile="..."` or `region_name="us-west-1"` to `RSPClient(...)`.

---

## Quick Start (Amazon SageMaker AI)

### 1. Verify Your Live SageMaker Deployment

```bash
# Fast 6-target smoke test (Heavy-Hex, Nighthawk r2/r3, H1, H2, Helios + SHA-256 verification)
rosetta-verify --endpoint rosetta-precompiler-endpoint --region us-west-1

# Utility-scale speed & memory benchmark (1,000Q GHZ + 520Q Nighthawk r3 + 100Q QFT)
rosetta-verify --endpoint rosetta-precompiler-endpoint --region us-west-1 --mode utility
```

### 2. IBM Nighthawk r2 / r3 (`ibm_nighthawk_r2`, `ibm_nighthawk_r3`)

```python
from qiskit import QuantumCircuit
from qiskit.circuit.library import QFTGate
from rsp_client import RSPClient

client = RSPClient(
    endpoint_name="rosetta-precompiler-endpoint",
    region_name="us-west-1",
)

qc = QuantumCircuit(100)
qc.append(QFTGate(100), range(100))
qc = qc.decompose()

result = client.compile(
    target=qc,
    target_hardware="ibm_nighthawk_r2",  # or "ibm_nighthawk_r3" (520Q) / "ibm_heavy_hex"
    routing_pass="single",
    epsilon=0.01,                        # Set epsilon=0.0 for strictly lossless compilation
    max_operator_error=0.01,             # Optional deterministic analytical error ceiling
    enable_noise_mitigation=True,
    verify_digest=True,
)

print(client.get_metrics(result))
```

### 3. Quantinuum H2 (`quantinuum_h2`) & Helios (`quantinuum_helios`)

```python
from qiskit import QuantumCircuit
from pytket.extensions.qiskit import qiskit_to_tk
from rsp_client import RSPClient

client = RSPClient(
    endpoint_name="rosetta-precompiler-endpoint",
    region_name="us-west-1",
)

qc = QuantumCircuit(16)
qc.h(0)
for i in range(15):
    qc.cx(i, i + 1)

result = client.compile(
    target=qiskit_to_tk(qc),
    target_hardware="quantinuum_h2",       # Also supports "quantinuum_h1", "quantinuum_helios"
    epsilon=0.01,
    max_operator_error=0.01,
    verify_digest=True,
)

print(client.get_metrics(result, target=qc))
```

### 4. Long-Running Single Compiles (Streaming) & Enterprise Batch Transform

Most utility-scale workloads complete in under a few seconds on a standard Real-Time endpoint (e.g., 520Q Nighthawk r3 GHZ in ~990 ms; 500Q 2D Trotter in ~2.04 s). `rsp_client.py` automatically gzip-compresses payloads above 64 KB to stay well within SageMaker's 25 MB Real-Time limit.

#### Pay-As-You-Go: Real-Time Response Streaming (Up to 8 Minutes / 25 MB)
For exceptionally dense single-circuit compiles that exceed SageMaker's standard 60-second Real-Time timeout, pass `stream=True` to use SageMaker Real-Time response streaming (up to 8 minutes, no Batch Transform required):

```python
result = client.compile(
    target=dense_circuit,
    target_hardware="ibm_nighthawk_r3",
    routing_pass="single",
    epsilon=0.0,
    stream=True,
    verify_digest=True,
)
```

#### Annual / Enterprise License: SageMaker Batch Transform (Up to 100 MB / 60 Minutes)
*Available exclusively on Annual / Enterprise AWS Marketplace licenses.* For high-volume offline pipelines, payloads exceeding 25 MB, or jobs up to 60 minutes without maintaining a persistent endpoint, use `compile_batch()`:

```python
from rsp_client import RSPClient

client = RSPClient(region_name="us-west-1")  # No running endpoint required

result = client.compile_batch(
    target=large_circuit,
    model_name="rosetta-precompiler-v1",
    s3_input_uri="s3://my-quantum-bucket/in/",
    s3_output_uri="s3://my-quantum-bucket/out/",
    target_hardware="ibm_nighthawk_r3",
    instance_type="ml.c5.2xlarge",
    routing_pass="single",
    epsilon=0.0,
    verify_digest=True,
)
compiled_qc = client.deserialize_result(result)
```

### 5. L2 / L4 Configurable-Gamma Clifford Doping & Hardware Submission

```python
result = client.compile(
    target=qc,
    target_hardware="ibm_nighthawk_r2",
    routing_pass="doped_clifford",
    pec_samples=100,
    max_gamma=4.0,
    compact_ensemble=True,   # Transmits 1 skeleton + compact delta-patch manifest
)

# Hydrate all 100 Clifford kernels locally or submit directly with buyer credentials
kernels = client.deserialize_result(result, hydrate_ensemble=True)
# unbiased_expval = client.recombine_qpd_expectation(kernel_expvals, result)
```

---

## Updating Daily Hardware Calibration Data

Because AWS Marketplace SageMaker containers run with network isolation, Rosetta Precompiler ships with a baked-in `default_calibration.json` fallback and resolves **daily hardware calibration client-side** inside `rsp_client.py`—no container rebuild or redeployment required.

`DailyCalibrationCache` stores snapshots in memory and on disk at `~/.rsp_quantum/calibration_cache.json` for **24 hours** (`calibration_ttl_seconds=86400`), keyed by `(target_hardware, backend_name)`.

### Option 1: Automatic Live Extraction from Your Local Quantum Backend (Recommended)
Pass your authenticated Qiskit `BackendV2`/`BackendV1` (IBM Quantum) or PyTKET backend (Quantinuum QNexus) directly to `compile()` or `compile_and_run()`. Your hardware credentials stay strictly on the client; only the extracted calibration dictionary (`coupling_map`, `basis_gates`, `t1`, `t2`, `edge_errors`, or `zzphase_fidelity`) is sent to your private SageMaker endpoint:

```python
from qiskit_ibm_runtime import QiskitRuntimeService

service = QiskitRuntimeService()
backend = service.backend("ibm_nighthawk_r2")

# Extracts and caches calibration for 24 hours automatically
result = client.compile(
    target=qc,
    target_hardware="ibm_nighthawk_r2",
    backend=backend,
)

# Or run compile + local hardware submission in one call
run = client.compile_and_run(
    target=qc,
    target_hardware="ibm_nighthawk_r2",
    backend=backend,
    shots=4096,
)
```

### Option 2: Hosted Daily Calibration JSON Feed URL
Point `RSPClient` at an internal or S3-presigned JSON feed keyed by `target_hardware`. If the feed is temporarily unreachable, the SDK falls back gracefully to its stale local cache or the container's built-in default:

```python
client = RSPClient(
    endpoint_name="rosetta-precompiler-endpoint",
    region_name="us-west-1",
    calibration_url="[https://internal.example.com/quantum/daily_calibration.json](https://internal.example.com/quantum/daily_calibration.json)",
    calibration_ttl_seconds=86400,
)
```

### Option 3: On-Demand Cache Refresh & Invalidation
Force an immediate pull after a backend recalibration window or clear cached entries:

```python
# Refresh immediately for one target
client.refresh_calibration("ibm_nighthawk_r2", backend=backend)

# Or force refresh on a single compile() call
result = client.compile(
    target=qc,
    target_hardware="ibm_nighthawk_r2",
    backend=backend,
    force_refresh_calibration=True,
)

# Clear cache for one target (or pass None to clear all targets)
client.clear_calibration_cache("ibm_nighthawk_r2")
```

### Option 4: Explicit Per-Request `calibration` Override
Pass a custom dictionary on any `compile()` or `compile_batch()` call (highest priority; bypasses cache). Check `result["diagnostics"]["calibration_source"]` to confirm `"request"` was applied:

```python
# IBM Heavy-Hex or Nighthawk override (supports t1/t2 in seconds OR t1_us/t2_us in microseconds)
ibm_cal = {
    "t1_us": {"0": 185.0, "1": 210.0, "2": 175.0, "3": 190.0},
    "t2_us": {"0": 120.0, "1": 145.0, "2": 115.0, "3": 130.0},
    "edge_errors": {"0-1": 0.0021, "1-2": 0.0034},
}

# Quantinuum H1 / H2 / Helios override (provide zzphase_fidelity OR two_qubit_error_rate)
quantinuum_cal = {
    "zzphase_fidelity": 0.99921,
}
```

---

## Verified Utility-Scale Benchmarks

Benchmarked live against **Vanilla Qiskit Optimization Level 3**, a **Tuned Open-Source Stack** (multi-seed Best-of-3 SABRE on IBM; hand-tuned open-source TK2-Weyl pipeline on Quantinuum), and **PyTKET Standard** using isolated OS subprocesses on identical hardware coupling maps and native gate sets.

* **Isolated Telemetry:** Every engine runs in a fresh OS subprocess reporting pure compilation time and true per-process Linux `/proc/self/status` (`VmHWM`) peak RAM (keeping Nighthawk r2/r3 utility-scale workloads between **465 MB and 519 MB**).
* **Cryptographic Audit Trail:** All lossless outputs are hashed and archived with SHA-256 QPY/PyTKET receipts.

### Track 1A: Strictly Lossless Compilation (`epsilon=0.0`) — IBM Nighthawk r2 (`10×12`, 120Q, `{cz, rzz, rx, rz, sx, x}`)

| Workload | Rosetta `ibm_nighthawk_r2` (2Q / 2Q Depth) | Qiskit L3 (2Q / 2Q Depth) | Tuned OSS (2Q / 2Q Depth) | PyTKET Std (2Q / 2Q Depth) | Rosetta Time (`rzz`) | Qiskit / PyTKET Time | Formal / Exact Verification |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **7Q QFT** | 43 / **30** | 45 / 36 | **40** / 31 | 75 / 58 | 2.02 s (25) | 0.31 s / 2.03 s | Unitary `1.00000000` · 5-Probe Aer SV `1.0` (`2.7e-14` rad) |
| **12Q QAOA (p=2)** | **75 / 27** | **75 / 27** | **75 / 27** | 154 / 63 | 1.56 s (42) | 0.29 s / 2.58 s | 5-Probe Aer SV `1.00000000` (`1.4e-14` rad) |
| **16Q QFT** | **293 / 110** | 293 / 128 | 293 / 128 | 453 / 195 | 2.26 s (191) | 0.15 s / 0.81 s | 5-Probe Aer SV `1.00000000` (`1.4e-11` rad) |
| **20×20 QV** | **1,062 / 333** | 1,068 / 360 | 1,068 / 360 | 1,269 / 378 | 2.12 s (561) | 0.49 s / 5.78 s | 5-Probe Aer SV `1.00000000` (`4.7e-14` rad) |
| **40Q TFIM** | **195 / 10** | **195 / 10** | **195 / 10** | 390 / 20 | 1.84 s (195) | 0.22 s / 1.20 s | Zero-SWAP · QCEC Eq. (0.11 s) |
| **100Q QFT** *(300 s)* | **6,400** / 1,648 | 6,554 / **1,622** | 6,448 / 1,657 | 17,698 / 2,806 | **3.49 s** (2,674) | 2.53 s / 45.13 s | Lossless (`eps=0.0`) · SHA-256 `007a4c4151` |

### Track 1B: Strictly Lossless Compilation (`epsilon=0.0`) — Quantinuum System Model H2 (`56Q`, `{ZZPhase, PhasedX, Rz}`)

| Workload | Rosetta `quantinuum_h2` (ZZ / 2Q Depth) | Qiskit L3 (`rzz` / 2Q Depth) | Tuned OSS (ZZ / 2Q Depth) | PyTKET Std (ZZ / 2Q Depth) | Rosetta Time | Qiskit / PyTKET Time | Formal / Exact Verification |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **7Q QFT** | **21 / 11** | **21 / 11** | **21 / 11** | 42 / 22 | 1.45 s | 0.20 s / 0.77 s | 5-Probe Aer SV `1.00000000` (`8.8e-15` rad) |
| **12Q QAOA (p=2)** | **36 / 10** | **36 / 10** | **36 / 10** | 72 / 20 | 1.29 s | 0.32 s / 1.31 s | 5-Probe Aer SV `1.00000000` (`8.1e-15` rad) |
| **16Q QFT** | **120 / 29** | **120 / 29** | **120 / 29** | 240 / 58 | 2.75 s | 0.22 s / 4.47 s | 5-Probe Aer SV `1.00000000` (`5.3e-14` rad) |
| **40Q TFIM** | **195 / 10** | **195 / 10** | **195 / 10** | 390 / 20 | 4.37 s | 0.31 s / 9.08 s | Lossless (`full_peephole_tk2`) · SHA-256 `b6a9fbfa8b` |
| **56Q QFT** *(300 s)* | **1,717 / 259** | 874 / 109\* | 1,717 / 259 | 2,210 / 218 | **8.81 s** | 0.37 s / 56.71 s | Lossless (`utility_scale_fast_tk2`) · SHA-256 `c62ff55598` |

*\*Numerical Precision Disclosure: An exact 56Q QFT contains 1,540 controlled-phase gates. Qiskit's `rzz` synthesis silently truncates rotations with $k \ge 20$ ($\theta \le \pi / 2^{20}$), leaving $\sum_{k=1}^{19}(56 - k) = 874$ gates even at $\epsilon = 0.0$. Rosetta preserves full IEEE-754 precision while compiling 6.4× faster than PyTKET Std.*

### Tracks 2 & 3: Matched-Fidelity Approximate QFT & Stim-Verified GHZ (Nighthawk r2/r3 & Quantinuum H2)

| Track / Workload | Target | Rosetta (2Q / 2Q Depth) | Qiskit L3 (2Q / 2Q Depth) | Tuned OSS (2Q / 2Q Depth) | PyTKET Std (2Q / 2Q Depth) | Rosetta vs. QK / TK Time | Verification / Error Bound |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **T2: 100Q QFT** *($\epsilon=0.01$, unconstr.)* | `ibm_nighthawk_r2` | **1,965 / 993** | 2,639 / 1,131 | 2,639 / 1,131 | 2,946 / 1,235 | 1.65 s vs. 0.60 / 9.12 s | 4,521 compr.; $\Delta_{\text{op}} \le 3.657$ (QK deg=93) |
| **T2: 100Q QFT** *($\Delta_{\text{op}} \le 0.01$)* | `ibm_nighthawk_r2` | **4,697 / 1,405** | 5,030 / 1,600 | 4,916 / **1,324** | 6,676 / 1,972 | 3.09 s vs. 1.33 / 15.63 s | 3,760 compr.; $\Delta_{\text{op}} \le 0.0100$ (QK deg=85) |
| **T2: 56Q QFT** *($\epsilon=0.01$, unconstr.)* | `quantinuum_h2` | **315 / 109** | 364 / 109 | 364 / 109 | 728 / 218 | 2.55 s vs. 0.27 / 15.86 s | 1,225 compr.; $\Delta_{\text{op}} \le 0.589$ (BL deg=48) |
| **T2: 56Q QFT** *($\Delta_{\text{op}} \le 0.01$)* | `quantinuum_h2` | **584 / 109** | 637 / 109 | 637 / 109 | 1,274 / 218 | 3.88 s vs. 0.31 / 29.41 s | 956 compr.; $\Delta_{\text{op}} \le 0.0100$ (BL deg=42) |
| **T3: 56Q GHZ** *($\epsilon=0.0$)* | `quantinuum_h2` | **55 / 6** | 55 / 55 | — | 55 / 55 | 817 ms vs. 0.21 / 1.27 s | `STIM_EXACT_GHZ_VERIFIED (56Q)` |
| **T3: 120Q GHZ** *($\epsilon=0.0$)* | `ibm_nighthawk_r2` | **119 / 13** | TIMEOUT (>45 s) | — | 143 / 143 | **818 ms** vs. >45 / 0.78 s | `STIM_EXACT_GHZ_VERIFIED (120Q)` |
| **T3: 520Q GHZ** *($\epsilon=0.0$)* | `ibm_nighthawk_r3` | **519 / 41** | TIMEOUT (>45 s) | — | 780 / 565 | **990 ms** vs. >45 / 7.09 s | `STIM_EXACT_GHZ_VERIFIED (520Q)` |

### Track 4: Utility-Scale Non-GHZ & Dynamic QEC (`56Q–500Q`, Lossless `epsilon=0.0`)

| Workload (Cap) | Target | Rosetta (2Q / 2Q Depth) | Qiskit L3 (2Q / 2Q Depth) | PyTKET Std (2Q / 2Q Depth) | Rosetta Time | Qiskit / PyTKET Time | Peak RAM (R / QK / TK MB) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **120Q 2D Trotter** *(60 s)* | `ibm_nighthawk_r2` | **1,090 / 20** | **1,090 / 20** | 2,917 / 289 | **965 ms** | 0.34 s / 4.46 s | 480.1 / 361.2 / 386.8 |
| **120Q 3-Reg QAOA** *(60 s)* | `ibm_nighthawk_r2` | 2,352 / 269 | **2,242 / 249** | 3,699 / 487 | **8.31 s** | 21.56 s / 9.19 s | 492.1 / 367.9 / 388.7 |
| **500Q 2D Trotter** *(45 s)* | `ibm_nighthawk_r3` | **4,775 / 20** | **4,775 / 20** | TIMEOUT (>45 s) | **2.04 s** | 1.14 s / >45 s | 519.4 / 381.8 / — |
| **500Q Dynamic QEC** *(180 s)* | `ibm_nighthawk_r3` | **1,497 / 503** | **1,497 / 503** | CRASH\* | **3.11 s** | 0.63 s / Crash | 510.8 / 395.4 / — |
| **56Q Dynamic QEC** *(60 s)* | `quantinuum_h2` | **165 / 59** | **165 / 59** | **165 / 59** | **1.27 s** | 0.31 s / 4.64 s | 464.5 / 349.8 / 340.5 |

*\*PyTKET's `DefaultMappingPass` raises `RuntimeError: CommutableMeasuresPredicate` on mid-circuit measurement/reset cycles.*

### Track 5: Nighthawk r2 L2/L4 Clifford Doping Budget Scaling (`k ∈ {4, 8, 16, 32, 64}`)

| Non-Clifford ($k$) | Qiskit L3 MSE | Rosetta L1 MSE | Rosetta L2 (Doped \| $\gamma$ ($\gamma^2$) \| MSE) | Rosetta L3 MSE | L2 Compile Time |
| :---: | :---: | :---: | :--- | :---: | :---: |
| **4** | `2.93e-04` | `3.03e-04` | 4 / 4 \| $\gamma=2.65$ (7.0×) \| **`2.12e-05`** | `9.53e-03` | 967.7 ms |
| **8** | `1.28e-04` | `1.41e-04` | 4 / 8 \| $\gamma=3.51$ (12.3×) \| **`1.84e-06`** | `6.52e-03` | 874.1 ms |
| **16** | `1.94e-06` | `1.94e-06` | 4 / 16 \| $\gamma=2.18$ (4.7×) \| `5.10e-03` | `1.22e-04` | 756.8 ms |
| **32** | `4.44e-04` | `4.64e-04` | 4 / 32 \| $\gamma=3.35$ (11.2×) \| **`3.39e-04`** | `9.15e-03` | 1.35 s |
| **64** | `4.47e-04` | **`4.25e-04`** | 4 / 64 \| $\gamma=2.78$ (7.7×) \| `4.76e-04` | `9.59e-03` | 875.1 ms |

*(Note: Rosetta automatically strips continuous `rx` from the Nighthawk L2/L4 basis so all non-Clifford 1Q angles remain on virtual `rz` for exact quadrant-aware QPD decomposition. `L4` unified compiled in 904 ms at $k=16$ with $\gamma=2.48$, 6.1×, MSE `3.21e-04`.)*

---

## Three-Tier Formal Equivalence Verification Protocol

1. **Tier 1 ($\le 20$ Qubits — Exact Unitary & Multi-Probe Statevector):** Exact $2^n \times 2^n$ unitary overlap (`1.00000000` on 7Q QFT) and 5-probe Aer statevector checks confirming `min_fid = 1.00000000` and constant global phase drift $\le 1.4 \times 10^{-11}\text{ rad}$ across Nighthawk r2 and Quantinuum H2.
2. **Tier 2 ($56\text{–}1,000+$ Qubits — Formal Stabilizer Tableau via Stim):** $O(N)$ symplectic tableau verification confirming `56Q H2`, `120Q Nighthawk r2`, `520Q Nighthawk r3`, and `1,000Q` GHZ equivalence in milliseconds.
3. **Tier 3 ($15\text{–}100$ Qubits — MQT QCEC & Analytical Error Bounds):** Decision Diagram + ZX-calculus equivalence checking via MQT QCEC (`40Q TFIM` verified in `0.11 s`) paired with deterministic analytical operator-norm error bounds ($\Delta_{\text{op}} \le 0.0100$) on approximate runs.

---

## SageMaker Container Interface Reference

* **`GET /ping`**: Health check endpoint returning HTTP `200`.
* **`POST /invocations`**: Accepts JSON (plain or gzip-compressed with `CustomAttributes="encoding=gzip"`, plus optional `stream=true` for NDJSON response streaming up to 8 min) containing `qiskit_qpy`, `circuit_dict`, `state_vector`, or `sparse_state`, plus `target_hardware`, `routing_pass`, `k_cs`, `epsilon`, `max_operator_error`, `enable_noise_mitigation`, `pec_samples`, `max_gamma`, `max_doped_gates`, `compact_ensemble`, `enforce_hw_angle_floor`, and optional `calibration`. Returns compiled circuit payload, `diagnostics` (including `server_compile_ms`, `worker_peak_rss_mb`, `calibration_source`, `operator_error_bound`, `output_sha256`, `initial_layout`, and `final_layout`), and `metadata`.
