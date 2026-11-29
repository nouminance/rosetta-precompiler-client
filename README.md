# Rosetta Precompiler

**By RSP Quantum**

A hardware-aware quantum precompiler deployed privately inside your AWS account via **Amazon SageMaker AI (AWS Marketplace)**. Engineered for utility-scale compilation across planar superconducting (**IBM Heavy-Hex**), 4-connected square-lattice (**IBM Nighthawk r2 / r3**), and all-to-all trapped-ion (**Quantinuum H1, H2, and Helios**) architectures.

Rosetta Precompiler combines structure-aware algebraic pre-passes (logarithmic-depth GHZ synthesis, hardware-native spanning trees, and fidelity-budgeted **Rosetta Core Compression**) with native gate-set optimization (`{ecr, cz, rz, sx, x}` on IBM Heavy-Hex; `{cz, rzz, rx, rz, sx, x}` on IBM Nighthawk; `{ZZPhase, PhasedX, Rz}` via noise-aware TK2-Weyl decomposition on Quantinuum) and multi-tier error mitigation (Spacetime QEC and Configurable-Gamma Clifford Doping with compact delta-patch QPD serialization).

---

## Supported Hardware Profiles

| Target Key | Architecture | Qubits / Topology | Native Gate Set | Special Capabilities |
| :--- | :--- | :--- | :--- | :--- |
| **`ibm_heavy_hex`** | IBM Heavy-Hex | Dynamic Heavy-Hex lattice | `ecr`, `cz`, `rz`, `sx`, `x` | BFS spanning-tree GHZ, lookahead routing, L1–L4 mitigation |
| **`ibm_nighthawk_r2`** | IBM Nighthawk r2 | 120Q (`10×12` 4-connected grid) | `cz`, `rzz`, `rx`, `rz`, `sx`, `x` | Degree-4 crosstalk & edge-error-aware layout, fractional `rzz`/`rx` |
| **`ibm_nighthawk_r3`** | IBM Nighthawk r3 | 520Q (`20×26` 4-connected grid) | `cz`, `rzz`, `rx`, `rz`, `sx`, `x` | Utility-scale 4-connected square-lattice routing & QEC |
| **`quantinuum_h1`** | Quantinuum H1 | 20Q all-to-all (5 gate zones) | `ZZPhase`, `PhasedX`, `Rz` | Noise-aware TK2-Weyl optimization, log-depth GHZ |
| **`quantinuum_h2`** | Quantinuum H2 | 56Q all-to-all (4 gate zones) | `ZZPhase`, `PhasedX`, `Rz` | Noise-aware TK2-Weyl optimization, log-depth GHZ |
| **`quantinuum_helios`** | Quantinuum Helios | 98Q all-to-all (8 gate zones / 4 parallel 2Q) | `ZZPhase`, `PhasedX`, `Rz` | `0.99921` default 2Q fidelity, deterministic hardware angle-floor enforcement (`Rzz >= 1e-4 rad`, `Rxy >= 3e-4 rad`) |

*(Target aliases `"h1"`, `"h2"`, `"helios"`, and `"helios-1"` are also accepted.)*

---

## Core Architecture & Capabilities

### IBM Nighthawk Pipeline (`ibm_nighthawk_r2` & `ibm_nighthawk_r3`)
* **Native 4-Connected Square-Lattice Topology:** Compiles directly onto exact `10×12` (120Q) and `20×26` (520Q) 2D square grids (or a live buyer-supplied coupling map), with automatic square-grid scaling if circuits exceed chip dimensions.
* **Native Fractional Gate Support (`cz`, `rzz`, `rx`):** Preserves hardware-native fractional `rzz` and `rx` rotations for lower 2Q depth. During L2/L4 Clifford doping (`doped_clifford` / `doped_clifford_spacetime`), continuous `rx` is automatically excluded from the basis so all non-Clifford 1Q angles stay on virtual `rz` and are captured by the Clifford QPD orchestrator.
* **Degree-4 Noise Mitigation & QEC:** Replaces Heavy-Hex degree-3 junction heuristics with interior degree-4 hub crosstalk penalties (`SquareLatticeDenseTNPass`, `SquareLatticeNoiseLayoutPass` with per-edge error scoring via `edge_errors`), interior-hub patch locking (`SquareLatticeSpacetimeLayout`), and degree-3/4 neighbor ancilla scheduling (`SquareLatticeSyndromeScheduler`).

