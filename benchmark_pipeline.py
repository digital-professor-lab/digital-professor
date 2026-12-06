"""Stage A / Stage B timing benchmark for the Course Context pipeline.

Stage A — LLM-based Course Context generation from the syllabus.
Stage B — Deterministic document ingestion + concept tagging.

Usage:
    source .venv/bin/activate
    PYTHONPATH=src:research/knowledge-retrieval/retrieval-tool \\
        python benchmark_pipeline.py
    python benchmark_pipeline.py --runs 3
    python benchmark_pipeline.py --runs 2 --stage A
    python benchmark_pipeline.py --runs 2 --stage B
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths — edit if you move the files
# ---------------------------------------------------------------------------
PROJECT_ROOT   = Path(__file__).resolve().parent
SYLLABUS_PATH  = PROJECT_ROOT / "research/syllabus-understanding/syllabus-examples/110.106CalculusISyllabus.pdf"
TEXTBOOK_PATH  = PROJECT_ROOT / "Claudia Neuhauser, Marcus Roper - Calculus for Biology and Medicine 4th Edition-Pearson.pdf"
OUTPUT_DIR     = PROJECT_ROOT / "benchmark_output"
# ---------------------------------------------------------------------------

# Make product and pipeline importable without setting PYTHONPATH manually.
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "research/knowledge-retrieval/retrieval-tool"))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")


# ── helpers ─────────────────────────────────────────────────────────────────

def _hms(s: float) -> str:
    if s < 60:
        return f"{s:.2f}s"
    m, sec = divmod(int(s), 60)
    return f"{m}m {sec:02d}s"


def _stats(values: list[float]) -> dict[str, float]:
    n = len(values)
    if n == 0:
        return {}
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / n if n > 1 else 0.0
    return {"min": min(values), "max": max(values), "mean": mean, "stdev": math.sqrt(variance)}


def _print_stage_summary(label: str, times: list[float]) -> None:
    n = len(times)
    print(f"\n{label} ({n} run{'s' if n != 1 else ''})")
    for i, t in enumerate(times, 1):
        print(f"  Run {i}: {_hms(t)}")
    if n > 1:
        s = _stats(times)
        print(f"  Min: {_hms(s['min'])}  Max: {_hms(s['max'])}"
              f"  Mean: {_hms(s['mean'])}  StdDev: {_hms(s['stdev'])}")


def _load_upload(path: Path):
    import mimetypes
    from digital_professor.course_context.ingestion import SourceUpload
    mime, _ = mimetypes.guess_type(path.name)
    return SourceUpload(
        filename=path.name,
        media_type=mime or "application/octet-stream",
        data=path.read_bytes(),
    )


def _latest_cc_from_benchmarks() -> dict | None:
    """Load the CourseContext from the most recent benchmark_output file."""
    files = sorted(OUTPUT_DIR.glob("*.json"))
    for path in reversed(files):
        try:
            data = json.loads(path.read_text())
            cc = data.get("course_context") or (
                data.get("runs", [{}])[-1].get("stage_a", {}).get("course_context")
            )
            if cc and cc.get("Concept"):
                print(f"  (loaded CC from {path.name})")
                return cc
        except Exception:
            continue
    return None


# ── Stage A ─────────────────────────────────────────────────────────────────

def run_stage_a(syllabus_text: str) -> tuple[float, dict | None]:
    """Run one Stage A generation. Returns (elapsed_seconds, cc_dict_or_None)."""
    from digital_professor.course_context.generator import (
        CourseContextGenerator, CourseContextGenerationError,
    )
    from digital_professor.providers import ProviderConfiguration

    config = ProviderConfiguration.from_environment()
    generator = CourseContextGenerator(
        base_url=config.base_url,
        model=config.model,
        api_key=config.api_key,
    )

    t0 = time.perf_counter()
    try:
        cc = generator.generate(syllabus_text)
    except CourseContextGenerationError as exc:
        print(f"    ✗ Stage A failed: {exc}")
        return time.perf_counter() - t0, None

    elapsed = time.perf_counter() - t0
    modules  = len(cc.get("Module")  or [])
    concepts = len(cc.get("Concept") or [])
    print(f"    ✓ {modules} modules, {concepts} concepts — {_hms(elapsed)}")
    return elapsed, cc


# ── Stage B ─────────────────────────────────────────────────────────────────

def run_stage_b(
    syllabus_upload,
    textbook_upload,
    cc: dict,
) -> tuple[float, dict]:
    """Run one Stage B ingestion. Returns (elapsed_seconds, detail_dict)."""
    from digital_professor.course_context.ingestion import (
        DocumentIngestionService, tag_blocks_with_concepts,
    )
    from digital_professor.retrieval.index import CourseRetrievalIndex

    service = DocumentIngestionService()
    all_uploads = [syllabus_upload, textbook_upload]

    timings: dict[str, float] = {}
    t_total = time.perf_counter()

    # Ingest
    t0 = time.perf_counter()
    workspace = service.ingest_course(all_uploads)
    timings["ingest_course"] = time.perf_counter() - t0

    total_blocks = sum(len(doc.chunks) for doc in workspace.documents)
    total_pages  = sum(doc.page_count  for doc in workspace.documents)

    # Tag
    t0 = time.perf_counter()
    workspace = tag_blocks_with_concepts(workspace, cc)
    timings["concept_tagging"] = time.perf_counter() - t0
    tagged = sum(1 for doc in workspace.documents for b in doc.chunks if b.concept_ids)

    # Index
    t0 = time.perf_counter()
    index = CourseRetrievalIndex(workspace)
    timings["build_index"] = time.perf_counter() - t0
    indexed = len(index._chunks)

    elapsed = time.perf_counter() - t_total
    timings["TOTAL"] = elapsed

    print(f"    ✓ {total_pages} pages, {total_blocks} blocks "
          f"({tagged} tagged, {indexed} indexed) — {_hms(elapsed)}")
    print(f"      ingest {_hms(timings['ingest_course'])}  "
          f"tag {_hms(timings['concept_tagging'])}  "
          f"index {_hms(timings['build_index'])}")

    return elapsed, {
        "total": elapsed,
        "ingest_course": timings["ingest_course"],
        "concept_tagging": timings["concept_tagging"],
        "build_index": timings["build_index"],
        "pages": total_pages,
        "blocks": total_blocks,
        "tagged": tagged,
        "indexed": indexed,
    }


# ── main ────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Stage A and/or Stage B.")
    parser.add_argument("--runs",  type=int, default=3, help="Number of runs per stage (default 3)")
    parser.add_argument("--stage", choices=["A", "B", "AB"], default="AB",
                        help="Which stage(s) to benchmark (default AB)")
    args = parser.parse_args()

    run_a = args.stage in ("A", "AB")
    run_b = args.stage in ("B", "AB")

    # Validate paths
    for label, path in [("Syllabus", SYLLABUS_PATH), ("Textbook", TEXTBOOK_PATH)]:
        if not path.exists():
            print(f"ERROR: {label} not found: {path}")
            sys.exit(1)

    OUTPUT_DIR.mkdir(exist_ok=True)

    # Validate provider config
    if run_a:
        from digital_professor.providers import ProviderConfiguration
        config = ProviderConfiguration.from_environment()
        if config.requires_api_key and not config.api_key:
            print("ERROR: No API key found — set it in .env")
            sys.exit(1)
        print(f"Provider  : {config.provider} / {config.model}")

    print(f"Syllabus  : {SYLLABUS_PATH.name}")
    print(f"Textbook  : {TEXTBOOK_PATH.name}")
    print(f"Runs      : {args.runs}  Stage(s): {args.stage}")
    print()

    # Load syllabus text once
    syllabus_upload = _load_upload(SYLLABUS_PATH)
    textbook_upload = _load_upload(TEXTBOOK_PATH) if run_b else None

    from digital_professor.course_context.ingestion import DocumentIngestionService
    _, syllabus_text = DocumentIngestionService().ingest_syllabus(syllabus_upload)

    # ── Stage A runs ────────────────────────────────────────────────────────
    a_times: list[float] = []
    a_results: list[dict] = []
    cc_for_b: dict | None = None

    if run_a:
        print("=" * 52)
        print("Stage A — Course Context Generation")
        print("=" * 52)
        for i in range(1, args.runs + 1):
            print(f"  Run {i}/{args.runs} …")
            elapsed, cc = run_stage_a(syllabus_text)
            a_times.append(elapsed)
            a_results.append({"elapsed": elapsed, "course_context": cc})
            if cc_for_b is None and cc is not None:
                cc_for_b = cc

    # ── Stage B runs ────────────────────────────────────────────────────────
    b_times: list[float] = []
    b_results: list[dict] = []

    if run_b:
        # Need a CC for concept tagging; fall back to latest saved run
        if cc_for_b is None:
            cc_for_b = _latest_cc_from_benchmarks()
        if cc_for_b is None:
            print("ERROR: Stage B needs a CourseContext but none is available.")
            print("       Run with --stage AB first, or run --stage A once.")
            sys.exit(1)

        print()
        print("=" * 52)
        print("Stage B — Document Ingestion")
        print("=" * 52)
        for i in range(1, args.runs + 1):
            print(f"  Run {i}/{args.runs} …")
            elapsed, detail = run_stage_b(syllabus_upload, textbook_upload, cc_for_b)
            b_times.append(elapsed)
            b_results.append(detail)

    # ── Summary ─────────────────────────────────────────────────────────────
    print()
    print("=" * 52)
    print("SUMMARY")
    print("=" * 52)

    if run_a:
        _print_stage_summary("Stage A — Course Context Generation", a_times)
    if run_b:
        _print_stage_summary("Stage B — Document Ingestion", b_times)
    if run_a and run_b and a_times and b_times:
        combined = [a + b for a, b in zip(a_times, b_times)]
        _print_stage_summary("A + B combined (wall clock)", combined)

    # ── Save results ─────────────────────────────────────────────────────────
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = OUTPUT_DIR / f"pipeline_bench_{ts}.json"
    out_path.write_text(
        json.dumps(
            {
                "timestamp": ts,
                "runs": args.runs,
                "stage": args.stage,
                "stage_a": {
                    "times": a_times,
                    "stats": _stats(a_times),
                    "runs": a_results,
                } if run_a else None,
                "stage_b": {
                    "times": b_times,
                    "stats": _stats(b_times),
                    "runs": b_results,
                } if run_b else None,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"\nResults saved: {out_path}")


if __name__ == "__main__":
    main()
