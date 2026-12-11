import argparse
import gc
import hashlib
import json
import os
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from importlib.metadata import version
from pathlib import Path

import pypdfium2 as pdf
from PIL import ImageDraw
from engines import LOCAL, REMOTE, Reader, api_rows, crosscheck_temperatures
from metrics import RunLog
from tables import align, as_rows, locate_table
from inventory import build
from evidence import page_evidence


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def extract(args, log, db):
    reader = None
    settings = {
        "dpi": args.dpi,
        "revision": args.revision,
        "engine": args.engine,
        "renderer": version("pypdfium2"),
        "parser": digest(Path(__file__)),
        "tables": digest(Path(__file__).with_name("tables.py")),
        "adapter": digest(Path(__file__).with_name("engines.py")),
        "evidence_reader":digest(Path(__file__).with_name("evidence.py")),
    }
    for package in {
        "easyocr": ["easyocr", "torch"],
        "paddle": ["paddleocr", "paddlepaddle"],
    }.get(args.engine, []):
        settings[package] = version(package)
    if args.engine == "tesseract":
        settings["weights"] = [
            digest(Path(".cache/tessdata") / (lang + ".traineddata"))
            for lang in ("rus", "eng")
        ]
    log.event("configuration", values=settings)
    calls = 0
    files = sorted(args.path.glob("*.pdf")) if args.path.is_dir() else [args.path]
    if not files:
        raise ValueError("No PDF files")
    failed = 0
    processed = set()
    for file in files:
        doc_id = digest(file)
        processed.add(doc_id)
        with pdf.PdfDocument(file) as document:
            pages = args.pages or range(1, len(document) + 1)
            for n in pages:
                image = original = strip = crop = None
                log.page = n
                key = f"{doc_id}-{n}-{args.engine}-{args.dpi}-{args.revision}"
                target = args.out / "pages" / (key + ".json")
                start = time.monotonic()
                try:
                    previous = args.out / "pages" / f"{doc_id}-{n-1}-{args.engine}-{args.dpi}-{args.revision}.json"
                    prior = json.loads(previous.read_bytes()) if previous.exists() else None
                    cached = json.loads(target.read_bytes()) if target.exists() else None
                    if (
                        not args.force
                        and cached
                        and cached.get("settings") == settings
                        and not (cached.get("status") == "review_header"
                                 and prior and prior.get("columns"))
                    ):
                        log.event("cached", file=file.name)
                        continue
                    if not 1 <= n <= len(document):
                        raise ValueError("Page outside PDF")
                    with closing(document[n - 1]) as page:
                        bmp = page.render(scale=args.dpi / 72)
                        try:
                            image = align(bmp.to_pil().convert("RGB"))
                        finally:
                            bmp.close()
                    if prior and prior.get("settings") != settings:
                        prior = None
                    base_image = image
                    image, bounds, columns, rotation = locate_table(image, Reader("tesseract"), prior)
                    if image is not base_image:
                        base_image.close()
                    rows = []
                    status = "review_grid"
                    if bounds:
                        xs, ys = bounds
                        if not columns:
                            status = "review_header"
                            bounds = None
                    if bounds:
                        # The bottom title block is separated by a much taller interval.
                        import statistics

                        typical = statistics.median(b - a for a, b in zip(ys, ys[1:]))
                        if ys[-1] - ys[-2] > 2.0 * typical:
                            ys = ys[:-1]
                        if args.engine in REMOTE:
                            if calls >= args.api_max_calls:
                                raise ValueError("Run API request limit reached")
                            calls += 1
                            crop = image.crop((xs[0], 0, xs[-1], ys[-1]))
                            rows = api_rows(args.engine, crop, log, columns)
                        else:
                            if reader is None:
                                reader = Reader(args.engine)
                            # Remove straight rules, then OCR horizontal bands to retain small lettering.
                            original = image.copy()
                            draw = ImageDraw.Draw(image)
                            for x in xs:
                                draw.line((x, ys[0], x, ys[-1]), fill="white", width=5)
                            for y in ys:
                                draw.line((xs[0], y, xs[-1], y), fill="white", width=5)
                            words = []
                            for i in range(0, len(ys) - 1, 4):
                                y = ys[i]
                                strip = image.crop(
                                    (xs[0], y, xs[-1], ys[min(i + 4, len(ys) - 1)])
                                )
                                words.extend(
                                    (x + xs[0], h + y, t)
                                    for x, h, t in reader.words(strip)
                                )
                            if args.engine == "tesseract":
                                for col in (columns.index(k) for k in ("unit", "quantity_raw") if k in columns):
                                    left, right = xs[col : col + 2]
                                    strip = image.crop(
                                        (left + 5, ys[0], right - 5, ys[-1])
                                    )
                                    extra = list(reader.words(strip, psm="6"))
                                    for x, h, t in extra:
                                        y = h + ys[0]
                                        row = next(
                                            (
                                                (a, b)
                                                for a, b in zip(ys, ys[1:])
                                                if a <= y < b
                                            ),
                                            None,
                                        )
                                        if row and not any(
                                            left <= px < right and row[0] <= py < row[1]
                                            for px, py, _ in words
                                        ):
                                            words.append((left + 5 + x, y, t))
                            rows = as_rows(xs, ys, words, image.size, columns)
                            if args.engine in ("paddle", "easyocr") and "description" in columns:
                                crosscheck_temperatures(original,xs,rows,columns.index("description"),log)
                            if args.engine == "paddle":
                                recovered = reader.recover_quantities(image, xs, rows, columns.index("quantity_raw"))
                                log.event("quantity_recovery", recovered=recovered)
                                if "unit" in columns:
                                    log.event("unit_recovery",recovered=reader.recover_units(original,xs,rows,columns.index("unit")))
                            for row in rows:
                                snippet = Path("fragments") / key / (str(row["row"]) + ".png")
                                dest = args.out / snippet
                                dest.parent.mkdir(parents=True, exist_ok=True)
                                original.crop(tuple(row["bbox"])).save(dest)
                                row["fragment"] = snippet.as_posix()
                        status = "ok" if rows else "review_empty"
                    evidence = None if bounds and rows else page_evidence(image, Reader("tesseract"), args.out, key)
                    save(
                        target,
                        dict(
                            file=file.name,
                            sha256=doc_id,
                            page=n,
                            engine=args.engine,
                            rotation=rotation,
                            settings=settings,
                            columns=columns if bounds else None,
                            x_relative=[x/image.width for x in xs] if bounds else None,
                            status=status,
                            evidence=evidence,
                            rows=rows,
                        ),
                    )
                    db.execute(
                        "INSERT OR REPLACE INTO pages VALUES(?,?,?)",
                        (key, status, str(target)),
                    )
                    db.commit()
                    log.event(
                        "page_done",
                        file=file.name,
                        status=status,
                        rows=len(rows),
                        seconds=round(time.monotonic() - start, 3),
                    )
                except Exception as e:
                    failed += 1
                    log.event("page_failed", file=file.name, error=repr(e))
                    print(file.name, n, repr(e), file=sys.stderr)
                finally:
                    for temporary in (image, original, strip, crop):
                        if temporary is not None:
                            temporary.close()
                    image = original = strip = crop = base_image = None
                    gc.collect()
    if failed:
        raise RuntimeError(f"{failed} page(s) failed; see events.jsonl")
    return processed


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["extract", "build", "run", "prepare-review", "finalize", "check-ocr"])
    p.add_argument("path", nargs="?", type=Path, default=Path("."))
    p.add_argument("--engine", choices=LOCAL + REMOTE, default="tesseract")
    p.add_argument("--pages", nargs="+", type=int)
    p.add_argument("--dpi", type=int, default=216)
    p.add_argument("--out", type=Path, default=Path("output"))
    p.add_argument(
        "--revision",
        type=int,
        default=1,
        help="Bump after model, code or configuration changes",
    )
    p.add_argument("--force", action="store_true")
    p.add_argument("--api-max-calls", type=int, default=3)
    p.add_argument("--model", default="qwen2.5:7b-instruct")
    p.add_argument("--review", type=Path, help="Edited review workbook")
    p.add_argument("--reference", type=Path, help="Optional source-specific transcription for prepare-review")
    p.add_argument("--check-dpi", type=int, default=360, help="PDF resolution for check-ocr")
    p.add_argument("--engineering-checks", type=Path, help="check-ocr report to apply during build")
    p.add_argument("--infer-component-units", action="store_true",
                   help="Infer piece units for discrete components in count-only tables; retain provenance")
    args = p.parse_args()
    if args.check_dpi < args.dpi or args.check_dpi > 600:
        p.error("--check-dpi must be between --dpi and 600")
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
    with RunLog(args.out, {k: str(v) for k, v in vars(args).items()}) as log:
        print("Run", log.id, flush=True)
        if args.command == "check-ocr":
            from engineering import run
            run(args, log)
        elif args.command in ("prepare-review", "finalize"):
            from registry import run
            run(args, log)
        elif args.command == "build":
            build(args, log)
        else:
            with sqlite3.connect(args.out / "state.sqlite", timeout=30) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS pages (key TEXT PRIMARY KEY,status TEXT,path TEXT)"
                )
                processed = extract(args, log, db)
            if args.command == "run":
                build(args, log, processed)


if __name__ == "__main__":
    main()
