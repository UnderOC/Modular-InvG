#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from statistics import mean
from typing import Dict, Iterable, List

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

import run_full_stingx_pipeline as pipeline
import structure_transform as st


REPORT_JSON = THIS_DIR / "pipeline_stage_timing_report.json"
REPORT_MD = THIS_DIR / "pipeline_stage_timing_report.md"


def natural_key(path: Path) -> List[object]:
    parts = re.split(r"(\d+)", str(path))
    return [int(part) if part.isdigit() else part for part in parts]


def iter_benchmarks() -> Iterable[Path]:
    for benchmark_dir in st.BENCHMARK_DIRS:
        for source_path in sorted(benchmark_dir.glob("*.c"), key=natural_key):
            yield source_path


def format_seconds(value: object) -> str:
    if value is None:
        return "N/A"
    return f"{float(value):.3f}"


def render_report(report: Dict[str, object]) -> str:
    config = report["config"]
    lines = [
        "# Pipeline Stage Timing Report",
        "",
        f"This report covers all {len(report['cases'])} benchmark programs under `benchmark/SVComp_benchmark/` and `benchmark/modular_benchmarks/`.",
        "",
        f"- Backend runs per case: `{config['runs']}`",
        f"- Backend timeout per run (s): `{config['timeout_seconds']}`",
        f"- Stingx mode: `{config['mode']}`",
        "",
        "Stage definitions:",
        "- `parallel exclusive`: parse the source program, normalize the loop into `parallel_exclusive_structure`, verify semantic equivalence, and write the normalized C file.",
        "- `location splitting`: transform the normalized C program into the no-mod `stingx` input by residue-location splitting and write the `.in` backend input.",
        "- `stingx stage`: invoke `run_stingx_in.sh` and wait for the backend stage to finish. This includes wrapper overhead such as container launch and build checks.",
        "- `stingx_file_runner`: the isolated average runtime of the backend executable inside the wrapper, excluding wrapper initialization overhead.",
        "",
        "Notes:",
        f"- `parallel exclusive` and `location splitting` are measured once per case during one full pipeline execution.",
        f"- `Avg. stingx stage` and `Avg. stingx_file_runner` are arithmetic means over `{config['runs']}` backend runs for each case.",
        "",
        "| Example | Parallel Exclusive (s) | Location Splitting (s) | Avg. Stingx Stage (s) | Avg. stingx_file_runner (s) | Invariant Output |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for case in report["cases"]:
        lines.append(
            f"| `{case['source']}` | {format_seconds(case['parallel_exclusive_seconds'])} | "
            f"{format_seconds(case['location_splitting_seconds'])} | "
            f"{format_seconds(case['stingx_stage_average_seconds'])} | "
            f"{format_seconds(case['stingx_file_runner_average_seconds'])} | "
            f"{'YES' if case['has_invariant_output'] else 'NO'} |"
        )
    overall = report["overall_average_seconds"]
    lines.append(
        f"| **Overall average** | {format_seconds(overall['parallel_exclusive_seconds'])} | "
        f"{format_seconds(overall['location_splitting_seconds'])} | "
        f"{format_seconds(overall['stingx_stage_average_seconds'])} | "
        f"{format_seconds(overall['stingx_file_runner_average_seconds'])} | - |"
    )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the full pipeline on all benchmarks and summarize per-stage timings.")
    parser.add_argument("--output-root", type=Path, default=pipeline.OUTPUT_ROOT, help="Directory for per-case intermediate and final artifacts")
    parser.add_argument("--runs", type=int, default=3, help="Number of stingx timing runs per benchmark")
    parser.add_argument("--timeout", type=int, default=45, help="Timeout for each stingx run in seconds")
    parser.add_argument("--mode", choices=["lin", "over"], default="lin", help="stingx mode")
    parser.add_argument("--report-json", type=Path, default=REPORT_JSON, help="Path to write the summary JSON report")
    parser.add_argument("--report-md", type=Path, default=REPORT_MD, help="Path to write the summary Markdown report")
    args = parser.parse_args()

    cases: List[Dict[str, object]] = []
    output_root = args.output_root.resolve()
    for source_path in iter_benchmarks():
        result = pipeline.run_pipeline(
            input_path=source_path.resolve(),
            output_root=output_root,
            runs=args.runs,
            timeout_seconds=args.timeout,
            mode=args.mode,
        )
        cases.append(
            {
                "source": result["source"],
                "normalized_c": result["normalized_c"],
                "stingx_input": result["stingx_input"],
                "parallel_exclusive_seconds": result["timing"]["parallel_exclusive_seconds"],
                "location_splitting_seconds": result["timing"]["location_splitting_seconds"],
                "stingx_stage_average_seconds": result["timing"]["stingx_stage_average_seconds"],
                "stingx_file_runner_average_seconds": result["timing"]["stingx_file_runner_average_seconds"],
                "has_invariant_output": result["stingx"]["has_invariant_output"],
                "parallel_exclusive_matches_original": result["verification"]["parallel_exclusive_matches_original"],
            }
        )

    overall_average_seconds = {
        "parallel_exclusive_seconds": mean(case["parallel_exclusive_seconds"] for case in cases),
        "location_splitting_seconds": mean(case["location_splitting_seconds"] for case in cases),
        "stingx_stage_average_seconds": mean(case["stingx_stage_average_seconds"] for case in cases),
        "stingx_file_runner_average_seconds": mean(
            case["stingx_file_runner_average_seconds"]
            for case in cases
            if case["stingx_file_runner_average_seconds"] is not None
        ),
    }
    report = {
        "config": {
            "runs": args.runs,
            "timeout_seconds": args.timeout,
            "mode": args.mode,
            "output_root": str(output_root),
        },
        "cases": cases,
        "overall_average_seconds": overall_average_seconds,
    }
    args.report_json.write_text(json.dumps(report, indent=2))
    args.report_md.write_text(render_report(report))
    print(f"Wrote {args.report_md}")
    print(f"Wrote {args.report_json}")


if __name__ == "__main__":
    main()