### Quantinuum Helios & H-Series Pipeline (`quantinuum_h1`, `quantinuum_h2`, `quantinuum_helios`)
* **Noise-Aware Native `{ZZPhase, PhasedX, Rz}` TK2-Weyl Optimization:** Eliminates the 2× `RZZ` gate inflation of standard CX-based compilation through native TK2-Weyl synthesis, commutation, and redundancy elimination calibrated to daily `zzphase_fidelity` (strictly locked to `1.0` on lossless `epsilon=0.0` runs unless overridden).
* **Helios 98Q Profile & Hardware Angle-Floor Enforcement:** Supports Quantinuum Helios (98 qubits, 8 gate zones / 4 parallel 2Q zones, `0.99921` default 2Q fidelity). Set `enforce_hw_angle_floor=True` to deterministically remove rotations below Helios control-system minimums (`Rzz < 1e-4 rad`, `Rxy < 3e-4 rad`) while folding their exact analytical operator-norm error bound (`hw_angle_floor_error_bound`) into `operator_error_bound`.
* **Verified Logarithmic-Depth GHZ Synthesis:** Synthesizes $N$-qubit GHZ circuits into a balanced binary tree with exact two-qubit depth $\lceil \log_2 N \rceil$ (`1,000Q GHZ` in **2Q depth 10**), guarded by equivalence checks.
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
   * `sagemaker:CreateTransformJob` & `sagemaker:DescribeTransformJob` (Batch Transform)
   * `s3:PutObject` & `s3:GetObject` on your input/output bucket (Batch Transform)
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
2. Attach `sagemaker:InvokeEndpoint` (and Batch Transform permissions if using `compile_batch()`) to your Braket notebook execution role.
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
    max_operator_error=0.5,              # Optional deterministic analytical error ceiling
    enable_noise_mitigation=True,
    verify_digest=True,
)

print(client.get_metrics(result))
```

### 3. Quantinuum Helios (`quantinuum_helios`) & H-Series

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
    target_hardware="quantinuum_helios",   # Also supports "quantinuum_h1", "quantinuum_h2"
    epsilon=0.01,
    enforce_hw_angle_floor=True,           # Enforce Helios Rzz >= 1e-4 rad, Rxy >= 3e-4 rad
    verify_digest=True,
)

print(client.get_metrics(result, target=qc))
```

### 4. Utility-Scale Batch Transform (`>25 MB` or `>60 s` Workloads)

Amazon SageMaker Real-Time endpoints enforce a 25 MB / 60 s cap (`rsp_client.py` automatically gzip-compresses payloads above 64 KB). For larger workloads (up to 100 MB / 60 min) without keeping a persistent endpoint running, use `compile_batch()`:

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

Benchmarked live against **Vanilla Qiskit Optimization Level 3**, a **Tuned Open-Source Stack** (multi-seed Best-of-3 SABRE on IBM Heavy-Hex; hand-tuned TK2-Weyl PyTKET pipeline on Quantinuum), and **PyTKET Standard** using isolated OS subprocesses on identical hardware coupling maps and native gate sets.

* **Telemetry Separation:** Rosetta Precompiler reports both pure **Server Compile Time** (`server_compile_ms`) inside the cloud worker and full **End-to-End Time** (`e2e_s`, including QPY/PyTKET serialization).
* **Peak RAM Measurement:** Baseline SDKs are measured per isolated subprocess via Linux `/proc/self/status` (`VmHWM`). Rosetta Precompiler reports the persistent cloud worker's cumulative high-water mark (`Worker HWM`, staying within **0.60–1.13 GB** across the entire 1,000-qubit suite).
* **Cryptographic Audit Trail:** 44 input/output QPY circuits and layout JSON receipts are hashed and indexed in `audit_artifacts/manifest_sha256.json`.

### Track 1: Strictly Lossless Compilation (`epsilon=0.0`) — IBM Heavy-Hex (`{ecr, cz, rz, sx, x}`)

| Workload | Rosetta `ibm_heavy_hex` (2Q / 2Q Depth) | Vanilla Qiskit L3 (2Q / 2Q Depth) | Tuned OSS Best-of-3 (2Q / 2Q Depth) | PyTKET Std (2Q / 2Q Depth) | Rosetta Server (E2E) | Qiskit / PyTKET Time | Formal / Exact Verification |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **7Q QFT** | 67 / 52 | **66 / 47** | **66 / 47** | 96 / 64 | **25.2 ms** (0.28 s) | 0.13 s / 1.15 s | Unitary `1.00000000` · QCEC Eq. · 5-Probe Aer |
| **12Q QAOA (p=2)** | 143 / 55 | 144 / **43** | **142** / 47 | 156 / 57 | **37.7 ms** (0.36 s) | 0.06 s / 2.85 s | `Statevec=1.0` · QCEC Eq. (8.64 s) |
| **16Q QFT** | **371 / 117** | 427 / 176 | 401 / 169 | 672 / 154 | **85.5 ms** (0.27 s) | 0.20 s / 0.21 s | 5-Probe Aer SV `1.00000000` (`7.1e-12` rad) |
| **20×20 QV** | **1,371 / 348** | 1,488 / 390 | 1,380 / 360 | 2,010 / 555 | **312.9 ms** (0.83 s) | 0.31 s / 1.53 s | 5-Probe Aer SV `1.00000000` (`1.3e-13` rad) |
| **40Q TFIM** | **390 / 20** | **390 / 20** | **390 / 20** | **390 / 20** | **90.5 ms** (0.41 s) | 0.14 s / 0.28 s | Zero-SWAP · QCEC Eq. (1.02 s) |
| **100Q QFT** *(300 s cap)* | **7,195** / 1,708 | 8,520 / 1,640 | 8,074 / **1,530** | 28,963 / 4,394 | **1.29 s** (2.04 s) | 2.15 s / 20.69 s | Lossless (`eps=0.0`, SHA-256 QPY receipt) |

