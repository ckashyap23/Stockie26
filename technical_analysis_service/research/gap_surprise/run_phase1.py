"""Phase 1: build the processed daily table and the data-quality report.

Reads production tables only; writes files under output/research/gap_surprise/phase1/.

    python -m technical_analysis_service.research.gap_surprise.run_phase1
"""
from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

load_environment()

from technical_analysis_service.research.gap_surprise.data import load_duplicate_counts, load_raw_inputs  # noqa: E402
from technical_analysis_service.research.gap_surprise.processed import build_daily_table  # noqa: E402
from technical_analysis_service.research.gap_surprise.quality import render_report  # noqa: E402

OUTPUT_DIR = SERVICE_ROOT / "output" / "research" / "gap_surprise" / "phase1"


def main() -> None:
    raw = load_raw_inputs()
    daily = build_daily_table(raw)
    report, files = render_report(raw, daily, load_duplicate_counts())
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    daily.to_csv(OUTPUT_DIR / "gap_daily_processed.csv", index=False)
    for name, frame in files.items():
        frame.to_csv(OUTPUT_DIR / name)
    (OUTPUT_DIR / "data_quality_report.md").write_text(report, encoding="utf-8")
    print(f"{len(daily)} rows -> {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
