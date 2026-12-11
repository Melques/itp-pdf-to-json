"""Compare engineering parameter readings while preserving the source OCR."""
import json
import re
from collections import Counter
from contextlib import closing
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdf
from PIL import Image

from engines import Reader
from tables import align


NUMBER = r"[-+−]?\d+(?:[.,]\d+)?"
# These markers validate OCR readings. They do not assign equipment characteristics.
PARAMETERS = {
    "температура": rf"(?<![\w.,])(?:[tт](?:макс|max)?\s*[=:]?\s*)?({NUMBER})\s*°\s*[CС]",
    "номинальное давление": rf"(?<!\w)(?:PN|Ру|Pу|Py|Рy|Ры)\s*[=:]?\s*({NUMBER})(?!\w|[.,]\d)",
    "диаметр": rf"(?<!\w)(?:DN|Ду|Dу|Ø|∅|⌀)\s*[=:]?\s*({NUMBER})(?!\w|[.,]\d)",
    "толщина": rf"(?<!\w)δ\s*[=:]?\s*({NUMBER})(?!\w|[.,]\d)",
    "длина": rf"(?<!\w)L\s*[=:]?\s*({NUMBER})(?!\w|[.,]\d)",
}


def parameters(text):
    result = {}
    for name, pattern in PARAMETERS.items():
        values = re.findall(pattern,text,re.I)
        if values:
            result[name] = sorted(float(v.replace(",",".").replace("−","-")) for v in values)
    return result


def compare(original, readings):
    source = parameters(original)
    parsed = [parameters(text) for text in readings]
    issues = []
    for name in PARAMETERS:
        # Multiple preprocessing variants use the same reader and are correlated.
        votes = Counter(tuple(p[name]) for p in parsed if name in p)
        if not votes:
            continue
        candidate, count = votes.most_common(1)[0]
        if count >= 2 and source.get(name) != list(candidate):
            issues.append(dict(parameter=name,original=source.get(name),
                               candidate=list(candidate),agreeing_variants=count))
    return issues


def variants(image):
    yield "rgb", image
    rgb = np.array(image)
    grey = rgb.max(axis=2)
    grey[(rgb.max(axis=2).astype(int)-rgb.min(axis=2)) > 35] = 255
    yield "stamp_suppressed", Image.fromarray(grey)
    binary = cv2.adaptiveThreshold(grey,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                  cv2.THRESH_BINARY,31,15)
    yield "adaptive_binary", Image.fromarray(binary)


def run(args, log):
    from itp import digest, save
    paths = sorted((args.out/"pages").glob(f"*-{args.engine}-{args.dpi}-{args.revision}.json"))
    if not paths:
        raise ValueError("Сначала распознайте документ в тот же каталог партии")
    source_files = [args.path] if args.path.is_file() else list(args.path.glob("*.pdf"))
    files = {digest(path):path for path in source_files}
    reader = Reader("tesseract")
    report = []
    for path in paths:
        data = json.loads(path.read_bytes())
        if args.pages and data["page"] not in args.pages:
            continue
        if data["sha256"] not in files:
            continue
        columns = data.get("columns") or []
        if "description" not in columns:
            continue
        log.page = data["page"]
        column = columns.index("description")
        with pdf.PdfDocument(files[data["sha256"]]) as document:
            with closing(document[data["page"]-1]) as page:
                # Render geometry at the original resolution, then scale its coordinates.
                bitmap = page.render(scale=args.dpi/72)
                low = bitmap.to_pil().convert("RGB")
                bitmap.close()
                bitmap = page.render(scale=args.check_dpi/72)
                high = align(bitmap.to_pil().convert("RGB"))
                bitmap.close()
            rotation = data.get("rotation",0)
            old_width, old_height = low.size
            low.close()
            if rotation:
                rotated = high.rotate(rotation,expand=True)
                high.close()
                high = rotated
                if rotation % 180:
                    old_width, old_height = old_height, old_width
            scale_y = high.height/old_height
            left,right = data["x_relative"][column:column+2]
            for row in data["rows"]:
                if not re.search(r"\d",row["description"]):
                    continue
                _,top,_,bottom = row["bbox"]
                box=(round(left*high.width)+4,round(top*scale_y)+4,
                     round(right*high.width)-4,round(bottom*scale_y)-4)
                if box[2] <= box[0] or box[3] <= box[1]:
                    continue
                crop=high.crop(box)
                readings=[]
                for name,image in variants(crop):
                    try:
                        text=" ".join(t for _,_,t in reader.words(image,"6"))
                        readings.append(dict(variant=name,text=text,parameters=parameters(text)))
                    finally:
                        if image is not crop:
                            image.close()
                crop.close()
                issues=compare(row["description"],[r["text"] for r in readings])
                report.append(dict(id=f"{data['sha256']}:{data['page']}:{row['row']}",
                                   description=row["description"],readings=readings,issues=issues,
                                   fragment=row.get("fragment"),check_dpi=args.check_dpi))
                log.event("engineering_row",row=row["row"],conflicts=len(issues))
            high.close()
    if not report:
        raise ValueError("Нет подходящих строк. Проверьте PDF, страницы и ревизию.")
    result=dict(method="Tesseract; original RGB, stamp suppression, adaptive binarization",
                checked=len(report),conflicting_rows=sum(bool(r["issues"]) for r in report),rows=report)
    target=args.out/"engineering-checks.json"
    save(target,result)
    print(f"Checked {result['checked']}; conflicts {result['conflicting_rows']}; {target}")


def load_checks(path):
    if path is None:
        return {}
    data=json.loads(Path(path).read_bytes())
    result={}
    for row in data["rows"]:
        if row["id"] in result:
            raise ValueError("Повтор ID в отчёте инженерной проверки")
        result[row["id"]]=row
    return result


def review_reason(check, description):
    if check["description"] != description:
        raise ValueError("Отчёт проверки устарел. Повторите check-ocr.")
    if check["issues"]:
        return "Расхождение OCR по параметрам: " + json.dumps(check["issues"],ensure_ascii=False)
    return None


def characteristic_issue(key, quote):
    """Reject an explicit parameter type mismatch in a model-proposed property."""
    recognized = parameters(quote)
    if len(recognized) != 1:
        return None
    source_type = next(iter(recognized))
    families = {
        "температура": r"температур",
        "номинальное давление": r"давлен",
        "диаметр": r"диаметр|проход|размер",
        "толщина": r"толщин|размер",
        "длина": r"длин|размер",
    }
    proposed = {kind for kind,pattern in families.items() if re.search(pattern,key,re.I)}
    if proposed and source_type not in proposed:
        return f"Обозначение в цитате относится к параметру «{source_type}». Проверьте поле «{key}»."
    return None
