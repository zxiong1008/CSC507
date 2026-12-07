#!/usr/bin/env python3
"""Compare sequential and parallel addition of large paired integer files.

Option #2: Working with Big Data using Parallel Processing.

By default, the script reads hugefile1.txt and hugefile2.txt next to itself,
benchmarks sequential, two-process, and ten-process runs, and writes the
verified result to totalfile.txt. Parallel runs include the time to split and
merge their data. Validation is performed after timing.
"""

from __future__ import annotations

import argparse
import csv
import subprocess
import sys
import tempfile
from itertools import zip_longest
from pathlib import Path
from time import perf_counter
from typing import Callable

BUFFER_SIZE = 1024 * 1024
MISSING = object()


def _read_integer(line: str, path: Path, row_number: int) -> int:
    try:
        return int(line)
    except ValueError as error:
        raise ValueError(
            f"Invalid integer in {path} at row {row_number}: {line.rstrip()!r}"
        ) from error


def _write_sums(input1: Path, input2: Path, output: Path) -> int:
    """Stream two matching integer files and write their row-wise sums."""
    row_count = 0
    with (
        input1.open("r", encoding="ascii", buffering=BUFFER_SIZE) as first,
        input2.open("r", encoding="ascii", buffering=BUFFER_SIZE) as second,
        output.open("w", encoding="ascii", buffering=BUFFER_SIZE) as destination,
    ):
        for row_count, pair in enumerate(
            zip_longest(first, second, fillvalue=MISSING), start=1
        ):
            left, right = pair
            if left is MISSING or right is MISSING:
                raise ValueError(
                    f"Input files have different row counts at row {row_count}"
                )
            total = _read_integer(left, input1, row_count) + _read_integer(
                right, input2, row_count
            )
            destination.write(f"{total}\n")
    return row_count


def _count_lines(path: Path) -> int:
    """Count lines in blocks without loading the input file into memory."""
    count = 0
    last_byte = b""
    with path.open("rb", buffering=BUFFER_SIZE) as source:
        while block := source.read(BUFFER_SIZE):
            count += block.count(b"\n")
            last_byte = block[-1:]
    if last_byte and last_byte != b"\n":
        count += 1
    return count


def _split_inputs(
    input1: Path, input2: Path, directory: Path, part_count: int, total_rows: int
) -> list[tuple[Path, Path]]:
    """Write paired, contiguous input parts with balanced row counts."""
    parts = [
        (directory / f"part-{index:02d}-1.txt", directory / f"part-{index:02d}-2.txt")
        for index in range(part_count)
    ]
    base_rows, extra_rows = divmod(total_rows, part_count)
    row_number = 0

    with (
        input1.open("r", encoding="ascii", buffering=BUFFER_SIZE) as first,
        input2.open("r", encoding="ascii", buffering=BUFFER_SIZE) as second,
    ):
        for index, (part1, part2) in enumerate(parts):
            rows_in_part = base_rows + (index < extra_rows)
            with (
                part1.open("w", encoding="ascii", buffering=BUFFER_SIZE) as output1,
                part2.open("w", encoding="ascii", buffering=BUFFER_SIZE) as output2,
            ):
                for _ in range(rows_in_part):
                    left = first.readline()
                    right = second.readline()
                    row_number += 1
                    if not left or not right:
                        raise ValueError(
                            f"Input files have different row counts at row {row_number}"
                        )
                    output1.write(left)
                    output2.write(right)

        if first.readline() or second.readline():
            raise ValueError(
                f"Input files have different row counts after row {row_number}"
            )
    return parts


def _run_worker(input1: Path, input2: Path, output: Path) -> None:
    _write_sums(input1, input2, output)


def _launch_workers(
    parts: list[tuple[Path, Path]], directory: Path
) -> list[Path]:
    """Launch one OS process per paired part and wait for every process."""
    outputs = [directory / f"part-{index:02d}-total.txt" for index in range(len(parts))]
    script = Path(__file__).resolve()
    processes: list[subprocess.Popen[bytes]] = []
    try:
        for (input1, input2), output in zip(parts, outputs):
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        str(script),
                        "--_worker",
                        str(input1),
                        str(input2),
                        str(output),
                    ]
                )
            )
    except OSError:
        for process in processes:
            process.wait()
        raise

    exit_codes = [process.wait() for process in processes]
    if any(exit_code != 0 for exit_code in exit_codes):
        raise RuntimeError(f"One or more processing programs failed: {exit_codes}")
    return outputs


