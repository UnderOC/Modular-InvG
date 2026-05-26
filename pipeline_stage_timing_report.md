# Pipeline Stage Timing Report

This report covers all 16 benchmark programs under `benchmark/SVComp_benchmark/` and `benchmark/modular_benchmarks/`.

- Backend runs per case: `3`
- Backend timeout per run (s): `45`
- Stingx mode: `lin`

Stage definitions:
- `parallel exclusive`: parse the source program, normalize the loop into `parallel_exclusive_structure`, verify semantic equivalence, and write the normalized C file.
- `location splitting`: transform the normalized C program into the no-mod `stingx` input by residue-location splitting and write the `.in` backend input.
- `stingx stage`: invoke `run_stingx_in.sh` and wait for the backend stage to finish. This includes wrapper overhead such as container launch and build checks.
- `stingx_file_runner`: the isolated average runtime of the backend executable inside the wrapper, excluding wrapper initialization overhead.

Notes:
- `parallel exclusive` and `location splitting` are measured once per case during one full pipeline execution.
- `Avg. stingx stage` and `Avg. stingx_file_runner` are arithmetic means over `3` backend runs for each case.

| Example | Parallel Exclusive (s) | Location Splitting (s) | Avg. Stingx Stage (s) | Avg. stingx_file_runner (s) | Invariant Output |
| --- | --- | --- | --- | --- | --- |
| `benchmark/SVComp_benchmark/diamond_1-1.c` | 0.023 | 0.004 | 0.896 | 0.005 | YES |
| `benchmark/SVComp_benchmark/diamond_2-2.c` | 0.086 | 0.034 | 0.799 | 0.005 | YES |
| `benchmark/SVComp_benchmark/iftelse.c` | 0.011 | 0.012 | 0.794 | 0.006 | YES |
| `benchmark/SVComp_benchmark/sumt2.c` | 0.009 | 0.006 | 0.771 | 0.006 | YES |
| `benchmark/SVComp_benchmark/sumt3.c` | 0.012 | 0.009 | 0.817 | 0.038 | YES |
| `benchmark/SVComp_benchmark/sumt4.c` | 0.018 | 0.013 | 5.471 | 4.695 | YES |
| `benchmark/modular_benchmarks/e1.c` | 0.057 | 0.017 | 14.907 | 14.134 | YES |
| `benchmark/modular_benchmarks/e2.c` | 0.050 | 0.012 | 0.809 | 0.007 | YES |
| `benchmark/modular_benchmarks/e3.c` | 0.046 | 0.011 | 0.796 | 0.007 | YES |
| `benchmark/modular_benchmarks/e4.c` | 0.070 | 0.019 | 0.787 | 0.029 | YES |
| `benchmark/modular_benchmarks/e5.c` | 0.023 | 0.006 | 0.796 | 0.010 | YES |
| `benchmark/modular_benchmarks/e6.c` | 0.032 | 0.008 | 0.792 | 0.007 | YES |
| `benchmark/modular_benchmarks/e7.c` | 0.007 | 0.009 | 14.926 | 14.059 | YES |
| `benchmark/modular_benchmarks/e8.c` | 0.020 | 0.007 | 0.787 | 0.008 | YES |
| `benchmark/modular_benchmarks/e9.c` | 0.025 | 0.009 | 0.828 | 0.037 | YES |
| `benchmark/modular_benchmarks/e10.c` | 0.029 | 0.013 | 2.941 | 2.157 | YES |
| **Overall average** | 0.032 | 0.012 | 2.995 | 2.201 | - |
