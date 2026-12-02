# Option A: IBM Quantum Functions (`q-ctrl/performance-management`) on Nighthawk
out = client.compile_and_run(
    target=qc,
    target_hardware="ibm_nighthawk_r2",
    epsilon=0.01,
    max_operator_error=0.01,
    fire_opal_mode="qiskit_function",
    fire_opal_kwargs={
        "backend_name": "ibm_phoenix",
        "primitive": "sampler",      # or "estimator" with "observables": "Z" * n
        "shots": 2048,
    },
)

# Option B: Standalone `fire-opal` SDK (OpenQASM 2.0 + validate + execute)
out = client.compile_and_run(
    target=qc,
    target_hardware="ibm_nighthawk_r2",
    epsilon=0.01,
    fire_opal_mode="fireopal_sdk",
    fire_opal_kwargs={
        "backend_name": "ibm_phoenix",
        "credentials": fo_credentials,
        "validate_circuits": True,
        "shots": 2048,
    },
)
