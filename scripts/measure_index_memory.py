"""What each `retrieval.index_memory` mode costs, measured on a real index.

    uv run python scripts/measure_index_memory.py <corpus> \
        [--collections literature docs notes] [--searches 5]

Run from a kennis checkout. For each mode - performance, adaptive,
efficient - and for a cold and a warm file cache, it starts a fresh Python
process (so its memory starts clean) that searches the collections in
turn, as one search of all of them would, `--searches` times, and reports:

- for performance, how long reading ahead takes when the service starts;
- the first search's time and the median of the later ones;
- the process's resident memory after the searches;
- for adaptive, the resident memory once its minutes have passed and the
  indexes are freed - with and without asking the C library to return
  freed memory to the system (`malloc_trim`, glibc only).

A search here is what the mode changes and nothing it does not: the index
is fetched through the same store the service uses, then searched by its
keywords (bm25) and its vectors scored against a random unit vector of
the index's width. The question is never embedded, so no model is loaded
and nothing is sent anywhere. It only reads the index.

"Cold" asks the kernel to drop each index file's cached pages first
(`posix_fadvise(DONTNEED)`, Linux, no root needed), so the first read
comes from the disk; "warm" reads each file once first.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Final

from kennis.held_indexes import IndexMemory

MODES: Final[tuple[IndexMemory, ...]] = ("performance", "adaptive", "efficient")
QUESTION = "calibration of antenna gains"


def resident_megabytes() -> float:
    with open("/proc/self/statm", encoding="ascii") as statm:
        pages = int(statm.read().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE") / 1e6


def index_files(index_root: Path, collections: list[str]) -> list[Path]:
    from kennis.engine.rag.index import published_directory

    files: list[Path] = []
    for collection in collections:
        directory = published_directory(index_root, collection)
        files.extend(path for path in directory.rglob("*") if path.is_file())
    return files


def drop_cached_pages(files: list[Path]) -> None:
    for path in files:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(descriptor)


def read_once(files: list[Path]) -> None:
    for path in files:
        path.read_bytes()


def trim_heap() -> bool:
    try:
        library = ctypes.CDLL("libc.so.6")
    except OSError:
        return False
    library.malloc_trim(0)
    return True


def one_run(
    corpus: Path, collections: list[str], mode: IndexMemory, cold: bool, searches: int
) -> dict[str, float | str]:
    import numpy as np

    from kennis.engine.rag.search import search
    from kennis.held_indexes import HeldIndexes

    index_root = corpus / "index"
    files = index_files(index_root, collections)
    if cold:
        drop_cached_pages(files)
    else:
        read_once(files)
    gc.collect()
    started_at = resident_megabytes()
    now = [0.0]
    store = HeldIndexes(clock=lambda: now[0])
    ahead = 0.0
    if mode == "performance":
        began = time.perf_counter()
        store.preload(index_root, collections)
        ahead = (time.perf_counter() - began) * 1000
    generator = np.random.default_rng(0)
    times: list[float] = []
    for _ in range(searches):
        began = time.perf_counter()
        for collection in collections:
            index = store.index(index_root, collection, mode=mode, idle_seconds=300)
            search(index, QUESTION, top_k=10, mode="bm25")
            if index.matrix is not None and index.matrix.shape[0]:
                width = int(index.matrix.shape[1])
                query = generator.standard_normal(width, dtype=np.float32)
                query /= np.linalg.norm(query)
                np.argsort(-(index.matrix @ query))[:50]
            del index
        times.append((time.perf_counter() - began) * 1000)
        now[0] += 1
    gc.collect()
    result: dict[str, float | str] = {
        "mode": mode,
        "cache": "cold" if cold else "warm",
        "ahead_ms": ahead,
        "first_ms": times[0],
        "later_ms": statistics.median(times[1:]) if len(times) > 1 else times[0],
        "resident_mb": resident_megabytes() - started_at,
    }
    if mode == "adaptive":
        now[0] += 301
        store.release_idle()
        gc.collect()
        result["freed_mb"] = resident_megabytes() - started_at
        result["trimmed_mb"] = (
            resident_megabytes() - started_at if trim_heap() else float("nan")
        )
    store.clear()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("corpus", type=Path)
    parser.add_argument(
        "--collections", nargs="+", default=["literature", "docs", "notes"]
    )
    parser.add_argument("--searches", type=int, default=5)
    parser.add_argument(
        "--one", nargs=2, metavar=("MODE", "CACHE"), help=argparse.SUPPRESS
    )
    arguments = parser.parse_args()
    if arguments.one:
        named, cache = arguments.one
        (mode,) = [each for each in MODES if each == named]
        print(
            json.dumps(
                one_run(
                    arguments.corpus,
                    arguments.collections,
                    mode,
                    cache == "cold",
                    arguments.searches,
                )
            )
        )
        return 0
    rows = []
    for cache in ("cold", "warm"):
        for mode in MODES:
            completed = subprocess.run(
                [
                    sys.executable,
                    __file__,
                    str(arguments.corpus),
                    "--collections",
                    *arguments.collections,
                    "--searches",
                    str(arguments.searches),
                    "--one",
                    mode,
                    cache,
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=600,
                stdin=subprocess.DEVNULL,
            )
            rows.append(json.loads(completed.stdout.strip().splitlines()[-1]))
    print(
        f"collections: {' '.join(arguments.collections)}; "
        f"{arguments.searches} searches of all of them per run\n"
    )
    print(
        "| cache | mode | read ahead at start | first search "
        "| later searches (median) | resident after "
        "| after freeing | after freeing and trim |"
    )
    print("|---|---|---|---|---|---|---|---|")
    for row in rows:
        freed = f"{row['freed_mb']:.0f} MB" if "freed_mb" in row else "-"
        trimmed = f"{row['trimmed_mb']:.0f} MB" if "trimmed_mb" in row else "-"
        print(
            f"| {row['cache']} | {row['mode']} | {row['ahead_ms']:.0f} ms "
            f"| {row['first_ms']:.0f} ms "
            f"| {row['later_ms']:.0f} ms | {row['resident_mb']:.0f} MB "
            f"| {freed} | {trimmed} |"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
