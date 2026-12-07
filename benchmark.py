"""Reproduce the local three-engine pilot and score transcribed quantity cells."""
import argparse
import json
import subprocess
import sys
from pathlib import Path
from metrics import RunLog


SOURCE = "ИТП - исходник.pdf"
TARGET = "ИТП - нужно получить структуру.pdf"
# Row indices refer to physical grid intervals, including section headings.
EXPECTED = {
    (SOURCE, 26): dict(
        enumerate("2 1 1 1 1 1 1 2 1 1 1 1 1 2 2 2 2 2 1 1 1 4".split(), 1)
    ),
    (SOURCE, 27): dict(
        enumerate("2 1 9 2 12 1 11 2 1 3 1 2 1 1 2 1 1 1 1 1 1 2 1 1 3 1".split(), 1)
    ),
    (TARGET, 30): dict(
        zip(
            [*range(3, 25), 27, 28, 29],
            "1 1 1 1 1 5 1 1 1 1 1 2 1* 1* 2* 1 2 1 2 1 1 1 2* 1* 1*".split(),
            strict=True,
        )
    ),
}


def summary(out, engine):
    results = {}
    models = {
        (SOURCE, 26, 2): "WPFS-450/125",
        (SOURCE, 26, 11): "TRV-50-25-101",
        (SOURCE, 26, 19): "CLD 80-260/2/7.5A",
        (SOURCE, 27, 20): "101R",
        (TARGET, 30, 17): "NMT SAN MINI 25/100-180",
        (TARGET, 30, 24): "WRV-200top",
    }
    for path in (out / "pages").glob(f"*-{engine}-216-1.json"):
        data = json.loads(path.read_bytes())
        key = (data["file"], data["page"])
        if key in EXPECTED:
            results[key] = {r["row"]: r for r in data["rows"]}
    if results.keys() != EXPECTED.keys():
        raise ValueError(f"Incomplete benchmark for {engine}")
    exact = sum(
        results[k].get(i, {}).get("quantity_raw") == v
        for k, rows in EXPECTED.items()
        for i, v in rows.items()
    )
    return {
        "engine": engine,
        "exact_quantity_cells": exact,
        "recognized_units": sum(
            results[k].get(i, {}).get("unit", "").strip().lower().rstrip(".,")
            == ("компл" if k == (TARGET, 30) and i in (8, 27, 28, 29) else "шт")
            for k, rows in EXPECTED.items()
            for i in rows
        ),
        "exact_model_spot_checks": sum(
            results[file, page].get(i, {}).get("model") == v
            for (file, page, i), v in models.items()
        ),
        "model_spot_check_count": len(models),
        "total": sum(map(len, EXPECTED.values())),
    }


def load_summary(out, engine):
    """Pick the latest completed, measured extraction for each pilot page."""
    pages = {}
    for path in sorted(
        (out / "runs").glob("*/events.jsonl"), key=lambda f: f.stat().st_mtime
    ):
        events = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line
        ]
        if not events or events[-1]["event"] != "end":
            continue
        settings = events[0]["settings"]
        if settings.get("command") != "extract" or settings.get("engine") != engine:
            continue
        for event in events:
            key = (event.get("file"), event.get("page"))
            if event["event"] == "page_done" and key in EXPECTED:
                pages[key] = (
                    event["seconds"],
                    events[-1]["peak_rss_bytes"],
                    path.parent.name,
                )
    if pages.keys() != EXPECTED.keys():
        return {}
    return {
        "measured_page_seconds": round(sum(v[0] for v in pages.values()), 2),
        "peak_rss_mib": round(max(v[1] for v in pages.values()) / 2 ** 20, 1),
        "run_ids": sorted(set(v[2] for v in pages.values())),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--score-only", action="store_true")
    p.add_argument("--input", type=Path, default=Path("."))
    p.add_argument("--out", type=Path, default=Path("output"))
    args = p.parse_args()
    with RunLog(
        args.out, {"command": "benchmark", "score_only": args.score_only}
    ) as log:
        report = []
        for engine in ("tesseract", "easyocr", "paddle"):
            if not args.score_only:
                options = ["--out", str(args.out), "--engine", engine]
                for file, pages in [(SOURCE, ["26", "27"]), (TARGET, ["30"])]:
                    subprocess.run(
                        [
                            sys.executable,
                            "itp.py",
                            "extract",
                            str(args.input / file),
                            "--pages",
                            *pages,
                            "--force",
                            *options,
                        ],
                        check=True,
                    )
            result = summary(args.out, engine)
            result.update(load_summary(args.out, engine))
            report.append(result)
            log.event("score", **result)
            print(result)
        from itp import save

        save(args.out / "benchmark.json", report)
