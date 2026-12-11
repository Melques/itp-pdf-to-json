"""Check a completed target batch, optionally waiting for its build run."""
import argparse
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import load_workbook

from itp import digest, save
from inventory import hash_text, read_edits
from validate_target import TARGET, TARGET_SHA256, TRUTH


def verify(out):
    pages = [json.loads(p.read_bytes()) for p in (out / "pages").glob("*-paddle-216-2.json")]
    assert len(pages) == 86 and {p["page"] for p in pages} == set(range(1, 87)), "Incomplete PDF coverage"
    assert all(p["sha256"] == TARGET_SHA256 for p in pages), "Unexpected source"
    assert digest(Path(TARGET)) == TARGET_SHA256, "Source PDF changed"
    rows = {f"{p['sha256']}:{p['page']}:{r['row']}": r for p in pages for r in p["rows"]}
    audit = json.loads((out / "audit-paddle.json").read_bytes())
    items = json.loads((out / "inventory-paddle.json").read_bytes())
    dispositions = {r["id"]: r["disposition"] for r in audit["rows"]}
    assert len(audit["rows"]) == len(dispositions) == len(rows), "Duplicate or missing audit rows"
    assert set(dispositions) == set(rows), "Audit does not account for every OCR row"
    assert audit["source_rows"] == len(rows)
    assert dict(Counter(dispositions.values())) == {k: v for k, v in audit["dispositions"].items() if v}
    exported = set()
    for item in items:
        source = item["source"]
        rid = f"{source['sha256']}:{source['page']}:{source['row']}"
        assert rid not in exported, "Duplicate exported source row"
        exported.add(rid)
        assert dispositions[rid] == "exported"
        assert isinstance(item["name"], str) and item["name"].strip()
        assert type(item["quantity"]) in (int, float) and item["quantity"] >= 0
        assert isinstance(item["unit"], str) and item["unit"].strip()
        assert item["description"] == rows[rid]["description"], "Raw OCR description changed"
        assert (out / source["fragment"]).is_file(), "Missing source image"
    assert exported == {rid for rid, state in dispositions.items() if state == "exported"}
    assert len(items) == audit["exported"]
    checked = 0
    edits = read_edits(out / "review-paddle.xlsx")
    for n, truth in TRUTH.items():
        for number, quantity in truth.items():
            rid = f"{TARGET_SHA256}:{n}:{number}"
            assert dispositions[rid] in ("exported", "held"), f"Lost specification row {n}:{number}"
            pending = rows[rid].get("review_required", {})
            if quantity is None:
                assert "quantity" in pending, f"Source ambiguity is not marked: {n}:{number}"
            unresolved = any((rid, field, hash_text(json.dumps(rows[rid], sort_keys=True) + reason)) not in edits
                             for field, reason in pending.items() if field in ("name", "quantity", "unit"))
            if unresolved:
                assert dispositions[rid] == "held", f"Unresolved source ambiguity exported: {n}:{number}"
            checked += 1
    workbook = load_workbook(out / "review-paddle.xlsx", read_only=True, data_only=False)
    try:
        def count(name):
            return sum(1 for _ in workbook[name].iter_rows(min_row=2, values_only=True))
        assert count("Страницы") == 86, "Workbook page coverage differs"
        assert count("Оборудование") == audit["exported"] + audit["held"], "Workbook register differs from audit"
        assert count("Проверка") == audit["questions"], "Workbook review questions differ"
    finally:
        workbook.close()
    try:
        import jsonschema
    except ImportError:
        schema_check = "unavailable; required fields checked directly"
    else:
        jsonschema.validate(items, json.loads(Path("inventory.schema.json").read_bytes()))
        schema_check = "passed"
    return dict(status="complete", source_pages=86, source_rows=len(rows),
                checked_specification_rows=checked, exported=audit["exported"],
                held=audit["held"], skipped=audit["dispositions"]["skipped"],
                questions=audit["questions"], schema_check=schema_check)


def wait_for_build(out, run):
    if len(run) != 32 or any(c not in "0123456789abcdef" for c in run):
        raise ValueError("Invalid run ID")
    events = out / "runs" / run / "events.jsonl"
    while True:
        with events.open("rb") as stream:
            stream.seek(max(0, events.stat().st_size - 16384))
            last = stream.read().splitlines()[-1]
        try:
            event = json.loads(last)
        except json.JSONDecodeError:
            time.sleep(2)
            continue
        if event["event"] == "end":
            if event["status"] != "ok":
                raise RuntimeError(event.get("error") or "Build failed")
            return
        if time.time() - events.stat().st_mtime > 900:
            raise RuntimeError("Build log has not changed for 15 minutes")
        time.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("output/itp-paddle"))
    parser.add_argument("--wait-run")
    args = parser.parse_args()
    target = args.out / "completion-status.json"
    save(target, dict(status="running", build_run=args.wait_run))
    try:
        if args.wait_run:
            wait_for_build(args.out, args.wait_run)
        result = verify(args.out)
    except Exception as error:
        save(target, dict(status="failed", error=repr(error), build_run=args.wait_run,
                          time=datetime.now(timezone.utc).isoformat()))
        raise
    result.update(build_run=args.wait_run, time=datetime.now(timezone.utc).isoformat())
    save(target, result)
    print(json.dumps(result, ensure_ascii=True, indent=2))
