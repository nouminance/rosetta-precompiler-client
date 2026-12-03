"""
rsp_client.py
-------------
RSP Quantum — Rosetta Precompiler Python Client SDK (Amazon SageMaker AI Edition).

Supports:
- Pay-As-You-Go & Annual/Enterprise Real-Time Endpoints: Direct private invocation
  of an AWS Marketplace Amazon SageMaker AI Real-Time endpoint (standard <= 60 s,
  or streaming up to 8 min via `stream=True`, up to 25 MB with automatic gzip
  compression), plus optional legacy HTTP mode.
- Annual / Enterprise License Batch Transform: High-volume offline SageMaker Batch
  Transform via `compile_batch()` (up to 100 MB / 60 min inside the buyer's AWS
  account; requires an Annual / Enterprise AWS Marketplace license).
- Automatic 24-hour (or configurable TTL / on-demand) local caching of daily
  hardware calibration snapshots (coupling_map, t1, t2, basis_gates, edge_errors,
  and Quantinuum 2Q fidelity), isolated per (target_hardware, backend).
- IBM Heavy-Hex (ibm_heavy_hex), IBM Nighthawk (ibm_nighthawk_r2, ibm_nighthawk_r3),
  and Quantinuum H1 / H2 / Helios (quantinuum_h1, quantinuum_h2, quantinuum_helios).
- Standard Routing (single/double), Rosetta Core Compression with deterministic
  operator-norm error budgeting (max_operator_error), Spacetime QEC (L3),
  Configurable-Gamma Clifford Doping (L2) with compact delta-patch hydration, and
  Unified Clifford Doping Spacetime (L4).
- Direct client-side submission to Quantinuum, IBM Quantum, Amazon Braket, or
  Q-CTRL Fire Opal (both IBM Quantum Functions `q-ctrl/performance-management`
  and standalone `fireopal` SDK) using the buyer's own credentials.
"""
import base64
import codecs
import gzip
import hashlib
import io
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlparse

import numpy as np
import requests
from pytket.circuit import Circuit, OpType
from pytket.extensions.qiskit import tk_to_qiskit
from qiskit import ClassicalRegister, QuantumCircuit, qpy
from qiskit.circuit.controlflow import ControlFlowOp
from qiskit.circuit.library import IGate, RZGate, SGate, SdgGate, ZGate
from qiskit.quantum_info import (
    DensityMatrix,
    Statevector,
    partial_trace,
    state_fidelity,
)
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager


SAGEMAKER_REALTIME_SAFE_BYTES = 24 * 1024 * 1024  # Margin below AWS 25 MB hard cap
SAGEMAKER_GZIP_THRESHOLD_BYTES = 64 * 1024        # Auto-gzip payloads > 64 KB
SAGEMAKER_STREAM_READ_TIMEOUT_S = 500             # Covers AWS 8-min (480 s) stream window


class ComplexEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, complex):
            return [obj.real, obj.imag]
        if isinstance(obj, np.ndarray):
            return obj.tolist()
        return super().default(obj)


