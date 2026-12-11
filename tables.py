import re
import cv2
import numpy as np
from PIL import Image


def align(image):
    a = np.asarray(image)
    gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    ink = cv2.threshold(gray, 150, 255, cv2.THRESH_BINARY_INV)[1]
    h, w = gray.shape
    thumb = cv2.resize(gray, (1000, round(h * 1000 / w)), interpolation=cv2.INTER_AREA)
    edges = cv2.Canny(thumb, 60, 150)
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 900, 120, minLineLength=350, maxLineGap=10
    )
    angles = (
        []
        if lines is None
        else [
            np.degrees(np.arctan2(y2 - y1, x2 - x1))
            for x1, y1, x2, y2 in lines.reshape(-1, 4)
            if abs(x2 - x1) > 350
        ]
    )
    angles = [angle for angle in angles if abs(angle) < 4]
    if not angles:
        return image
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), float(np.median(angles)), 1)
    return Image.fromarray(
        cv2.warpAffine(a, matrix, (w, h), borderValue=(255, 255, 255))
    )


def centers(mask):
    indices = np.flatnonzero(mask)
    if not len(indices):
        return []
    return [
        int(np.median(group))
        for group in np.split(indices, np.where(np.diff(indices) > 4)[0] + 1)
    ]


def grid(image):
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    ink = cv2.threshold(gray, 190, 255, cv2.THRESH_BINARY_INV)[1]
    horizontal = cv2.morphologyEx(
        ink, cv2.MORPH_OPEN, np.ones((1, max(20, width // 35)), np.uint8)
    )
    horizontal = cv2.dilate(horizontal, np.ones((max(5, width // 350), 1), np.uint8))
    ys = centers(np.count_nonzero(horizontal, axis=1) > width * 0.66)
    if len(ys) < 4:
        return None
    # A short table may be followed by blank paper and several title-block rules.
    # Separate those clusters before measuring the length of vertical rules.
    gaps = np.diff(ys)
    groups = np.split(np.asarray(ys), np.flatnonzero(gaps > max(np.median(gaps) * 3, height * 0.12)) + 1)
    ys = max(groups, key=len).tolist()
    if len(ys) < 4:
        return None
    top, bottom = ys[0], ys[-1]
    vertical = cv2.morphologyEx(
        ink[top:bottom], cv2.MORPH_OPEN, np.ones((max(15, height // 35), 1), np.uint8)
    )
    vertical = cv2.dilate(vertical, np.ones((1, max(5, width // 400)), np.uint8))
    xs = centers(np.count_nonzero(vertical, axis=0) > (bottom - top) * 0.60)
    coverage = np.count_nonzero(horizontal[top:bottom], axis=0)
    support = np.flatnonzero(coverage > coverage.max() * 0.5)
    if len(support):
        pad = max(5, width // 400)
        xs = [x for x in xs if support[0] - pad <= x <= support[-1] + pad]
    if len(xs) < 4:
        return None
    return xs, ys


COLUMNS = (
    "position",
    "description",
    "model",
    "code",
    "supplier",
    "unit",
    "quantity_raw",
    "mass",
    "note",
)


def as_rows(xs, ys, words, size, columns=COLUMNS):
    cells = [[[] for _ in columns] for _ in ys[:-1]]
    for x, y, text in words:
        col = int(np.searchsorted(xs, x, side="right")) - 1
        row = int(np.searchsorted(ys, y, side="right")) - 1
        if 0 <= col < len(columns) and 0 <= row < len(cells):
            cells[row][col].append(text)
    rows = []
    for n, line in enumerate(cells):
        row = dict(zip(columns, (" ".join(parts).strip() for parts in line)))
        if not any(row.values()):
            continue
        row = {**dict.fromkeys(COLUMNS, ""), **row}
        row["bbox"] = [xs[0], ys[n], xs[-1], ys[n + 1]]
        row["row"] = n + 1
        rows.append(row)
    return rows


def read_header(image, xs, ys, reader):
    """Identify printed headers independently of their horizontal order."""
    from difflib import SequenceMatcher

    labels = {
        "description": ("наименование", "характеристика"),
        "quantity_raw": ("количество", "кол"),
        "unit": ("единица", "измерения", "едизм"),
        "position": ("позиция", "поз"),
        "model": ("марка", "типмарка"),
        "supplier": ("поставщик", "изготовитель"),
        "code": ("код", "продукции"),
        "mass": ("масса",),
        "note": ("примечание",),
    }
    for bottom in ys[:(4 if len(xs) <= 5 else 2)]:
        top = max(0, bottom - round(image.height * 0.15))
        if bottom-top<8 or min(np.diff(xs))<=8:
            continue
        found = []
        for left, right in zip(xs, xs[1:]):
            cell = image.crop((left + 4, top, right - 4, bottom - 3))
            text = "".join(t for _, _, t in reader.words(cell, "6")).lower()
            text = re.sub(r"[^а-яёa-z]", "", text)
            scores = [
                (
                    max(
                        1.0
                        if word in text
                        else SequenceMatcher(None, word, text).ratio()
                        for word in words
                    ),
                    key,
                )
                for key, words in labels.items()
            ]
            score, key = max(scores)
            found.append(key if score >= 0.72 else f"column_{len(found)+1}")
        if all(
            found.count(key) == 1
            for key in ("description", "unit", "quantity_raw")
        ):
            # A clipped label can be recovered from the printed 1..9 header,
            # but only when the recognised labels agree with that layout.
            if (
                len(found) == len(COLUMNS)
                and all(key.startswith("column_") or key == expected
                        for key, expected in zip(found, COLUMNS))
                and len(ys) > 1
                and numbered_header(image, xs, ys[0], ys[1], reader) >= 4
            ):
                return list(COLUMNS)
            # Leave ambiguous optional columns available under their physical number.
            return [
                key if found.count(key) == 1 else f"column_{i+1}"
                for i, key in enumerate(found)
            ]
        # Cabinet component lists omit a separate unit column. Keep their
        # rows for review with blank units rather than dropping the table.
        if (
            3 <= len(found) <= 4
            and all(found.count(key) == 1
                    for key in ("description", "quantity_raw"))
            and "unit" not in found
        ):
            return found
    return None


def numbered_header(image, xs, top, bottom, reader):
    """Confirm a numbered header despite an isolated OCR error or stamp."""
    if bottom - top < 12:
        return 0
    correct = 0
    conflicts = 0
    for i, (left, right) in enumerate(zip(xs, xs[1:]), 1):
        if right - left < 10:
            return 0
        cell = image.crop((left + 5, top + 5, right - 5, bottom - 5))
        text = "".join(t for _, _, t in reader.words(cell, "10")).strip(" .|")
        if text.isdecimal():
            if int(text) != i:
                conflicts += 1
            else:
                correct += 1
    return correct if correct >= 4 * conflicts else 0


def continuation_header(image,xs,ys,reader,previous):
    if not previous or not previous.get("columns") or not previous.get("x_relative"):
        return None
    old=previous["x_relative"]
    if len(xs)!=len(old) or max(abs(x/image.width-p) for x,p in zip(xs,old))>.015:
        return None
    if ys[0]>image.height*.16:
        return None
    # Some scans retain the rule above 1..9; others start inside that row.
    for top,bottom in ((0,ys[0]),(ys[0],ys[1])):
        if numbered_header(image,xs,top,bottom,reader)>=4:
            return previous["columns"]
    return None


def locate_table(image, reader, previous=None):
    """Recognise a specification upright or sideways, keeping uncertain pages."""
    unrecognised = None
    for rotation in (0, 270, 90):
        candidate = image if rotation == 0 else image.rotate(rotation, expand=True)
        bounds = grid(candidate)
        if bounds:
            xs, ys = bounds
            columns = read_header(candidate, xs, ys, reader)
            if not columns:
                columns = continuation_header(candidate, xs, ys, reader, previous)
            if columns:
                return candidate, bounds, columns, rotation
            if rotation == 0:
                unrecognised = bounds
        if rotation:
            candidate.close()
    return image, unrecognised, None, 0
