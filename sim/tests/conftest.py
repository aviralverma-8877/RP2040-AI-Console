"""pytest setup for the simulator tests.

The solver does many small dense solves; multi-threaded BLAS makes each one
~20x slower when several processes run at once. Pin BLAS to one thread
before numpy is first imported (``py -3.12 -m sim`` does the same).
"""

import os

for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "1")
