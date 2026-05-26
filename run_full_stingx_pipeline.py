#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Dict, List

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

import generate_stingx_inputs as gsi
import stingx_backend as sb
import structure_transform as st


REPO_ROOT = THIS_DIR
OUTPUT_ROOT = THIS_DIR / "pipeline_outputs"


def case_id_for(path: Path) -> str:
    rel = path.relative_to(REPO_ROOT).with_suffix("")
    return "__".join(rel.parts)


def format_seconds(values: List[float]) -> str:
    return ", ".join(f"{value:.3f}" for value in values)


def format_optional_seconds(value: object) -> str:
    if value is None:
        return "N/A"
    return f"{float(value):.3f}"


def render_summary(result: Dict[str, object]) -> str:
    stingx_runs = result["stingx"]["run_seconds"]
    runner_runs = result["stingx"]["runner_seconds"]
    timing = result["timing"]
    lines = [
        "# Full Stingx Pipeline Result",
        "",
        f"- Source: `{result['source']}`",
        f"- Normalized C: `{result['normalized_c']}`",
        f"- Stingx input: `{result['stingx_input']}`",
        f"- Structure-preservation check: {'PASS' if result['verification']['parallel_exclusive_matches_original'] else 'FAIL'}",
        f"- Parallel exclusive stage runtime (s): {timing['parallel_exclusive_seconds']:.3f}",
        f"- Location splitting stage runtime (s): {timing['location_splitting_seconds']:.3f}",
    ]
    if len(stingx_runs) > 1:
        lines.append(f"- Stingx stage runs (s): {format_seconds(stingx_runs)}")
    lines.append(f"- Average stingx stage runtime (s): {timing['stingx_stage_average_seconds']:.3f}")
    if len(runner_runs) > 1:
        lines.append(f"- stingx_file_runner runs (s): {', '.join(format_optional_seconds(value) for value in runner_runs)}")
    lines.append(f"- Average stingx_file_runner runtime (s): {format_optional_seconds(timing['stingx_file_runner_average_seconds'])}")
    lines.extend(
        [
            f"- Invariant output: {'YES' if result['stingx']['has_invariant_output'] else 'NO'}",
            "",
        ]
    )
    if result["stingx"]["invariants"]:
        lines.append("## Invariants")
        lines.append("")
        for location, clauses in sorted(result["stingx"]["invariants"].items()):
            lines.append(f"### `{location}`")
            lines.append("")
            lines.append("```text")
            lines.extend(clauses)
            lines.append("```")
            lines.append("")
    return "\n".join(lines)


def run_pipeline(
    input_path: Path,
    output_root: Path,
    runs: int,
    timeout_seconds: int,
    mode: str,
) -> Dict[str, object]:
    parallel_exclusive_start = time.perf_counter()
    parsed = st.parse_program(input_path)
    normalized_main = st.transform_program(parsed)
    verification = st.verify_equivalence(parsed, normalized_main)

    case_root = output_root / case_id_for(input_path)
    normalized_root = case_root / "parallel_exclusive_structure"
    stingx_root = case_root / "stingx_input"
    normalized_root.mkdir(parents=True, exist_ok=True)
    stingx_root.mkdir(parents=True, exist_ok=True)

    normalized_path = normalized_root / input_path.name
    normalized_path.write_text(st.emit_program(parsed, normalized_main))
    parallel_exclusive_seconds = time.perf_counter() - parallel_exclusive_start

    location_splitting_start = time.perf_counter()
    stingx_info = gsi.build_stingx_for_program(
        normalized_path,
        output_root=stingx_root,
        output_group="",
    )
    stingx_path = stingx_root / f"{normalized_path.stem}.in"
    location_splitting_seconds = time.perf_counter() - location_splitting_start

    stingx_stage_start = time.perf_counter()
    stingx_run = sb.benchmark_stingx(
        stingx_path,
        runs=runs,
        timeout_seconds=timeout_seconds,
        mode=mode,
    )
    stingx_stage_seconds = time.perf_counter() - stingx_stage_start

    result = {
        "source": sb.display_path(input_path),
        "normalized_c": sb.display_path(normalized_path),
        "stingx_input": sb.display_path(stingx_path),
        "verification": verification,
        "generation": stingx_info,
        "timing": {
            "parallel_exclusive_seconds": parallel_exclusive_seconds,
            "location_splitting_seconds": location_splitting_seconds,
            "stingx_stage_seconds": stingx_stage_seconds,
            "stingx_stage_average_seconds": stingx_run["average_seconds"],
            "stingx_file_runner_average_seconds": stingx_run["average_runner_seconds"],
        },
        "stingx": {
            "mode": mode,
            "run_seconds": [attempt["seconds"] for attempt in stingx_run["runs"]],
            "runner_seconds": [attempt["runner_seconds"] for attempt in stingx_run["runs"]],
            "average_seconds": stingx_run["average_seconds"],
            "average_runner_seconds": stingx_run["average_runner_seconds"],
            "has_invariant_output": stingx_run["has_invariant_output"],
            "invariants": stingx_run["invariants"],
        },
    }

    result_json = case_root / "result.json"
    result_md = case_root / "result.md"
    result_json.write_text(json.dumps(result, indent=2))
    result_md.write_text(render_summary(result))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the full modular-C to stingx pipeline on one program.")
    parser.add_argument("input", type=Path, help="Input C program under the repository root")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT, help="Directory for intermediate and final artifacts")
    parser.add_argument("--runs", type=int, default=3, help="Number of stingx timing runs")
    parser.add_argument("--timeout", type=int, default=45, help="Timeout for each stingx run in seconds")
    parser.add_argument("--mode", choices=["lin", "over"], default="lin", help="stingx mode")
    args = parser.parse_args()

    input_path = args.input.resolve()
    result = run_pipeline(
        input_path=input_path,
        output_root=args.output_root.resolve(),
        runs=args.runs,
        timeout_seconds=args.timeout,
        mode=args.mode,
    )
    print(render_summary(result))
    if not result["verification"]["parallel_exclusive_matches_original"]:
        raise SystemExit(2)
    if not result["stingx"]["has_invariant_output"]:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
