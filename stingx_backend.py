#!/usr/bin/env python3
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from statistics import mean
from typing import Dict, List, Optional


THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR
RUNNER = THIS_DIR / "run_stingx_in.sh"
LOCATION_HEADER = re.compile(r"The invariant for Location\s+([A-Za-z0-9_]+)")
RUNNER_SECONDS_MARKER = re.compile(r"__STINGX_RUNNER_SECONDS__\s+([0-9]+(?:\.[0-9]+)?)")


def display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def parse_invariants(output: str) -> Dict[str, List[str]]:
    invariants: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if RUNNER_SECONDS_MARKER.match(line):
            continue
        match = LOCATION_HEADER.search(line)
        if match:
            current = match.group(1)
            invariants.setdefault(current, [])
            continue
        if current is None:
            continue
        if not line or line.startswith("="):
            continue
        if line.startswith("├"):
            line = line[1:].strip()
        invariants[current].append(line)
    return {loc: clauses for loc, clauses in invariants.items() if clauses}


def has_invariant_output(output: str) -> bool:
    return bool(parse_invariants(output))


def parse_runner_seconds(output: str) -> Optional[float]:
    matches = RUNNER_SECONDS_MARKER.findall(output)
    if not matches:
        return None
    return float(matches[-1])


def run_stingx_once(
    input_path: Path,
    timeout_seconds: int = 45,
    mode: str = "lin",
) -> Dict[str, object]:
    start = time.perf_counter()
    proc = subprocess.run(
        [str(RUNNER), str(input_path), mode, str(timeout_seconds)],
        cwd=RUNNER.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = time.perf_counter() - start
    output = proc.stdout + proc.stderr
    runner_seconds = parse_runner_seconds(output)
    invariants = parse_invariants(output)
    return {
        "seconds": elapsed,
        "runner_seconds": runner_seconds,
        "return_code": proc.returncode,
        "has_invariant_output": bool(invariants),
        "raw_output": output,
        "invariants": invariants,
    }


def benchmark_stingx(
    input_path: Path,
    runs: int = 3,
    timeout_seconds: int = 45,
    mode: str = "lin",
) -> Dict[str, object]:
    attempts: List[Dict[str, object]] = []
    first_success: Optional[Dict[str, object]] = None
    runner_seconds_values: List[float] = []
    for _ in range(runs):
        result = run_stingx_once(input_path, timeout_seconds=timeout_seconds, mode=mode)
        attempts.append(
            {
                "seconds": result["seconds"],
                "runner_seconds": result["runner_seconds"],
                "return_code": result["return_code"],
                "has_invariant_output": result["has_invariant_output"],
            }
        )
        if result["runner_seconds"] is not None:
            runner_seconds_values.append(result["runner_seconds"])
        if first_success is None and result["has_invariant_output"]:
            first_success = result
    average_seconds = mean(attempt["seconds"] for attempt in attempts) if attempts else 0.0
    average_runner_seconds = mean(runner_seconds_values) if runner_seconds_values else None
    invariants = first_success["invariants"] if first_success is not None else {}
    raw_output = first_success["raw_output"] if first_success is not None else ""
    return {
        "input": display_path(input_path),
        "mode": mode,
        "runs": attempts,
        "average_seconds": average_seconds,
        "average_runner_seconds": average_runner_seconds,
        "has_invariant_output": any(attempt["has_invariant_output"] for attempt in attempts),
        "invariants": invariants,
        "raw_output": raw_output,
    }