class DailyCalibrationCache:
    """
    Caches hardware calibration JSON on disk and in memory for 24 hours (default)
    so clients get daily calibration improvements without redeploying SageMaker.
    Cache entries are keyed by (target_hardware, backend_name) so switching
    target hardware or backends immediately triggers fresh extraction.
    """

    def __init__(
        self,
        calibration_url: Optional[str] = None,
        cache_path: Optional[Union[str, Path]] = None,
        ttl_seconds: int = 86400,
    ):
        self.calibration_url = calibration_url
        self.ttl_seconds = int(ttl_seconds)
        default_dir = Path.home() / ".rsp_quantum"
        self.cache_path = (
            Path(cache_path)
            if cache_path is not None
            else default_dir / "calibration_cache.json"
        )
        self._memory_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def _read_disk_cache(self) -> Dict[str, Any]:
        if not self.cache_path.exists():
            return {}
        try:
            with self.cache_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_disk_cache(self, store: Dict[str, Any]) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with self.cache_path.open("w", encoding="utf-8") as f:
                json.dump(store, f, indent=2)
        except Exception:
            pass

    def _get_cached(self, key: str) -> Optional[Dict[str, Any]]:
        now = time.time()
        if key in self._memory_cache:
            ts, payload = self._memory_cache[key]
            if (now - ts) < self.ttl_seconds:
                return payload

        store = self._read_disk_cache()
        entry = store.get(key)
        if (
            isinstance(entry, dict)
            and (now - float(entry.get("fetched_at", 0))) < self.ttl_seconds
        ):
            payload = entry.get("data")
            if isinstance(payload, dict):
                self._memory_cache[key] = (float(entry["fetched_at"]), payload)
                return payload
        return None

    def _put_cached(self, key: str, data: Dict[str, Any]) -> None:
        now = time.time()
        self._memory_cache[key] = (now, data)
        store = self._read_disk_cache()
        store[key] = {"fetched_at": now, "data": data}
        self._write_disk_cache(store)

    def invalidate(self, target_hardware: Optional[str] = None) -> None:
        """
        Clears cached calibration entries in memory and on disk.
        If target_hardware is provided, clears only entries for that target;
        otherwise clears all cached targets.
        """
        if target_hardware is None:
            self._memory_cache.clear()
            if self.cache_path.exists():
                self._write_disk_cache({})
            return

        prefix = f"{target_hardware}:"
        for key in list(self._memory_cache.keys()):
            if key.startswith(prefix):
                self._memory_cache.pop(key, None)

        store = self._read_disk_cache()
        if store:
            filtered = {k: v for k, v in store.items() if not k.startswith(prefix)}
            if len(filtered) != len(store):
                self._write_disk_cache(filtered)

    @staticmethod
    def extract_from_backend(backend: Any) -> Optional[Dict[str, Any]]:
        """
        Extracts daily calibration data from a buyer's local Qiskit BackendV2/V1
        or Quantinuum backend object so credentials remain strictly client-side.
        """
        cal: Dict[str, Any] = {}

        # 1. Coupling map (IBM Qiskit BackendV2 / BackendV1)
        try:
            cmap = getattr(backend, "coupling_map", None)
            if cmap is None and hasattr(backend, "configuration"):
                cfg = backend.configuration()
                cmap = getattr(cfg, "coupling_map", None)
            if cmap is not None:
                edges = cmap.get_edges() if hasattr(cmap, "get_edges") else cmap
                if edges:
                    cal["coupling_map"] = [[int(u), int(v)] for u, v in edges]
        except Exception:
            pass

        # 2. Native basis gates (captures Nighthawk cz/rzz/rx vs Heavy-Hex ecr/cz)
        try:
            op_names = getattr(backend, "operation_names", None)
            if not op_names and hasattr(backend, "configuration"):
                cfg = backend.configuration()
                op_names = getattr(cfg, "basis_gates", None)
            if op_names:
                cal["basis_gates"] = [str(g) for g in op_names]
        except Exception:
            pass

        # 3. T1 / T2 qubit coherence times in seconds & 2Q edge error rates (BackendV2 target)
        t1_map: Dict[str, float] = {}
        t2_map: Dict[str, float] = {}
        edge_errors: Dict[str, float] = {}
        try:
            target = getattr(backend, "target", None)
            q_props = (
                getattr(target, "qubit_properties", None)
                if target is not None
                else None
            )
            if q_props:
                for idx, qp in enumerate(q_props):
                    if qp is None:
                        continue
                    if getattr(qp, "t1", None) is not None:
                        t1_map[str(idx)] = float(qp.t1)
                    if getattr(qp, "t2", None) is not None:
                        t2_map[str(idx)] = float(qp.t2)

            if target is not None:
                for gate_name in ("cz", "ecr", "rzz", "cx"):
                    if gate_name in target:
                        gate_props = target[gate_name]
                        if isinstance(gate_props, dict):
                            for qargs, iprop in gate_props.items():
                                if (
                                    isinstance(qargs, tuple)
                                    and len(qargs) == 2
                                    and iprop is not None
                                    and getattr(iprop, "error", None) is not None
                                ):
                                    edge_key = f"{int(qargs[0])}-{int(qargs[1])}"
                                    err = float(iprop.error)
                                    if (
                                        edge_key not in edge_errors
                                        or err < edge_errors[edge_key]
                                    ):
                                        edge_errors[edge_key] = err
        except Exception:
            pass

        # Fallback: Qiskit BackendV1 properties()
        if not t1_map and hasattr(backend, "properties"):
            try:
                props = backend.properties()
                if props is not None and hasattr(props, "qubits"):
                    for idx in range(len(props.qubits)):
                        try:
                            t1_val = props.t1(idx)
                            if t1_val is not None:
                                t1_map[str(idx)] = float(t1_val)
                        except Exception:
                            pass
                        try:
                            t2_val = props.t2(idx)
                            if t2_val is not None:
                                t2_map[str(idx)] = float(t2_val)
                        except Exception:
                            pass
            except Exception:
                pass

        if t1_map:
            cal["t1"] = t1_map
        if t2_map:
            cal["t2"] = t2_map
        if edge_errors:
            cal["edge_errors"] = edge_errors

        # 4. Quantinuum 2Q gate fidelity (if exposed by backend/device properties)
        try:
            if hasattr(backend, "backend_info") and backend.backend_info is not None:
                misc = getattr(backend.backend_info, "misc", None) or {}
                if "two_qubit_error_rate" in misc:
                    cal["two_qubit_error_rate"] = float(misc["two_qubit_error_rate"])
                elif "zzphase_fidelity" in misc:
                    cal["zzphase_fidelity"] = float(misc["zzphase_fidelity"])
        except Exception:
            pass

        return cal if cal else None

    def get(
        self,
        target_hardware: str,
        backend: Optional[Any] = None,
        force_refresh: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Resolves calibration data (cached 24h by default) from either a provided
        backend or the configured daily calibration URL. Returns None gracefully
        if unavailable so the SageMaker container uses its baked-in default.
        """
        backend_name = getattr(backend, "name", None)
        if callable(backend_name):
            backend_name = backend_name()
        cache_key = f"{target_hardware}:{backend_name or 'default'}"

        if not force_refresh:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached

        # Priority 1: Live extraction from buyer's local hardware backend
        if backend is not None:
            extracted = self.extract_from_backend(backend)
            if extracted:
                self._put_cached(cache_key, extracted)
                return extracted

        # Priority 2: Daily calibration JSON feed URL
        if self.calibration_url:
            try:
                resp = requests.get(self.calibration_url, timeout=10)
                if resp.status_code == 200:
                    feed = resp.json()
                    if isinstance(feed, dict):
                        selected = (
                            feed.get(target_hardware)
                            if isinstance(feed.get(target_hardware), dict)
                            else feed
                        )
                        self._put_cached(cache_key, selected)
                        return selected
            except Exception:
                store = self._read_disk_cache()
                stale = store.get(cache_key, {}).get("data")
                if isinstance(stale, dict):
                    return stale

        return None


class VirtualSwapOptimizer:
    @staticmethod
    def strip_terminal_swaps(qc: QuantumCircuit) -> Tuple[QuantumCircuit, List[int]]:
        virtual_mapping = list(range(qc.num_qubits))
        new_data, touched_qubits = [], set()
        for inst in reversed(qc.data):
            op = inst.operation
            if isinstance(op, ControlFlowOp):
                new_data.append(inst)
                for q in inst.qubits:
                    touched_qubits.add(qc.find_bit(q).index)
                continue
            qargs = [qc.find_bit(q).index for q in inst.qubits]
            if op.name == "swap" and not any(q in touched_qubits for q in qargs):
                virtual_mapping[qargs[0]], virtual_mapping[qargs[1]] = (
                    virtual_mapping[qargs[1]],
                    virtual_mapping[qargs[0]],
                )
            else:
                if op.name not in ["measure", "barrier"]:
                    for q in qargs:
                        touched_qubits.add(q)
                new_data.append(inst)

        optimized_qc = qc.copy_empty_like()
        optimized_qc.name = f"{qc.name}_virtualized" if qc.name else "virtualized_circ"

        for inst in reversed(new_data):
            m_q = [optimized_qc.qubits[qc.find_bit(q).index] for q in inst.qubits]
            m_c = [optimized_qc.clbits[qc.find_bit(c).index] for c in inst.clbits]
            optimized_qc.append(inst.operation, m_q, m_c)

        return optimized_qc, virtual_mapping


class RSPDataEncoder:
    def __init__(self, client: "RSPClient"):
        self.client = client

    def auto_encode(
        self,
        data: Union[np.ndarray, List, Dict],
        target_hardware: str = "ibm_heavy_hex",
        k_cs: int = 15,
        epsilon: float = 0.01,
        base_pass: str = "double",
        routing_pass: str = "double",
        enable_noise_mitigation: bool = True,
        pec_samples: int = 100,
        max_operator_error: Optional[float] = None,
        max_gamma: Optional[float] = None,
        max_doped_gates: Optional[int] = None,
        compact_ensemble: bool = True,
        enforce_hw_angle_floor: bool = False,
        calibration: Optional[Dict[str, Any]] = None,
        backend: Optional[Any] = None,
        force_refresh_calibration: bool = False,
        verify_digest: bool = False,
        stream: bool = False,
    ) -> Dict[str, Any]:
        if isinstance(data, list):
            data = np.array(data)
        if isinstance(data, np.ndarray):
            data = data.flatten()
            norm = np.linalg.norm(data)
            if norm == 0:
                raise ValueError("Cannot encode a zero-state.")
            sparse_coords = {
                int(i): complex(val)
                for i, val in enumerate(data / norm)
                if not np.isclose(val, 0.0, atol=1e-8)
            }
            return self.client.compile(
                target={"sparse_dict": sparse_coords},
                target_hardware=target_hardware,
                k_cs=k_cs,
                epsilon=epsilon,
                base_pass=base_pass,
                routing_pass=routing_pass,
                enable_noise_mitigation=enable_noise_mitigation,
                pec_samples=pec_samples,
                max_operator_error=max_operator_error,
                max_gamma=max_gamma,
                max_doped_gates=max_doped_gates,
                compact_ensemble=compact_ensemble,
                enforce_hw_angle_floor=enforce_hw_angle_floor,
                calibration=calibration,
                backend=backend,
                force_refresh_calibration=force_refresh_calibration,
                verify_digest=verify_digest,
                stream=stream,
            )
        elif isinstance(data, dict):
            norm = np.sqrt(sum(abs(v) ** 2 for v in data.values()))
            if norm == 0:
                raise ValueError("Cannot encode a zero-state.")
            normalized_state = {
                int(k): complex(v) / norm
                for k, v in data.items()
                if not np.isclose(v, 0.0, atol=1e-8)
            }
            return self.client.compile(
                target={"sparse_dict": normalized_state},
                target_hardware=target_hardware,
                k_cs=k_cs,
                epsilon=epsilon,
                base_pass=base_pass,
                routing_pass=routing_pass,
                enable_noise_mitigation=enable_noise_mitigation,
                pec_samples=pec_samples,
                max_operator_error=max_operator_error,
                max_gamma=max_gamma,
                max_doped_gates=max_doped_gates,
                compact_ensemble=compact_ensemble,
                enforce_hw_angle_floor=enforce_hw_angle_floor,
                calibration=calibration,
                backend=backend,
                force_refresh_calibration=force_refresh_calibration,
                verify_digest=verify_digest,
                stream=stream,
            )
        raise ValueError("Unsupported data type.")


class ISAComplianceWrapper:
    @staticmethod
    def apply_final_isa(
        circuit: QuantumCircuit,
        backend,
        optimization_level: int = 1,
        append_measurements: bool = True,
        scope_to_active_qubits: bool = True,
        preserve_spacetime_lock: bool = False,
        fallback_layout: Optional[Dict[str, int]] = None,
    ) -> QuantumCircuit:
        original_layout = getattr(circuit, "_layout", None) or getattr(
            circuit, "layout", None
        )
        is_mock_backend = not hasattr(backend, "target")

        if is_mock_backend:
            isa_circuit = circuit.copy()
            isa_circuit._layout = original_layout
        else:
            if preserve_spacetime_lock:
                initial_layout_list = None
                if fallback_layout:
                    try:
                        max_logical = max(int(k) for k in fallback_layout.keys())
                        initial_layout_list = [i for i in range(max_logical + 1)]
                        for log, phys in fallback_layout.items():
                            initial_layout_list[int(log)] = int(phys)
                    except Exception:
                        initial_layout_list = None

                isa_circuit = generate_preset_pass_manager(
                    backend=backend,
                    optimization_level=0,
                    layout_method="trivial" if not initial_layout_list else "default",
                    routing_method="none",
                    initial_layout=initial_layout_list,
                ).run(circuit)
                isa_circuit._layout = original_layout
            else:
                isa_circuit = generate_preset_pass_manager(
                    backend=backend,
                    optimization_level=optimization_level,
                ).run(circuit)

        if fallback_layout:
            isa_circuit._rsp_final_layout = {
                int(k): int(v) for k, v in fallback_layout.items()
            }

        if not append_measurements:
            return isa_circuit

        scoped_circuit = isa_circuit.copy()
        has_logical_meas = any(
            inst.operation.name == "measure"
            and not any(
                reg.name.startswith("syndrome")
                for reg, _ in scoped_circuit.find_bit(inst.clbits[0]).registers
            )
            for inst in scoped_circuit.data
        )

        if not has_logical_meas:
            if scope_to_active_qubits and fallback_layout:
                n_logical = len(fallback_layout)
                final_creg = ClassicalRegister(n_logical, name="final_meas")
                scoped_circuit.add_register(final_creg)

                active_mapping = []
                for l_idx in range(n_logical):
                    p_idx = int(
                        fallback_layout.get(
                            str(l_idx), fallback_layout.get(l_idx, l_idx)
                        )
                    )
                    scoped_circuit.measure(
                        scoped_circuit.qubits[p_idx], final_creg[l_idx]
                    )
                    active_mapping.append(p_idx)
                scoped_circuit._active_mapping = active_mapping

            elif scope_to_active_qubits:
                active_qubits = set()
                for instruction in scoped_circuit.data:
                    if instruction.operation.name not in [
                        "measure",
                        "barrier",
                        "delay",
                        "reset",
                        "id",
                    ]:
                        for q in instruction.qubits:
                            active_qubits.add(scoped_circuit.find_bit(q).index)
                sorted_active = (
                    sorted(list(active_qubits))
                    if active_qubits
                    else list(range(scoped_circuit.num_qubits))
                )

                final_creg = ClassicalRegister(len(sorted_active), name="final_meas")
                scoped_circuit.add_register(final_creg)
                for clbit_idx, q_idx in enumerate(sorted_active):
                    scoped_circuit.measure(
                        scoped_circuit.qubits[q_idx], final_creg[clbit_idx]
                    )
                scoped_circuit._active_mapping = sorted_active
            else:
                scoped_circuit.measure_all()

        if fallback_layout:
            scoped_circuit._rsp_final_layout = {
                int(k): int(v) for k, v in fallback_layout.items()
            }

        return scoped_circuit


class RSPClient:
    """
    Client SDK for RSP Quantum — Rosetta Precompiler.

    Pay-As-You-Go & Annual/Enterprise Real-Time Mode (Amazon SageMaker AI):
        client = RSPClient(endpoint_name="my-rsp-precompiler-endpoint", region_name="us-west-1")
        # Standard compile (<= 60 s):
        res = client.compile(qc, target_hardware="ibm_nighthawk_r2")
        # Long-running single-circuit compile (up to 8 min, <= 25 MB, no Batch Transform required):
        res = client.compile(qc, target_hardware="ibm_nighthawk_r3", stream=True)

    Annual / Enterprise Batch-only Mode (SageMaker Batch Transform, up to 100 MB / 60 min):
        client = RSPClient(region_name="us-west-1")
        result = client.compile_batch(circuit, model_name="my-rosetta-model", ...)

    Legacy HTTP Mode:
        client = RSPClient(api_key="...", base_url="https://...")
    """

    def __init__(
        self,
        endpoint_name: Optional[str] = None,
        region_name: str = "us-west-1",
        aws_profile: Optional[str] = None,
        sagemaker_client: Optional[Any] = None,
        calibration_url: Optional[str] = None,
        calibration_cache_path: Optional[Union[str, Path]] = None,
        calibration_ttl_seconds: int = 86400,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.endpoint_name = endpoint_name or os.getenv("RSP_SAGEMAKER_ENDPOINT")
        self.region_name = region_name
        self.aws_profile = aws_profile
        self.base_url = base_url
        self.headers = {"Content-Type": "application/json"}
        if api_key:
            self.headers["x-api-key"] = api_key

        self._sm_runtime = sagemaker_client
        if self.endpoint_name:
            self.transport = "sagemaker"
            if self._sm_runtime is None:
                self._sm_runtime = self._boto3_client("sagemaker-runtime")
        elif self.base_url:
            self.transport = "http"
        else:
            # Allow Annual/Enterprise batch-only initialization (compile_batch creates its own AWS clients)
            self.transport = "sagemaker_batch_only"

        self.calibration_cache = DailyCalibrationCache(
            calibration_url=calibration_url,
            cache_path=calibration_cache_path,
            ttl_seconds=calibration_ttl_seconds,
        )
        self.encoder = RSPDataEncoder(self)

    def refresh_calibration(
        self,
        target_hardware: str,
        backend: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Immediately refreshes and caches T1/T2, coupling map, basis gates, and
        error rates from the supplied backend or calibration_url.
        """
        return self.calibration_cache.get(
            target_hardware=target_hardware,
            backend=backend,
            force_refresh=True,
        )

    def clear_calibration_cache(
        self, target_hardware: Optional[str] = None
    ) -> None:
        """
        Clears locally cached calibration snapshots for one target_hardware
        profile or for all cached targets if target_hardware is None.
        """
        self.calibration_cache.invalidate(target_hardware=target_hardware)

    def _boto3_client(self, service_name: str) -> Any:
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise ImportError(
                "boto3 is required for Amazon SageMaker AI endpoints and Batch Transform. "
                "Install it with: pip install boto3"
            ) from exc

        session = boto3.Session(
            profile_name=self.aws_profile,
            region_name=self.region_name,
        )
        if service_name == "sagemaker-runtime":
            # 500 s read timeout supports SageMaker Real-Time streaming (up to 8 min)
            # without botocore timing out locally at 60 s or duplicate-retrying long runs.
            cfg = Config(
                read_timeout=SAGEMAKER_STREAM_READ_TIMEOUT_S,
                connect_timeout=15,
                retries={"max_attempts": 1},
            )
            return session.client(service_name, config=cfg)

        return session.client(service_name)

    @staticmethod
    def _deserialize_qpy(b64_qpy: str) -> List[QuantumCircuit]:
        return list(qpy.load(io.BytesIO(base64.b64decode(b64_qpy))))

    @staticmethod
    def _hydrate_qpd_ensemble(
        base_circuit: QuantumCircuit, manifest: Dict[str, Any]
    ) -> List[QuantumCircuit]:
        """
        Reconstructs the full L2/L4 Clifford-doped circuit ensemble locally from
        a single ISA-routed base skeleton and compact delta-patch manifest.
        """
        use_isa = bool(manifest.get("use_isa_gates", True))
        basis = (
            [None, RZGate(np.pi / 2.0), RZGate(np.pi), RZGate(-np.pi / 2.0)]
            if use_isa
            else [IGate(), SGate(), ZGate(), SdgGate()]
        )
        site_indices = manifest.get("patch_site_indices", [])
        site_pos = {int(op_idx): col for col, op_idx in enumerate(site_indices)}
        base_layout = getattr(base_circuit, "_layout", None)

        ensemble: List[QuantumCircuit] = []
        for kernel_row in manifest.get("kernel_ops", []):
            qc = base_circuit.copy_empty_like()
            for inst_idx, inst in enumerate(base_circuit.data):
                mq = [qc.qubits[base_circuit.find_bit(q).index] for q in inst.qubits]
                mc = [qc.clbits[base_circuit.find_bit(c).index] for c in inst.clbits]
                if inst_idx in site_pos:
                    gate = basis[int(kernel_row[site_pos[inst_idx]])]
                    if gate is not None:
                        qc.append(gate, mq)
                else:
                    qc.append(inst.operation, mq, mc)
            if base_layout is not None:
                qc._layout = base_layout
            ensemble.append(qc)
        return ensemble

    @classmethod
    def deserialize_result(
        cls,
        compile_result: Dict[str, Any],
        hydrate_ensemble: bool = True,
    ) -> Union[Circuit, QuantumCircuit, List[QuantumCircuit]]:
        """
        Converts a compile() or compile_batch() response back into a native PyTKET
        Circuit (Quantinuum) or Qiskit QuantumCircuit / hydrated ensemble list (IBM).
        """
        if "optimized_circuit_dict" in compile_result:
            return Circuit.from_dict(compile_result["optimized_circuit_dict"])
        if "optimized_qiskit_qpy" in compile_result:
            circuits = cls._deserialize_qpy(compile_result["optimized_qiskit_qpy"])
            manifest = (compile_result.get("metadata") or {}).get("qpd_patch_manifest")
            if hydrate_ensemble and manifest and len(circuits) == 1:
                return cls._hydrate_qpd_ensemble(circuits[0], manifest)
            return circuits[0] if len(circuits) == 1 else circuits
        raise ValueError(
            "compile_result missing optimized_circuit_dict or optimized_qiskit_qpy."
        )

    @staticmethod
    def _compact_to_active_qubits(
        circuit: QuantumCircuit,
        final_layout: Optional[Dict[Any, Any]] = None,
    ) -> QuantumCircuit:
        """
        Strips unused idle physical qubits from a device-width compiled circuit
        (e.g., 120Q/520Q Nighthawk) so third-party error-suppression tools like
        Q-CTRL Fire Opal receive a compact, logical-width QuantumCircuit.
        """
        active_phys = set()
        if final_layout:
            for v in final_layout.values():
                if int(v) < circuit.num_qubits:
                    active_phys.add(int(v))
        for inst in circuit.data:
            if inst.operation.name not in ("barrier", "delay", "id"):
                for q in inst.qubits:
                    active_phys.add(circuit.find_bit(q).index)

        if not active_phys or len(active_phys) == circuit.num_qubits:
            return circuit.copy()

        sorted_phys = sorted(active_phys)
        phys_to_new = {p: i for i, p in enumerate(sorted_phys)}
        compact = QuantumCircuit(len(sorted_phys), circuit.num_clbits)
        compact.name = circuit.name
        for inst in circuit.data:
            if inst.operation.name in ("barrier", "delay"):
                continue
            q_idxs = [circuit.find_bit(q).index for q in inst.qubits]
            if not all(q in phys_to_new for q in q_idxs):
                continue
            mq = [compact.qubits[phys_to_new[q]] for q in q_idxs]
            mc = [compact.clbits[circuit.find_bit(c).index] for c in inst.clbits]
            compact.append(inst.operation, mq, mc)
        return compact

    @classmethod
    def to_qasm2(
        cls,
        compile_result: Dict[str, Any],
        compact_active_qubits: bool = True,
        append_measurements: bool = True,
        hydrate_ensemble: bool = True,
    ) -> Union[str, List[str]]:
        """
        Exports a compile() / compile_batch() result to OpenQASM 2.0 string(s)
        compatible with Q-CTRL Fire Opal (`fireopal.execute` / `fireopal.validate`)
        and other OpenQASM-native execution engines.
        """
        from qiskit import qasm2

        compiled_obj = cls.deserialize_result(
            compile_result, hydrate_ensemble=hydrate_ensemble
        )
        diagnostics = compile_result.get("diagnostics") or {}
        final_layout = diagnostics.get("final_layout")

        if isinstance(compiled_obj, Circuit):
            tk_copy = compiled_obj.copy()
            tk_copy.replace_implicit_wire_swaps()
            circuits = [tk_to_qiskit(tk_copy)]
            was_list = False
        elif isinstance(compiled_obj, list):
            circuits = list(compiled_obj)
            was_list = True
        else:
            circuits = [compiled_obj]
            was_list = False

        qasm_strings: List[str] = []
        for circ in circuits:
            qc = (
                cls._compact_to_active_qubits(circ, final_layout=final_layout)
                if compact_active_qubits
                else circ.copy()
            )
            if append_measurements and not any(
                inst.operation.name == "measure" for inst in qc.data
            ):
                qc.measure_all()
            qasm_strings.append(qasm2.dumps(qc))

        return qasm_strings if was_list else qasm_strings[0]

    @classmethod
    def estimate_fire_opal_function_size(
        cls,
        circuits: List[QuantumCircuit],
    ) -> str:
        """
        Computes the required Q-CTRL Performance Management `function_size`
        ("S", "M", or "L") from active qubit count and 2Q gate depth:
          - "S": <= 40 active qubits and <= 40 two-qubit depth
          - "M": <= 100 active qubits and <= 100 two-qubit depth
          - "L": > 100 active qubits or > 100 two-qubit depth
        """
        max_active = 0
        max_d2q = 0
        for qc in circuits:
            active_qs = {
                qc.find_bit(q).index
                for inst in qc.data
                if inst.operation.name not in ("barrier", "delay", "id")
                for q in inst.qubits
            }
            max_active = max(max_active, len(active_qs) or qc.num_qubits)
            max_d2q = max(max_d2q, cls._two_qubit_depth(qc))

        if max_active > 100 or max_d2q > 100:
            return "L"
        if max_active > 40 or max_d2q > 40:
            return "M"
        return "S"

    def submit_to_fire_opal(
        self,
        compile_result: Dict[str, Any],
        mode: str = "qiskit_function",
        backend_name: Optional[str] = None,
        shots: int = 2048,
        # --- IBM Quantum Functions (`q-ctrl/performance-management`) options ---
        primitive: str = "sampler",
        observables: Optional[Any] = None,
        instance: Optional[str] = None,
        function_size: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
        perf_mgmt_function: Optional[Any] = None,
        # --- Standalone `fire-opal` SDK options ---
        credentials: Optional[Any] = None,
        validate_circuits: bool = True,
        # --- Shared preprocessing options ---
        compact_active_qubits: bool = True,
        append_measurements: bool = True,
    ) -> Dict[str, Any]:
        """
        Submits Rosetta-precompiled circuit(s) to Q-CTRL Fire Opal for automated
        runtime error suppression (dynamical decoupling, readout mitigation, and
        layout/pulse optimization).

        Modes:
          1. `mode="qiskit_function"` (Recommended for IBM Quantum / Nighthawk):
             Submits via Q-CTRL's `q-ctrl/performance-management` Qiskit Function
             using `qiskit-ibm-catalog` (supports `primitive="sampler"` and
             `primitive="estimator"`).
          2. `mode="fireopal_sdk"`:
             Exports OpenQASM 2.0 and submits via the standalone `fire-opal`
             Python package (`fireopal.validate` + `fireopal.execute`).
        """
        compiled_obj = self.deserialize_result(compile_result, hydrate_ensemble=True)
        diagnostics = compile_result.get("diagnostics") or {}
        metadata = compile_result.get("metadata") or {}
        final_layout = diagnostics.get("final_layout")

        if isinstance(compiled_obj, Circuit):
            tk_copy = compiled_obj.copy()
            tk_copy.replace_implicit_wire_swaps()
            raw_circuits = [tk_to_qiskit(tk_copy)]
        elif isinstance(compiled_obj, list):
            raw_circuits = list(compiled_obj)
        else:
            raw_circuits = [compiled_obj]

        prepared_circuits: List[QuantumCircuit] = []
        for circ in raw_circuits:
            qc = (
                self._compact_to_active_qubits(circ, final_layout=final_layout)
                if compact_active_qubits
                else circ.copy()
            )
            if (
                primitive.lower() == "sampler"
                and append_measurements
                and not any(inst.operation.name == "measure" for inst in qc.data)
            ):
                qc.measure_all()
            prepared_circuits.append(qc)

        # --- Mode 1: IBM Quantum Functions (`q-ctrl/performance-management`) ---
        if mode == "qiskit_function":
            if backend_name is None:
                raise ValueError(
                    "backend_name (e.g., 'ibm_phoenix', 'ibm_miami', 'ibm_fez') "
                    "is required for Q-CTRL Performance Management."
                )

            perf_mgmt = perf_mgmt_function
            if perf_mgmt is None:
                try:
                    from qiskit_ibm_catalog import QiskitFunctionsCatalog
                except ImportError as exc:
                    raise ImportError(
                        "Install qiskit-ibm-catalog to use Q-CTRL Performance Management: "
                        "pip install qiskit-ibm-catalog"
                    ) from exc
                catalog = QiskitFunctionsCatalog()
                perf_mgmt = catalog.load("q-ctrl/performance-management")

            prim = primitive.lower().strip()
            if prim == "estimator":
                if observables is None:
                    raise ValueError(
                        "observables must be provided when primitive='estimator'."
                    )
                if isinstance(observables, list) and len(observables) == len(prepared_circuits):
                    pubs = [(qc, obs) for qc, obs in zip(prepared_circuits, observables)]
                else:
                    pubs = [(qc, observables) for qc in prepared_circuits]
            elif prim == "sampler":
                pubs = [(qc,) for qc in prepared_circuits]
            else:
                raise ValueError("primitive must be 'sampler' or 'estimator'.")

            resolved_size = function_size or self.estimate_fire_opal_function_size(
                prepared_circuits
            )
            run_options = dict(options or {})
            if prim == "sampler" and "default_shots" not in run_options:
                run_options["default_shots"] = int(shots)

            run_kwargs: Dict[str, Any] = {
                "primitive": prim,
                "pubs": pubs,
                "backend_name": backend_name,
                "function_size": resolved_size,
                "options": run_options,
            }
            if instance is not None:
                run_kwargs["instance"] = instance

            job = perf_mgmt.run(**run_kwargs)
            return {
                "provider": "qctrl_fire_opal_qiskit_function",
                "primitive": prim,
                "backend_name": backend_name,
                "function_size": resolved_size,
                "job": job,
                "circuits": prepared_circuits,
                "circuit_signs": metadata.get("circuit_signs", [1]),
                "gamma": metadata.get("gamma", 1.0),
            }

        # --- Mode 2: Standalone `fire-opal` Python SDK ---
        if mode == "fireopal_sdk":
            if credentials is None or backend_name is None:
                raise ValueError(
                    "Both credentials (from fireopal.credentials.make_credentials_for_*) "
                    "and backend_name are required for mode='fireopal_sdk'."
                )
            try:
                import fireopal as fo
            except ImportError as exc:
                raise ImportError(
                    "Install fire-opal to use standalone Fire Opal submission: "
                    "pip install fire-opal"
                ) from exc

            from qiskit import qasm2

            qasm_list = [qasm2.dumps(qc) for qc in prepared_circuits]
            validation_result = None
            if validate_circuits:
                validation_result = fo.validate(
                    circuits=qasm_list,
                    credentials=credentials,
                    backend_name=backend_name,
                )
                if validation_result.get("results"):
                    raise ValueError(
                        f"Fire Opal circuit validation reported issues: {validation_result}"
                    )

            job = fo.execute(
                circuits=qasm_list,
                shot_count=int(shots),
                credentials=credentials,
                backend_name=backend_name,
            )
            return {
                "provider": "qctrl_fire_opal_sdk",
                "backend_name": backend_name,
                "job": job,
                "validation": validation_result,
                "qasm_circuits": qasm_list,
                "circuit_signs": metadata.get("circuit_signs", [1]),
                "gamma": metadata.get("gamma", 1.0),
            }

        raise ValueError(
            f"Unsupported Fire Opal mode '{mode}'. Use 'qiskit_function' or 'fireopal_sdk'."
        )

    @staticmethod
    def recombine_qpd_expectation(
        kernel_expvals: List[float], compile_result: Dict[str, Any]
    ) -> float:
        """
        Computes the unbiased L2/L4 quasi-probability expectation estimate:
            E[O] = gamma * mean_i(sign_i * expval_i).
        """
        metadata = compile_result.get("metadata") or {}
        signs = metadata.get("circuit_signs") or [1] * len(kernel_expvals)
        gamma = float(metadata.get("gamma", 1.0))
        if len(kernel_expvals) != len(signs):
            raise ValueError(
                f"Expected {len(signs)} kernel expectation values, received {len(kernel_expvals)}."
            )
        weighted = [float(s) * float(v) for s, v in zip(signs, kernel_expvals)]
        return float(gamma * np.mean(weighted)) if weighted else 0.0

    @staticmethod
    def verify_output_digest(compile_result: Dict[str, Any]) -> bool:
        """
        Verifies the server-computed SHA-256 digest returned in diagnostics
        against the received circuit payload.
        """
        expected = (compile_result.get("diagnostics") or {}).get("output_sha256")
        if not expected:
            return False
        if "optimized_qiskit_qpy" in compile_result:
            raw = compile_result["optimized_qiskit_qpy"]
        elif "optimized_circuit_dict" in compile_result:
            raw = json.dumps(
                compile_result["optimized_circuit_dict"],
                sort_keys=True,
                separators=(",", ":"),
            )
        else:
            return False
        actual = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return actual == expected

    @staticmethod
    def _count_two_qubit_gates(circuit: QuantumCircuit) -> int:
        count = 0
        for inst in circuit.data:
            name = inst.operation.name
            if name in ("barrier", "measure", "delay", "reset"):
                continue
            if len(inst.qubits) == 2:
                count += 3 if name == "swap" else 1
        return count

    @staticmethod
    def _two_qubit_depth(circuit: QuantumCircuit) -> int:
        return int(
            circuit.depth(
                filter_function=lambda inst: len(inst.qubits) == 2
                and inst.operation.name not in ("barrier", "measure", "delay", "reset")
            )
        )

    @staticmethod
    def _compute_layout_aware_fidelity(
        target_qc: QuantumCircuit,
        compiled_qc: QuantumCircuit,
        final_layout: Optional[Dict[Any, Any]] = None,
        virtual_mapping: Optional[List[int]] = None,
        max_sim_qubits: int = 12,
    ) -> Union[float, str]:
        n_log = target_qc.num_qubits
        if n_log == 0 or n_log > max_sim_qubits:
            return "N/A"
        try:
            c_target = target_qc.decompose().remove_final_measurements(inplace=False)
            c_clean = compiled_qc.remove_final_measurements(inplace=False)

            sent_layout = (
                {int(k): int(v) for k, v in final_layout.items()}
                if final_layout
                else {i: i for i in range(n_log)}
            )

            if virtual_mapping and len(virtual_mapping) == n_log:
                orig_layout = {
                    int(virtual_mapping[sent_l]): sent_layout[sent_l]
                    for sent_l in range(n_log)
                    if sent_l in sent_layout
                }
            else:
                orig_layout = sent_layout

            if len(orig_layout) != n_log:
                return "N/A"

            used_phys = set(orig_layout.values())
            for inst in c_clean.data:
                if inst.operation.name not in ("barrier", "measure", "id", "delay"):
                    for q in inst.qubits:
                        used_phys.add(c_clean.find_bit(q).index)

            used_phys = sorted(used_phys)
            if len(used_phys) > max_sim_qubits:
                return "N/A"

            old_to_compact = {old: idx for idx, old in enumerate(used_phys)}
            compact_qc = QuantumCircuit(len(used_phys))
            for inst in c_clean.data:
                if inst.operation.name in ("barrier", "measure", "delay"):
                    continue
                q_idxs = [c_clean.find_bit(q).index for q in inst.qubits]
                if all(q in old_to_compact for q in q_idxs):
                    compact_qc.append(
                        inst.operation,
                        [compact_qc.qubits[old_to_compact[q]] for q in q_idxs],
                    )

            remapped = {
                log_q: old_to_compact[phys_q] for log_q, phys_q in orig_layout.items()
            }
            sv_target = Statevector(c_target)
            sv_comp = Statevector(compact_qc)
            n_active = len(used_phys)

            if n_active == n_log:
                tensor = sv_comp.data.reshape([2] * n_active)
                axes = [n_active - 1 - remapped[n_log - 1 - a] for a in range(n_log)]
                sv_aligned = Statevector(np.transpose(tensor, axes).reshape(-1))
                return round(float(state_fidelity(sv_target, sv_aligned)), 4)
            else:
                active_data = set(remapped.values())
                trace_out = [q for q in range(n_active) if q not in active_data]
                kept = [q for q in range(n_active) if q not in trace_out]
                reduced_dm = partial_trace(sv_comp, trace_out)

                rho = reduced_dm.data.reshape([2] * (2 * n_log))
                ket_axes = [
                    n_log - 1 - kept.index(remapped[n_log - 1 - a])
                    for a in range(n_log)
                ]
                bra_axes = [n_log + ax for ax in ket_axes]
                rho_aligned = np.transpose(rho, ket_axes + bra_axes).reshape(
                    2**n_log, 2**n_log
                )
                return round(
                    float(state_fidelity(sv_target, DensityMatrix(rho_aligned))), 4
                )
        except Exception:
            return "N/A"

    def _build_payload(
        self,
        target: Union[Circuit, QuantumCircuit, Dict],
        target_hardware: str = "quantinuum_h1",
        k_cs: int = 15,
        epsilon: float = 0.01,
        base_pass: str = "double",
        routing_pass: str = "double",
        enable_noise_mitigation: bool = True,
        pec_samples: int = 100,
        max_operator_error: Optional[float] = None,
        max_gamma: Optional[float] = None,
        max_doped_gates: Optional[int] = None,
        compact_ensemble: bool = True,
        enforce_hw_angle_floor: bool = False,
        calibration: Optional[Dict[str, Any]] = None,
        backend: Optional[Any] = None,
        force_refresh_calibration: bool = False,
    ) -> Tuple[Dict[str, Any], Optional[List[int]], Any]:
        payload: Dict[str, Any] = {
            "target_hardware": target_hardware,
            "k_cs": k_cs,
            "epsilon": epsilon,
            "base_pass": base_pass,
            "routing_pass": routing_pass,
            "enable_noise_mitigation": enable_noise_mitigation,
            "pec_samples": pec_samples,
            "compact_ensemble": bool(compact_ensemble),
            "enforce_hw_angle_floor": bool(enforce_hw_angle_floor),
        }
        if max_operator_error is not None:
            payload["max_operator_error"] = float(max_operator_error)
        if max_gamma is not None:
            payload["max_gamma"] = float(max_gamma)
        if max_doped_gates is not None:
            payload["max_doped_gates"] = int(max_doped_gates)

        resolved_calibration = (
            calibration
            if calibration is not None
            else self.calibration_cache.get(
                target_hardware=target_hardware,
                backend=backend,
                force_refresh=force_refresh_calibration,
            )
        )
        if resolved_calibration is not None:
            payload["calibration"] = resolved_calibration

        virtual_mapping: Optional[List[int]] = None
        processed_target = target

        if isinstance(target, dict):
            if "sparse_dict" in target:
                payload["sparse_state"] = target["sparse_dict"]
            else:
                payload["circuit_dict"] = target
        elif hasattr(target, "to_dict"):
            payload["circuit_dict"] = target.to_dict()
        elif isinstance(target, QuantumCircuit):
            if routing_pass == "single":
                processed_target, virtual_mapping = (
                    VirtualSwapOptimizer.strip_terminal_swaps(target)
                )
            buf = io.BytesIO()
            qpy.dump(processed_target, buf)
            payload["qiskit_qpy"] = base64.b64encode(buf.getvalue()).decode("utf-8")
        else:
            raise ValueError(
                "Expected Qiskit QuantumCircuit, PyTKET Circuit, or dictionary."
            )

        return payload, virtual_mapping, processed_target

    @staticmethod
    def _consume_ndjson_line(line: str) -> Optional[Dict[str, Any]]:
        cleaned = line.strip()
        if not cleaned:
            return None
        msg = json.loads(cleaned)
        event = msg.get("event")
        if event == "result":
            return msg.get("payload")
        if event == "error":
            raise RuntimeError(
                f"SageMaker Streaming Compilation Error: {msg.get('payload')}"
            )
        # Ignore heartbeat keep-alive lines
        return None

    def _invoke(
        self, payload: Dict[str, Any], stream: bool = False
    ) -> Dict[str, Any]:
        serialized_body = json.dumps(payload, cls=ComplexEncoder)

        if self.transport == "sagemaker":
            raw_bytes = serialized_body.encode("utf-8")
            use_gzip = len(raw_bytes) > SAGEMAKER_GZIP_THRESHOLD_BYTES
            body_bytes = gzip.compress(raw_bytes) if use_gzip else raw_bytes

            if len(body_bytes) > SAGEMAKER_REALTIME_SAFE_BYTES:
                size_mb = round(len(body_bytes) / (1024 * 1024), 2)
                raise ValueError(
                    f"Compressed payload ({size_mb} MB) exceeds Amazon SageMaker AI's "
                    "25 MB Real-Time endpoint limit. Payloads up to 100 MB require an "
                    "Annual / Enterprise AWS Marketplace license via client.compile_batch()."
                )

            attrs: List[str] = []
            if use_gzip:
                attrs.append("encoding=gzip")
            if stream:
                attrs.append("stream=true")

            invoke_kwargs: Dict[str, Any] = {
                "EndpointName": self.endpoint_name,
                "ContentType": "application/json",
                "Accept": "application/x-ndjson" if stream else "application/json",
                "Body": body_bytes,
            }
            if attrs:
                invoke_kwargs["CustomAttributes"] = ",".join(attrs)

            if stream:
                response = self._sm_runtime.invoke_endpoint_with_response_stream(
                    **invoke_kwargs
                )
                decoder = codecs.getincrementaldecoder("utf-8")()
                buf = ""
                final_result: Optional[Dict[str, Any]] = None

                for event in response["Body"]:
                    if "PayloadPart" in event:
                        buf += decoder.decode(event["PayloadPart"]["Bytes"])
                        while "\n" in buf:
                            line, buf = buf.split("\n", 1)
                            parsed = self._consume_ndjson_line(line)
                            if parsed is not None:
                                final_result = parsed
                    elif "ModelStreamError" in event:
                        raise RuntimeError(
                            f"SageMaker ModelStreamError: {event['ModelStreamError']}"
                        )
                    elif "InternalStreamFailure" in event:
                        raise RuntimeError(
                            f"SageMaker InternalStreamFailure: {event['InternalStreamFailure']}"
                        )

                buf += decoder.decode(b"", final=True)
                if buf.strip():
                    parsed = self._consume_ndjson_line(buf)
                    if parsed is not None:
                        final_result = parsed

                if final_result is None:
                    raise RuntimeError(
                        "SageMaker response stream ended without a compilation result."
                    )
                if isinstance(final_result, dict) and final_result.get("status") in (
                    "ERROR",
                    "COMPILER_FAULT",
                ):
                    raise RuntimeError(
                        f"SageMaker Streaming Compilation Error: {final_result}"
                    )
                return final_result

            response = self._sm_runtime.invoke_endpoint(**invoke_kwargs)
            raw = response["Body"].read().decode("utf-8")
            result = json.loads(raw)
            if isinstance(result, dict) and result.get("status") in (
                "ERROR",
                "COMPILER_FAULT",
            ):
                raise RuntimeError(f"SageMaker Compilation Error: {result}")
            return result

        if self.transport == "http":
            req_headers = dict(self.headers)
            if stream:
                req_headers["Accept"] = "application/x-ndjson"
                with requests.post(
                    f"{self.base_url}/v1/precompile",
                    data=serialized_body,
                    headers=req_headers,
                    stream=True,
                    timeout=SAGEMAKER_STREAM_READ_TIMEOUT_S,
                ) as response:
                    if response.status_code != 200:
                        raise RuntimeError(
                            f"API Error {response.status_code}: {response.text}"
                        )
                    final_result = None
                    for line in response.iter_lines(decode_unicode=True):
                        if line:
                            parsed = self._consume_ndjson_line(line)
                            if parsed is not None:
                                final_result = parsed
                    if final_result is None:
                        raise RuntimeError(
                            "HTTP response stream ended without a compilation result."
                        )
                    return final_result

            response = requests.post(
                f"{self.base_url}/v1/precompile",
                data=serialized_body,
                headers=req_headers,
            )
            if response.status_code != 200:
                raise RuntimeError(f"API Error {response.status_code}: {response.text}")

            result = response.json()
            if result.get("task_id"):
                result = self._poll_result(result["task_id"])
            return result

        raise ValueError(
            "Client initialized without endpoint_name or base_url. "
            "Use compile_batch() (Annual / Enterprise license) or provide endpoint_name "
            "for Real-Time compile()."
        )

    def compile(
        self,
        target: Union[Circuit, QuantumCircuit, Dict],
        target_hardware: str = "quantinuum_h1",
        k_cs: int = 15,
        epsilon: float = 0.01,
        base_pass: str = "double",
        routing_pass: str = "double",
        enable_noise_mitigation: bool = True,
        pec_samples: int = 100,
        max_operator_error: Optional[float] = None,
        max_gamma: Optional[float] = None,
        max_doped_gates: Optional[int] = None,
        compact_ensemble: bool = True,
        enforce_hw_angle_floor: bool = False,
        calibration: Optional[Dict[str, Any]] = None,
        backend: Optional[Any] = None,
        force_refresh_calibration: bool = False,
        verify_digest: bool = False,
        stream: bool = False,
    ) -> Dict[str, Any]:
        """
        Compiles a single circuit or state target via the configured SageMaker AI
        Real-Time endpoint (supported on both Pay-As-You-Go and Annual/Enterprise
        licenses, up to 25 MB with automatic gzip compression).

        Set `stream=True` to use SageMaker Real-Time response streaming
        (`invoke_endpoint_with_response_stream`) for long-running single compiles
        between 60 s and 8 min without requiring Batch Transform.
        """
        if routing_pass == "double_statevector":
            if isinstance(target, QuantumCircuit):
                return self.encoder.auto_encode(
                    data=Statevector(target).data,
                    target_hardware=target_hardware,
                    k_cs=k_cs,
                    epsilon=epsilon,
                    base_pass=base_pass,
                    routing_pass="double",
                    enable_noise_mitigation=enable_noise_mitigation,
                    pec_samples=pec_samples,
                    max_operator_error=max_operator_error,
                    max_gamma=max_gamma,
                    max_doped_gates=max_doped_gates,
                    compact_ensemble=compact_ensemble,
                    enforce_hw_angle_floor=enforce_hw_angle_floor,
                    calibration=calibration,
                    backend=backend,
                    force_refresh_calibration=force_refresh_calibration,
                    verify_digest=verify_digest,
                    stream=stream,
                )
            raise ValueError("double_statevector requires a QuantumCircuit.")

        payload, virtual_mapping, processed_target = self._build_payload(
            target=target,
            target_hardware=target_hardware,
            k_cs=k_cs,
            epsilon=epsilon,
            base_pass=base_pass,
            routing_pass=routing_pass,
            enable_noise_mitigation=enable_noise_mitigation,
            pec_samples=pec_samples,
            max_operator_error=max_operator_error,
            max_gamma=max_gamma,
            max_doped_gates=max_doped_gates,
            compact_ensemble=compact_ensemble,
            enforce_hw_angle_floor=enforce_hw_angle_floor,
            calibration=calibration,
            backend=backend,
            force_refresh_calibration=force_refresh_calibration,
        )

        result = self._invoke(payload, stream=stream)

        if verify_digest and not self.verify_output_digest(result):
            raise RuntimeError(
                "Output SHA-256 verification failed on compiled circuit payload."
            )

        if (
            virtual_mapping
            and hasattr(processed_target, "num_qubits")
            and virtual_mapping != list(range(processed_target.num_qubits))
        ):
            result["virtual_mapping"] = virtual_mapping
        return result

    def compile_batch(
        self,
        target: Union[Circuit, QuantumCircuit, Dict],
        model_name: str,
        s3_input_uri: str,
        s3_output_uri: str,
        target_hardware: str = "ibm_nighthawk_r3",
        instance_type: str = "ml.c5.2xlarge",
        compress_input: bool = True,
        poll_interval: int = 10,
        k_cs: int = 15,
        epsilon: float = 0.01,
        base_pass: str = "double",
        routing_pass: str = "single",
        enable_noise_mitigation: bool = True,
        pec_samples: int = 100,
        max_operator_error: Optional[float] = None,
        max_gamma: Optional[float] = None,
        max_doped_gates: Optional[int] = None,
        compact_ensemble: bool = True,
        enforce_hw_angle_floor: bool = False,
        calibration: Optional[Dict[str, Any]] = None,
        backend: Optional[Any] = None,
        force_refresh_calibration: bool = False,
        verify_digest: bool = False,
    ) -> Dict[str, Any]:
        """
        Annual / Enterprise License Workflow: Compiles high-volume offline jobs or
        very large circuits (>25 MB payload or >8 min runtime) using Amazon SageMaker
        Batch Transform (up to 100 MB payload / 60 min runtime, strictly inside the
        buyer's AWS account with zero external network access).

        Note: SageMaker Batch Transform is disabled on Pay-As-You-Go licenses. For
        Pay-As-You-Go single-circuit compiles up to 8 min, use `compile(..., stream=True)`.
        """
        payload, virtual_mapping, processed_target = self._build_payload(
            target=target,
            target_hardware=target_hardware,
            k_cs=k_cs,
            epsilon=epsilon,
            base_pass=base_pass,
            routing_pass=routing_pass,
            enable_noise_mitigation=enable_noise_mitigation,
            pec_samples=pec_samples,
            max_operator_error=max_operator_error,
            max_gamma=max_gamma,
            max_doped_gates=max_doped_gates,
            compact_ensemble=compact_ensemble,
            enforce_hw_angle_floor=enforce_hw_angle_floor,
            calibration=calibration,
            backend=backend,
            force_refresh_calibration=force_refresh_calibration,
        )

        s3 = self._boto3_client("s3")
        sm = self._boto3_client("sagemaker")

        job_id = f"rosetta-batch-{int(time.time())}"
        in_parsed = urlparse(s3_input_uri)
        in_bucket = in_parsed.netloc
        in_path = in_parsed.path.lstrip("/")
        if not in_path or in_path.endswith("/"):
            in_key = f"{in_path}{job_id}.json"
        else:
            in_key = in_path
        effective_input_uri = f"s3://{in_bucket}/{in_key}"

        raw_bytes = json.dumps(payload, cls=ComplexEncoder).encode("utf-8")
        body_bytes = gzip.compress(raw_bytes) if compress_input else raw_bytes
        if len(body_bytes) > 100 * 1024 * 1024:
            raise ValueError(
                "Compressed input exceeds SageMaker Batch Transform's 100 MB per-record limit."
            )

        s3.put_object(
            Bucket=in_bucket,
            Key=in_key,
            Body=body_bytes,
            ContentType="application/json",
        )

        sm.create_transform_job(
            TransformJobName=job_id,
            ModelName=model_name,
            MaxPayloadInMB=100,
            BatchStrategy="SingleRecord",
            TransformInput={
                "DataSource": {
                    "S3DataSource": {
                        "S3DataType": "S3Prefix",
                        "S3Uri": effective_input_uri,
                    }
                },
                "ContentType": "application/json",
                "SplitType": "None",
            },
            TransformOutput={
                "S3OutputPath": s3_output_uri,
                "AssembleWith": "None",
            },
            TransformResources={
                "InstanceType": instance_type,
                "InstanceCount": 1,
            },
        )

        while True:
            desc = sm.describe_transform_job(TransformJobName=job_id)
            status = desc["TransformJobStatus"]
            if status == "Completed":
                break
            if status in ("Failed", "Stopped"):
                raise RuntimeError(
                    f"SageMaker Batch Transform failed ({status}): "
                    f"{desc.get('FailureReason')}"
                )
            time.sleep(poll_interval)

        out_parsed = urlparse(s3_output_uri)
        out_prefix = out_parsed.path.strip("/")
        out_filename = f"{Path(in_key).name}.out"
        out_key = f"{out_prefix}/{out_filename}" if out_prefix else out_filename

        obj = s3.get_object(Bucket=out_parsed.netloc, Key=out_key)
        result = json.loads(obj["Body"].read().decode("utf-8"))

        if isinstance(result, dict) and result.get("status") in (
            "ERROR",
            "COMPILER_FAULT",
        ):
            raise RuntimeError(f"SageMaker Batch Compilation Error: {result}")

        if verify_digest and not self.verify_output_digest(result):
            raise RuntimeError(
                "Output SHA-256 verification failed on Batch Transform output."
            )

        if (
            virtual_mapping
            and hasattr(processed_target, "num_qubits")
            and virtual_mapping != list(range(processed_target.num_qubits))
        ):
            result["virtual_mapping"] = virtual_mapping

        result["batch_transform_job_name"] = job_id
        return result

    def submit_to_hardware(
        self,
        compile_result: Dict[str, Any],
        backend: Optional[Any] = None,
        shots: int = 1024,
        braket_device_arn: Optional[str] = None,
        braket_s3_folder: Optional[Tuple[str, str]] = None,
        sampler: Optional[Any] = None,
        append_measurements: bool = True,
        fire_opal_mode: Optional[str] = None,
        fire_opal_kwargs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Submits the precompiled circuit(s) directly from the buyer's environment
        to quantum hardware using the buyer's own credentials.
        Automatically hydrates compact L2/L4 QPD ensembles before submission.
        Set `fire_opal_mode="qiskit_function"` or `"fireopal_sdk"` to route
        submission through Q-CTRL Fire Opal error suppression.
        """
        # --- Path 0: Q-CTRL Fire Opal (IBM Quantum Functions or Fire Opal SDK) ---
        if fire_opal_mode is not None:
            fo_kwargs = dict(fire_opal_kwargs or {})
            fo_kwargs.setdefault("shots", shots)
            fo_kwargs.setdefault("append_measurements", append_measurements)
            if "backend_name" not in fo_kwargs and backend is not None:
                b_name = getattr(backend, "name", None)
                fo_kwargs["backend_name"] = b_name() if callable(b_name) else b_name
            return self.submit_to_fire_opal(
                compile_result=compile_result,
                mode=fire_opal_mode,
                **fo_kwargs,
            )

        compiled_obj = self.deserialize_result(compile_result, hydrate_ensemble=True)
        diagnostics = compile_result.get("diagnostics") or {}
        metadata = compile_result.get("metadata") or {}
        mitigation_level = int(metadata.get("mitigation_level", 1))

        # --- Path 1: Amazon Braket ---
        if braket_device_arn is not None:
            if isinstance(compiled_obj, Circuit):
                tk_circ = compiled_obj.copy()
                if append_measurements and tk_circ.n_gates_of_type(OpType.Measure) == 0:
                    tk_circ.measure_all()
                try:
                    from pytket.extensions.braket import BraketBackend
                except ImportError as exc:
                    raise ImportError(
                        "Install pytket-braket to submit PyTKET circuits to Amazon Braket: "
                        "pip install pytket-braket"
                    ) from exc

                braket_backend = BraketBackend.from_arn(
                    braket_device_arn,
                    s3_bucket=braket_s3_folder[0] if braket_s3_folder else None,
                    s3_prefix=braket_s3_folder[1] if braket_s3_folder else None,
                )
                handle = braket_backend.process_circuit(tk_circ, n_shots=shots)
                return {
                    "provider": "amazon_braket",
                    "device_arn": braket_device_arn,
                    "handle": handle,
                    "backend": braket_backend,
                    "compiled_circuit": tk_circ,
                }
            else:
                try:
                    from qiskit_braket_provider import BraketProvider
                except ImportError as exc:
                    raise ImportError(
                        "Install qiskit-braket-provider to submit Qiskit circuits to Amazon Braket: "
                        "pip install qiskit-braket-provider"
                    ) from exc
                provider = BraketProvider()
                braket_backend = provider.get_backend(arn=braket_device_arn)
                job = braket_backend.run(compiled_obj, shots=shots)
                return {
                    "provider": "amazon_braket",
                    "device_arn": braket_device_arn,
                    "job": job,
                    "compiled_circuit": compiled_obj,
                }

        if backend is None and sampler is None:
            raise ValueError(
                "Provide a Quantinuum/IBM `backend`, a Qiskit `sampler`, "
                "`braket_device_arn`, or `fire_opal_mode`."
            )

        # --- Path 2: Quantinuum Native PyTKET Backend (H1 / H2 / Helios via QNexus) ---
        if isinstance(compiled_obj, Circuit):
            tk_circ = compiled_obj.copy()
            if append_measurements and tk_circ.n_gates_of_type(OpType.Measure) == 0:
                tk_circ.measure_all()
            if hasattr(backend, "process_circuit"):
                handle = backend.process_circuit(tk_circ, n_shots=shots)
                return {
                    "provider": "quantinuum_pytket",
                    "handle": handle,
                    "compiled_circuit": tk_circ,
                }
            raise ValueError(
                "Quantinuum submission expects a PyTKET backend supporting process_circuit()."
            )

        # --- Path 3: IBM Quantum / Qiskit Backend or Qiskit Runtime SamplerV2 ---
        circuits = compiled_obj if isinstance(compiled_obj, list) else [compiled_obj]
        preserve_lock = mitigation_level in (3, 4)
        final_layout = diagnostics.get("final_layout")

        isa_circuits = (
            [
                ISAComplianceWrapper.apply_final_isa(
                    circuit=c,
                    backend=backend,
                    append_measurements=append_measurements,
                    preserve_spacetime_lock=preserve_lock,
                    fallback_layout=final_layout,
                )
                for c in circuits
            ]
            if backend is not None
            else circuits
        )

        if sampler is not None:
            job = sampler.run(isa_circuits, shots=shots)
            return {
                "provider": "ibm_runtime_sampler",
                "job": job,
                "isa_circuits": isa_circuits,
                "circuit_signs": metadata.get("circuit_signs", [1]),
                "gamma": metadata.get("gamma", 1.0),
            }

        job = backend.run(isa_circuits, shots=shots)
        return {
            "provider": "ibm_backend",
            "job": job,
            "isa_circuits": isa_circuits,
            "circuit_signs": metadata.get("circuit_signs", [1]),
            "gamma": metadata.get("gamma", 1.0),
        }

    def compile_and_run(
        self,
        target: Union[Circuit, QuantumCircuit, Dict],
        target_hardware: str = "quantinuum_h1",
        backend: Optional[Any] = None,
        shots: int = 1024,
        braket_device_arn: Optional[str] = None,
        braket_s3_folder: Optional[Tuple[str, str]] = None,
        sampler: Optional[Any] = None,
        calibration: Optional[Dict[str, Any]] = None,
        fire_opal_mode: Optional[str] = None,
        fire_opal_kwargs: Optional[Dict[str, Any]] = None,
        **compile_kwargs: Any,
    ) -> Dict[str, Any]:
        """
        One-call enterprise workflow:
        1. Fetches/caches daily calibration data client-side (from backend or URL).
        2. Compiles inside the buyer's locked SageMaker AI endpoint (pass `stream=True`
           in compile_kwargs for 60 s - 8 min Real-Time compiles).
        3. Submits the optimized circuit directly to quantum hardware (or Q-CTRL
           Fire Opal) using the buyer's local credentials.
        """
        compile_result = self.compile(
            target=target,
            target_hardware=target_hardware,
            calibration=calibration,
            backend=backend,
            **compile_kwargs,
        )
        submission = self.submit_to_hardware(
            compile_result=compile_result,
            backend=backend,
            shots=shots,
            braket_device_arn=braket_device_arn,
            braket_s3_folder=braket_s3_folder,
            sampler=sampler,
            fire_opal_mode=fire_opal_mode,
            fire_opal_kwargs=fire_opal_kwargs,
        )
        return {
            "compile_result": compile_result,
            "submission": submission,
        }

    def _poll_result(self, task_id: str, poll_interval: int = 2) -> Dict[str, Any]:
        while True:
            response = requests.get(
                f"{self.base_url}/v1/tasks/{task_id}", headers=self.headers
            )
            if response.status_code != 200:
                raise RuntimeError(
                    f"API Polling Error {response.status_code}: {response.text}"
                )
            result = response.json()
            if result.get("status") == "completed":
                inner = result.get("result", {})
                if inner.get("status") in ("ERROR", "COMPILER_FAULT"):
                    raise RuntimeError(f"Worker Compilation Error: {inner}")
                return inner
            elif result.get("status") == "failed":
                raise RuntimeError(f"Task Failed: {result.get('error')}")
            time.sleep(poll_interval)

    def get_metrics(
        self,
        compile_result: Dict[str, Any],
        target: Optional[Union[QuantumCircuit, Circuit]] = None,
    ) -> Dict[str, Any]:
        tk_circuit: Optional[Circuit] = None
        diagnostics = compile_result.get("diagnostics") or {}
        metadata = compile_result.get("metadata") or {}
        mitigation_level = metadata.get("mitigation_level", 1)
        manifest = metadata.get("qpd_patch_manifest")

        if "optimized_qiskit_qpy" in compile_result:
            circuits = self._deserialize_qpy(compile_result["optimized_qiskit_qpy"])
        elif "optimized_circuit_dict" in compile_result:
            tk_circuit = Circuit.from_dict(compile_result["optimized_circuit_dict"])
            circuits = [tk_to_qiskit(tk_circuit)]
        else:
            raise ValueError(
                "compile_result missing optimized_qiskit_qpy or optimized_circuit_dict."
            )

        isa_circuit = circuits[0]
        ensemble_size = (
            int(manifest.get("num_kernels", len(circuits)))
            if isinstance(manifest, dict)
            else len(circuits)
        )

        if tk_circuit is not None:
            avg_depth: Union[int, float] = int(tk_circuit.depth())
            avg_2q_depth: Union[int, float] = int(tk_circuit.depth_2q())
            zzphase_count = int(tk_circuit.n_gates_of_type(OpType.ZZPhase))
            avg_2q: Union[int, float] = int(
                sum(
                    1
                    for cmd in tk_circuit.get_commands()
                    if len(cmd.qubits) == 2 and cmd.op.type not in (OpType.Barrier,)
                )
            )
        else:
            depths = [c.depth() for c in circuits]
            two_q_depths = [self._two_qubit_depth(c) for c in circuits]
            two_q_counts = [self._count_two_qubit_gates(c) for c in circuits]
            zzphase_count = int(dict(isa_circuit.count_ops()).get("rzz", 0))

            avg_depth = (
                round(float(np.mean(depths)), 1)
                if len(circuits) > 1
                else int(depths[0])
            )
            avg_2q_depth = (
                round(float(np.mean(two_q_depths)), 1)
                if len(circuits) > 1
                else int(two_q_depths[0])
            )
            avg_2q = (
                round(float(np.mean(two_q_counts)), 1)
                if len(circuits) > 1
                else int(two_q_counts[0])
            )

        syndrome_ops = sum(
            len(reg)
            for reg in isa_circuit.cregs
            if reg.name.startswith("syndrome_traces")
        )

        math_fidelity: Union[float, str] = diagnostics.get("estimated_fidelity", "N/A")
        if (
            math_fidelity == "N/A"
            and target is not None
            and ensemble_size == 1
            and syndrome_ops == 0
        ):
            try:
                if isinstance(target, Circuit):
                    t_copy = target.copy()
                    t_copy.replace_implicit_wire_swaps()
                    target_qc = tk_to_qiskit(t_copy)
                else:
                    target_qc = target

                if tk_circuit is not None:
                    tk_eval = tk_circuit.copy()
                    tk_eval.replace_implicit_wire_swaps()
                    eval_qc = tk_to_qiskit(tk_eval)
                    math_fidelity = self._compute_layout_aware_fidelity(
                        target_qc=target_qc,
                        compiled_qc=eval_qc,
                        final_layout=None,
                        virtual_mapping=None,
                    )
                else:
                    math_fidelity = self._compute_layout_aware_fidelity(
                        target_qc=target_qc,
                        compiled_qc=isa_circuit,
                        final_layout=diagnostics.get("final_layout"),
                        virtual_mapping=compile_result.get("virtual_mapping"),
                    )
            except Exception:
                pass

        return {
            "target_hardware": diagnostics.get("target_hardware"),
            "physical_depth": avg_depth,
            "2_qubit_depth": avg_2q_depth,
            "2_qubit_gates": avg_2q,
            "zzphase_gates": zzphase_count,
            "compressed_2q_gates": int(
                diagnostics.get(
                    "compressed_2q_gates", diagnostics.get("pruned_2q_gates", 0)
                )
            ),
            "operator_error_bound": float(
                diagnostics.get(
                    "operator_error_bound",
                    diagnostics.get("spectral_error_bound", 0.0),
                )
            ),
            "error_budget_exhausted": bool(
                diagnostics.get("error_budget_exhausted", False)
            ),
            "hw_angle_floor_active": bool(
                diagnostics.get("hw_angle_floor_active", False)
            ),
            "hw_floored_gates": int(diagnostics.get("hw_floored_gates", 0)),
            "fidelity_score": math_fidelity,
            "noise_mitigation_active": diagnostics.get(
                "noise_mitigation_pass_active", False
            ),
            "mitigation_level": mitigation_level,
            "ensemble_size": ensemble_size,
            "gamma": metadata.get("gamma", 1.0),
            "syndrome_measurements": syndrome_ops,
        }