def _merge_outputs(parts: list[Path], destination: Path) -> None:
    with destination.open("wb", buffering=BUFFER_SIZE) as merged:
        for part in parts:
            with part.open("rb", buffering=BUFFER_SIZE) as source:
                while block := source.read(BUFFER_SIZE):
                    merged.write(block)


def _run_sequential(input1: Path, input2: Path, output: Path) -> int:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged_output = Path(temp) / "totalfile.txt"
        count = _write_sums(input1, input2, staged_output)
        staged_output.replace(output)
    return count


def _run_parallel(
    input1: Path, input2: Path, output: Path, worker_count: int
) -> int:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        directory = Path(temp)
        total_rows = _count_lines(input1)
        parts = _split_inputs(input1, input2, directory, worker_count, total_rows)
        output_parts = _launch_workers(parts, directory)
        staged_output = directory / "totalfile.txt"
        _merge_outputs(output_parts, staged_output)
        staged_output.replace(output)
    return total_rows


def _validate(input1: Path, input2: Path, output: Path) -> int:
    """Check all output rows against both source files."""
    checked = 0
    with (
        input1.open("r", encoding="ascii", buffering=BUFFER_SIZE) as first,
        input2.open("r", encoding="ascii", buffering=BUFFER_SIZE) as second,
        output.open("r", encoding="ascii", buffering=BUFFER_SIZE) as result,
    ):
        rows = zip_longest(first, second, result, fillvalue=MISSING)
        for checked, row in enumerate(rows, start=1):
            left, right, total = row
            if MISSING in row:
                raise ValueError(f"Input/output row counts differ at row {checked}")
            expected = _read_integer(left, input1, checked) + _read_integer(
                right, input2, checked
            )
            actual = _read_integer(total, output, checked)
            if actual != expected:
                raise ValueError(
                    f"Incorrect sum at row {checked}: expected {expected}, got {actual}"
                )
    return checked


def _benchmark(
    label: str,
    run_method: Callable[[Path, Path, Path], int],
    input1: Path,
    input2: Path,
    output: Path,
) -> tuple[str, float, int]:
    start = perf_counter()
    row_count = run_method(input1, input2, output)
    elapsed = perf_counter() - start
    verified = _validate(input1, input2, output)
    if verified != row_count:
        raise ValueError(f"{label} wrote {row_count:,} rows but verified {verified:,}")
    print(
        f"{label}: {elapsed:.3f} seconds "
        f"({verified:,} rows verified; validation excluded)",
        flush=True,
    )
    return label, elapsed, verified


def _write_results(path: Path, results: list[tuple[str, float, int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as report:
        writer = csv.writer(report)
        writer.writerow(("method", "elapsed_seconds", "rows_verified"))
        writer.writerows(
            (label, f"{elapsed:.6f}", count) for label, elapsed, count in results
        )


def main() -> None:
    folder = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input1", type=Path, default=folder / "hugefile1.txt")
    parser.add_argument("--input2", type=Path, default=folder / "hugefile2.txt")
    parser.add_argument("--output", type=Path, default=folder / "totalfile.txt")
    parser.add_argument(
        "--results",
        type=Path,
        default=folder / "CSC507_M08_PP_results.csv",
        help="CSV file for the measured run times",
    )
    args = parser.parse_args()

    if not args.input1.is_file():
        parser.error(f"input file not found: {args.input1}")
    if not args.input2.is_file():
        parser.error(f"input file not found: {args.input2}")
    resolved_inputs = {args.input1.resolve(), args.input2.resolve()}
    if args.output.resolve() in resolved_inputs:
        parser.error("output path must be different from both input paths")
    if args.results.resolve() in resolved_inputs:
        parser.error("results path must be different from both input paths")
    if args.results.resolve() == args.output.resolve():
        parser.error("results path must be different from the output path")

    print("Option #2: Working with Big Data using Parallel Processing")
    print("Timings include splitting, process startup, and merging where applicable.")
    results = [
        _benchmark(
            "Sequential",
            _run_sequential,
            args.input1,
            args.input2,
            args.output,
        ),
        _benchmark(
            "Two OS processes (first half / second half)",
            lambda first, second, output: _run_parallel(first, second, output, 2),
            args.input1,
            args.input2,
            args.output,
        ),
        _benchmark(
            "Ten OS processes (10 paired parts)",
            lambda first, second, output: _run_parallel(first, second, output, 10),
            args.input1,
            args.input2,
            args.output,
        ),
    ]
    _write_results(args.results, results)
    print(f"Final output: {args.output}")
    print(f"Timing results: {args.results}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--_worker":
        if len(sys.argv) != 5:
            raise SystemExit("Internal worker requires input1, input2, and output paths")
        _run_worker(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
    else:
        main()