### Track 2: Matched-Fidelity Approximate Track (`100Q QFT`, `epsilon=0.01`)

| Workload | Target | Rosetta `eps=0.01` (2Q / 2Q Depth) | Matched Qiskit L3 (2Q / 2Q Depth) | Matched PyTKET (2Q / 2Q Depth) | Rosetta Server (E2E) | Qiskit / PyTKET Time | Analytical Error Bound |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **100Q QFT** *(Approx)* | `ibm_heavy_hex` | 3,852 / 1,596 | **3,725 / 1,560** | 4,960 / 1,747 | **726 ms** (1.38 s) | 0.81 s / 3.16 s | 4,465 compressed; $\Delta_{\text{op}} \le 2.283$ |
| **100Q QFT** *(Approx)* | `quantinuum_h1` | **579 / 197** | **579 / 197** | 1,158 / 394 | 2.00 s (3.16 s) | 0.10 s / 28.05 s | 4,371 compressed; $\Delta_{\text{op}} \le 1.129$ |

### Track 3: Structured State Preparation (`1,000Q GHZ`, Lossless)

| Workload | Target | Rosetta (2Q / 2Q Depth) | Qiskit L3 (2Q / 2Q Depth) | PyTKET Std (2Q / 2Q Depth) | Rosetta Server (E2E) | Qiskit / PyTKET Time | Verification |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **1,000Q GHZ** | `ibm_heavy_hex` | **999 / 57** | TIMEOUT (>45 s) | 2,169 / 1,838 | **402 ms** (0.67 s) | >45 s / 18.07 s | `STIM_EXACT_GHZ_VERIFIED(1000Q)` |
| **1,000Q GHZ** | `quantinuum_h1` | **999 / 10** | 999 / 999 | 999 / 999 | 2.61 s (3.83 s) | 0.29 s / 31.06 s | `STIM_EXACT_GHZ_VERIFIED(1000Q)` |

### Track 4: Utility-Scale General Non-GHZ Workloads (`120Q–1,000Q`, IBM Heavy-Hex)

| Workload (Timeout Cap) | Rosetta `ibm_heavy_hex` (2Q / 2Q Depth) | Qiskit L3 (2Q / 2Q Depth) | PyTKET Std (2Q / 2Q Depth) | Rosetta Server (E2E) | Qiskit / PyTKET Time | Peak RAM (Rosetta Worker HWM / Qiskit / PyTKET) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **120Q 2D Trotter** *(60 s)* | **7,962 / 675** | 8,019 / 691 | 15,164 / 2,295 | **2.54 s** *(E2E)* | 2.91 s / 16.39 s | 1,129 MB / 363 MB / 307 MB |
| **120Q 3-Reg QAOA** *(60 s)* | 4,297 / 528 | **4,194 / 519** | 6,418 / 1,100 | **1.44 s** *(E2E)* | 1.49 s / 6.85 s | 1,129 MB / 330 MB / 293 MB |
| **500Q 2D Trotter** *(45 s)* | **51,886 / 2,973** | TIMEOUT (>45 s) | TIMEOUT (>45 s) | **24.22 s** (25.26 s) | >45 s / >45 s | 905 MB / — / — |
| **500Q 3-Reg QAOA** *(45 s)* | **30,847 / 1,447** | TIMEOUT (>45 s) | TIMEOUT (>45 s) | **23.98 s** (24.69 s) | >45 s / >45 s | 1,129 MB / — / — |
| **500Q Dynamic QEC** *(180 s)* | **9,007 / 6,352** | TIMEOUT (>180 s) | Crash | **76.05 s** (76.41 s) | >180 s / Crash | 319 MB *(client)* / — / — |
| **1,000Q 2D Trotter** *(300 s)* | **136,372** / 6,832 | 136,396 / **6,052** | TIMEOUT (>300 s) | **84.31 s** (86.38 s) | 151.32 s / >300 s | 1,129 MB / 663 MB / — |
| **1,000Q 3-Reg QAOA** *(300 s)* | 96,744 / 3,957 | **96,304 / 2,974** | TIMEOUT (>300 s) | **119.42 s** (120.80 s) | 246.01 s / >300 s | 1,129 MB / 537 MB / — |

