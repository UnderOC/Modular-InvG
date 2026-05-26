# Branch Structure Tools

This directory contains the preprocessing and `stingx` driver scripts used by
the experimental pipeline in Sections 4.1 and 4.2 of the paper.

## Scripts

- `structure_transform.py`
  Converts the benchmark loops into a single `parallel_exclusive_structure`
  program and checks the transformed C semantics against the repaired original
  benchmark semantics.
- `generate_stingx_inputs.py`
  Converts the normalized C programs into no-mod `stingx` inputs by performing
  reachable residue-location splitting and replacing `%` expressions with the
  residue values known at each location.
- `stingx_backend.py`
  Provides the reusable `stingx` runner and output parser. It measures
  both the whole `stingx` stage wall-clock time and the isolated
  `stingx_file_runner` time, checks whether `stingx` produced invariants, and
  extracts the reported invariants by location.
- `run_stingx_in.sh`
  Local wrapper for the `stingx` backend. It lives in this directory so the
  experimental scripts can invoke `stingx` through one relative entry point
  without exposing machine-specific absolute paths.
- `stingx_toolchain/`
  Vendored `stingx` backend source and build files used by the local wrapper.
- `run_full_stingx_pipeline.py`
  Runs the whole single-program pipeline: modular C -> normalized C ->
  no-mod `.in` -> `stingx` invariants and timing.
- `run_all_pipeline_timings.py`
  Runs the full pipeline on all benchmark programs and summarizes the timing of
  each pipeline stage, including the isolated `stingx_file_runner` time.

## Batch workflow

The batch scripts scan benchmarks from:

- `benchmark/SVComp_benchmark/`
- `benchmark/modular_benchmarks/`

Normalize the benchmark directories:

```bash
python3 structure_transform.py
```

Outputs:

- `BranchStructureTransforms/parallel_exclusive_structure/...`
- `BranchStructureTransforms/verification_report.md`
- `BranchStructureTransforms/verification_report.json`

Generate no-mod `stingx` inputs:

```bash
python3 generate_stingx_inputs.py
```

Outputs:

- `BranchStructureTransforms/stingx_no_mod_inputs/...`
- `BranchStructureTransforms/stingx_no_mod_inputs/generation_report.md`
- `BranchStructureTransforms/stingx_no_mod_inputs/generation_report.json`

Generate the inputs and immediately check that `stingx` can produce invariants:

```bash
python3 generate_stingx_inputs.py --run-stingx
```

Outputs:

- `BranchStructureTransforms/stingx_no_mod_inputs/stingx_report.md`
- `BranchStructureTransforms/stingx_no_mod_inputs/stingx_report.json`

## End-to-end single-file workflow

Run the complete pipeline on one modular C program:

```bash
python3 run_full_stingx_pipeline.py benchmark/SVComp_benchmark/iftelse.c
```

Optional arguments:

- `--runs N`: number of timing runs for `stingx`, default `3`
- `--timeout T`: timeout for each run in seconds, default `45`
- `--mode lin|over`: `stingx` mode, default `lin`
- `--output-root DIR`: directory for intermediate and final artifacts

This command creates:

- `pipeline_outputs/<case>/parallel_exclusive_structure/<file>.c`
- `pipeline_outputs/<case>/stingx_input/<file>.in`
- `pipeline_outputs/<case>/result.json`
- `pipeline_outputs/<case>/result.md`

`result.md` records:

- the normalized C path;
- the generated `.in` path;
- whether the normalized C passed the semantics-preservation check;
- the `parallel_exclusive_structure` stage time;
- the location-splitting stage time;
- the average `stingx` stage time, plus per-run timings when `--runs > 1`;
- the average `stingx_file_runner` time, plus per-run timings when `--runs > 1`;
- the invariants printed by `stingx`.

## End-to-end batch timing workflow

Run the complete pipeline on all benchmark programs and summarize the stage
timings:

```bash
python3 run_all_pipeline_timings.py
```

Optional arguments:

- `--runs N`: number of timing runs for `stingx` per benchmark, default `3`
- `--timeout T`: timeout for each run in seconds, default `45`
- `--mode lin|over`: `stingx` mode, default `lin`
- `--output-root DIR`: directory for per-case intermediate and final artifacts
- `--report-md FILE`: Markdown summary output path
- `--report-json FILE`: JSON summary output path

This command creates:

- `pipeline_stage_timing_report.md`
- `pipeline_stage_timing_report.json`

The report records, for every benchmark:

- the `parallel_exclusive_structure` stage time;
- the location-splitting stage time;
- the average `stingx` stage time;
- the average `stingx_file_runner` time;
- whether `stingx` produced invariant output.
