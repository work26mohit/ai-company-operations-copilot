"""Process-level numerical library thread defaults for memory-constrained environments."""

import os


def configure_numerical_threads(num_threads: int = 1) -> None:
    """Configure OpenMP/BLAS/MKL/NumExpr thread counts before C libraries initialize."""
    bounded = str(max(1, min(num_threads, 16)))
    for var_name in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        os.environ.setdefault(var_name, bounded)
    # Prevent LiteLLM from fetching remote GitHub model cost maps on import.
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