### Track 5: L2/L4 Clifford Doping Budget Scaling (`k ∈ {4, 8, 16, 32, 64}`)

| Non-Clifford ($k$) | Unmitigated Qiskit L3 MSE | Rosetta L1 (`double`) MSE | Rosetta L2 (`doped_clifford`) Doped / $\gamma$ ($\gamma^2$) / MSE | Rosetta L3 (`spacetime_qec`) MSE | Rosetta L4 (`doped_clifford_spacetime`) Doped / $\gamma$ ($\gamma^2$) / MSE | L2 / L4 Compile Time |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **4** | `1.0e-06` | **`0.0e+00`** | 2 / 4 · $\gamma=2.0$ (4×) · **`0.0e+00`** | `2.8e-05` | 2 / 4 · $\gamma=2.0$ (4×) · `2.1e-05` | 10.67 s* / 38.1 ms |
| **8** | `4.0e-06` | `3.0e-06` | 4 / 8 · $\gamma=4.0$ (16×) · **`0.0e+00`** | `4.1e-05` | 4 / 8 · $\gamma=4.0$ (16×) · `2.1e-05` | 49.7 ms / 54.6 ms |
| **16** | `9.0e-06` | `1.4e-05` | 4 / 16 · $\gamma=4.0$ (16×) · **`2.0e-06`** | `6.3e-05` | 4 / 16 · $\gamma=4.0$ (16×) · `4.0e-05` | 24.3 ms / 19.0 ms |
| **32** | `3.8e-05` | `3.7e-05` | 4 / 32 · $\gamma=4.0$ (16×) · **`3.2e-05`** | `8.2e-05` | 4 / 32 · $\gamma=4.0$ (16×) · `5.5e-05` | 30.0 ms / 24.9 ms |
| **64** | `1.995e-03` | **`1.886e-03`** | 4 / 64 · $\gamma=4.0$ (16×) · `4.084e-02` | `1.518e-02` | 4 / 64 · $\gamma=4.0$ (16×) · `1.632e-02` | 57.0 ms / 62.6 ms |

---

## Three-Tier Formal Equivalence Verification Protocol

1. **Tier 1 ($\le 20$ Qubits — Exact Unitary & Multi-Probe Statevector):** Exact $2^n \times 2^n$ unitary overlap and 5-probe Aer statevector checks confirming `min_fid = 1.00000000` and constant global phase drift $\le 7.1 \times 10^{-12}\text{ rad}$.
2. **Tier 2 ($15\text{–}1,000+$ Qubits — Formal Stabilizer Tableau via Stim):** $O(N)$ symplectic tableau verification confirming `1,000Q GHZ` equivalence on IBM and Quantinuum in milliseconds.
3. **Tier 3 ($15\text{–}100$ Qubits — MQT QCEC & Analytical Error Bounds):** Decision Diagram + ZX-calculus equivalence checking via MQT QCEC paired with deterministic analytical operator-norm error bounds ($\Delta_{\text{op}}$) on approximate runs.

---

## SageMaker Container Interface Reference

* **`GET /ping`**: Health check endpoint returning HTTP `200`.
* **`POST /invocations`**: Accepts JSON (plain or gzip-compressed with `CustomAttributes="encoding=gzip"`) containing `qiskit_qpy`, `circuit_dict`, `state_vector`, or `sparse_state`, plus `target_hardware`, `routing_pass`, `k_cs`, `epsilon`, `max_operator_error`, `enable_noise_mitigation`, `pec_samples`, `max_gamma`, `max_doped_gates`, `compact_ensemble`, `enforce_hw_angle_floor`, and optional `calibration`. Returns compiled circuit payload, `diagnostics` (including `server_compile_ms`, `worker_peak_rss_mb`, `calibration_source`, `operator_error_bound`, `output_sha256`, `initial_layout`, and `final_layout`), and `metadata`.

## Roadmap
* **Published Nighthawk r2/r3 & Helios Benchmark Suite:** Full head-to-head 4-connected square-lattice (120Q/520Q) and Helios 98Q angle-floor benchmark tables archived in `audit_artifacts/`.
* **Neutral-Atom Zoned Architecture Target:** Native shuttling-aware compilation profile for neutral-atom QPU platforms.
