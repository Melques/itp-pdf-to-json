"""Compare target PDF OCR with quantities transcribed from the rendered scans."""
import argparse
import json
import re
from pathlib import Path

from benchmark import EXPECTED, TARGET
from itp import save
from inventory import UNITS


TARGET_SHA256 = "8806cd00cfd3138c879c786e1eabdcc00e5383b6a4e7ac30968166a2ff9eabb1"


# Visual spot checks, separate from the quantity/unit transcription below.
TEXT_REVIEW = {
    30: {6: "Температура OCR 1150°C, на скане t150°C.",
         20: "Температура OCR 1150°C, на скане t150°C."},
    31: {1: "OCR модели потерял окончание У4: сверить 1,6-225У4.",
         9: "Температура OCR 1150°C, на скане t150°C.",
         14: "Температура OCR 1150°C, на скане t150°C.",
         22: "Температура OCR 1180°C, на скане t180°C."},
    32: {3: "Температура OCR 1450°C, на скане t450°C."},
}


TRUTH = {
    30: EXPECTED[TARGET, 30],
    31: {
        **dict(zip(range(1, 7), ["12", None, "5", "64", "14*", "6*"], strict=True)),
        **dict(zip(range(9, 25), "2 1 2 2 8 4 4 7 6 10 2 2 2 1 2 20".split(), strict=True)),
        **dict(zip(range(28, 32), "11* 40* 3* 11*".split(), strict=True)),
    },
    32: dict(enumerate("7 11 4 4 5 1 4 2 8 1 1 4 2 3 1 4 9 5 3 5 1 4 24 30 20 8 6 20 4 4".split(), 2)),
    33: {
        **dict(zip(range(3, 17), "6 18 1 6 10 5 1 3 12 4 3 8 12 4".split(), strict=True)),
        **dict(zip(range(20, 27), "9 18 1 18 14 8 1".split(), strict=True)),
        28: "2", 30: "20", 31: "12", 32: "6",
    },
    47: dict(zip(range(4, 11), "2 2 2 2 2 1 2".split(), strict=True)),
    48: {3: "0,5", 4: "0,5", 5: "0,2", 6: "0,2", 7: "0,2", 10: "2", 11: "1", 12: "1"},
    80: {
        **dict(zip(range(3, 13), "1 1 4 1 1 2 2 6 2 1".split(), strict=True)),
        **dict(zip(range(14, 20), "1 1 11 40 3 11".split(), strict=True)),
        23: None, **dict(zip(range(24, 30), "16 8 22 63 16 97".split(), strict=True)),
    },
    81: dict(zip(range(2, 13), "18 80 30 10 10 10 10 10 2 3 20".split(), strict=True)),
}


def expected_unit(page, row):
    if page == 30 and row in (8, 27, 28, 29):
        return "компл"
    if page == 33:
        return "м.п" if row in (*range(3, 17), 30, 31) else "л" if row == 32 else "шт"
    if page == 47:
        return {4: "компл", 5: "пара", 6: "шт", 7: "пара", 8: "компл", 9: "компл", 10: "пара"}[row]
    if page == 48:
        return "л" if row in (3, 4) else "кг" if row in (5, 6, 7) else "шт"
    if page == 80:
        return "" if row in (3, 4, 5, 6) else "м" if row >= 23 else "шт"
    if page == 81:
        return "м" if row in (2, 3, 12) else "компл" if 5 <= row <= 9 else "шт"
    return "шт"


def validate(folder, revision, mark=False, pilot=False):
    results = []
    for n, truth in TRUTH.items():
        if pilot and n not in (30, 31, 32):
            continue
        paths = list((folder / "pages").glob(f"*-{n}-paddle-216-{revision}.json"))
        if len(paths) != 1:
            raise ValueError(f"Expected exactly one page {n}, found {len(paths)}")
        path = paths[0]
        page = json.loads(path.read_bytes())
        if page["file"] != TARGET or page["sha256"] != TARGET_SHA256:
            raise ValueError("Unexpected source PDF")
        if page["status"] != "ok":
            raise ValueError(f"Specification page {n} was not extracted: {page['status']}")
        rows = {r["row"]: r for r in page["rows"]}
        issues = []
        text_issues = []
        for number, reason in TEXT_REVIEW.get(n, {}).items():
            if number not in rows:
                raise ValueError(f"Missing visually checked row {n}:{number}")
            reason = "Сверка текста со сканом: " + reason + " Проверить всю карточку перед подтверждением наименования."
            text_issues.append(dict(row=number, reason=reason))
            if mark:
                rows[number].setdefault("review_required", {})["name"] = reason
        exact = equivalent = units = 0
        for number, value in truth.items():
            if number not in rows:
                raise ValueError(f"Missing specification row {n}:{number}")
            row = rows[number]
            required = row.setdefault("review_required", {}) if mark else {}
            for field in ("quantity", "unit"):
                if required.get(field, "").startswith(("Сверка со сканом:", "На скане одновременно", "В источнике количество")):
                    required.pop(field)
            raw = row["quantity_raw"]
            if value is None:
                reason = ("На скане одновременно видны 4 и 7*. Подтвердить количество по исправлению в документе."
                          if n == 31 else "В источнике количество --, указано по разделу ЭО. Требуется сверка с этим разделом.")
                issues.append(dict(row=number, field="quantity", ocr=raw, expected=None, reason=reason))
                required["quantity"] = reason
            elif raw != value and re.sub(r"\s+(?=\*$)", "", raw) != value:
                reason = f"Сверка со сканом: количество OCR {raw!r}, при визуальной проверке прочитано {value!r}."
                issues.append(dict(row=number, field="quantity", ocr=raw, expected=value, reason=reason))
                required["quantity"] = reason
            elif raw == value:
                exact += 1
            if value is not None and re.sub(r"\s+(?=\*$)", "", raw) == value:
                equivalent += 1
            unit = expected_unit(n, number)
            normal_unit = row["unit"].strip().lower().rstrip(".,")
            if normal_unit == unit or (unit and UNITS.get(normal_unit) == UNITS.get(unit) and unit in UNITS):
                units += 1
            else:
                reason = f"Сверка со сканом: проверить единицу OCR {row['unit']!r}; на скане {unit!r}."
                issues.append(dict(row=number, field="unit", ocr=row["unit"], expected=unit, reason=reason))
                required["unit"] = reason
            if mark and not required:
                row.pop("review_required", None)
        if mark:
            save(path, page)
        results.append(dict(page=n, checked_rows=len(truth), exact_quantities=exact,
                            equivalent_quantities=equivalent,
                            exact_units=units, uncertain_quantities=sum(v is None for v in truth.values()),
                            source_blank_units=sum(expected_unit(n, r) == "" for r in truth),
                            text_spot_check_issues=text_issues,
                            issues=issues))
    report = dict(source=TARGET, method="Visual transcription of rendered source scans; exact string comparison",
                  scope="Quantities and units on listed specification pages; descriptions and other pages are not certified",
                  pages=results)
    save(folder / ("validation-pilot.json" if pilot else "validation-target.json"), report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("output/itp-paddle"))
    parser.add_argument("--revision", type=int, default=2)
    parser.add_argument("--mark-review", action="store_true")
    parser.add_argument("--pilot", action="store_true")
    args = parser.parse_args()
    print(json.dumps(validate(args.out, args.revision, args.mark_review, args.pilot), ensure_ascii=True, indent=2))
