import base64
import csv
import io
import json
import os
import re
import subprocess
from pathlib import Path

import numpy as np


LOCAL = ("tesseract", "easyocr", "paddle")
REMOTE = ("qwen-api", "paddle-vl-api")


def temperature_review(row):
    """Flag a possible t -> 1 confusion without assuming the correct temperature."""
    values = re.findall(r"(?<![\w.,])1\d{3,}\s*°\s*[CС]", row["description"], re.I)
    if values:
        row.setdefault("review_required", {}).setdefault(
            "name", "Проверить температуру по скану: " + ", ".join(values)
            + ". OCR мог прочитать обозначение t как цифру 1."
        )
    return bool(values)


def crosscheck_temperatures(image, xs, rows, column, log):
    """Use an independent reader on suspect description cells and retain both readings."""
    reader = Reader("tesseract")
    checked = 0
    for row in rows:
        if not temperature_review(row):
            continue
        left, right = xs[column:column+2]
        _, top, _, bottom = row["bbox"]
        crop = image.crop((left+5,top+3,right-5,bottom-3))
        try:
            text = " ".join(t for _,_,t in reader.words(crop,"6"))
            row["description_crosscheck"] = dict(engine="tesseract",text=text)
            checked += 1
        except subprocess.CalledProcessError as error:
            log.event("temperature_crosscheck_failed",row=row["row"],error=str(error))
        finally:
            crop.close()
    log.event("temperature_crosscheck",checked=checked)


class Reader:
    def __init__(self, engine):
        self.engine = engine
        if engine == "easyocr":
            import easyocr
            import torch

            torch.set_num_threads(4)
            self.reader = easyocr.Reader(
                ["ru", "en"],
                gpu=False,
                model_storage_directory=".cache/easyocr",
                download_enabled=False,
            )
        if engine == "paddle":
            os.environ.setdefault("PADDLE_PDX_CACHE_HOME", str(Path(".cache/paddlex").resolve()))
            os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
            from paddleocr import TextDetection, TextRecognition

            root = Path(".cache/paddlex/official_models")
            opts = dict(device="cpu", enable_mkldnn=False, cpu_threads=4)
            self.det = TextDetection(
                model_name="PP-OCRv5_server_det",
                model_dir=str(root / "PP-OCRv5_server_det"),
                **opts
            )
            self.rec = TextRecognition(
                model_name="eslav_PP-OCRv5_mobile_rec",
                model_dir=str(root / "eslav_PP-OCRv5_mobile_rec"),
                **opts
            )

    def recover_quantities(self, image, xs, rows, column=6):
        """Read isolated quantity cells that the line detector missed."""
        from row_rules import structural_reason
        left, right = xs[column:column+2]
        pending = []
        crops = []
        for row in rows:
            if (row["quantity_raw"] or structural_reason(row)
                    or not (row["model"] or row["unit"] or row["description"])):
                continue
            _, top, _, bottom = row["bbox"]
            pad = max(3, round((bottom - top) * 0.09))
            if 2 * pad >= min(right - left, bottom - top):
                continue
            cell = np.asarray(image.crop((left+pad, top+pad, right-pad, bottom-pad)))
            gray = cell.max(axis=2)
            # Suppress coloured stamp strokes crossing the black printed digit.
            gray[(gray - cell.min(axis=2)) > 35] = 255
            yy, xx = np.where(gray < 150)
            if len(xx) < 5:
                continue
            glyph = gray[yy.min():yy.max()+1, xx.min():xx.max()+1]
            glyph = np.pad(glyph, max(2, round(glyph.shape[0]*0.15)), constant_values=255)
            crops.append(np.repeat(glyph[:, :, None], 3, axis=2))
            pending.append(row)
        recovered = 0
        if crops:
            for row, result in zip(pending, self.rec.predict(crops, batch_size=8), strict=True):
                value = result["rec_text"].strip()
                score = float(result["rec_score"])
                if score >= 0.9 and re.fullmatch(r"[0-9]+\*?", value):
                    row.update(quantity_raw=value, quantity_method="cell_ocr", quantity_score=score)
                    recovered += 1
        return recovered

    def recover_units(self, image, xs, rows, column, threshold=0.90):
        from inventory import UNITS
        def normalized(text):
            return text.strip().lower().rstrip(".,")
        pending, crops = [], []
        for row in rows:
            raw=row["unit"]
            if normalized(raw) in UNITS or not (row["quantity_raw"] or row["model"]):
                continue
            _,top,_,bottom=row["bbox"]
            left,right=xs[column:column+2]
            pad=max(3,round((bottom-top)*.09))
            if min(right-left,bottom-top)<=2*pad:
                continue
            cell=np.asarray(image.crop((left+pad,top+pad,right-pad,bottom-pad)))
            gray=cell.max(axis=2)
            gray[(gray-cell.min(axis=2))>35]=255
            yy,xx=np.where(gray<150)
            if len(xx)<5:
                continue
            glyph=gray[yy.min():yy.max()+1,xx.min():xx.max()+1]
            glyph=np.pad(glyph,max(2,round(glyph.shape[0]*.15)),constant_values=255)
            pending.append(row)
            crops.append(np.repeat(glyph[:,:,None],3,axis=2))
        if not crops:
            return 0
        recovered=0
        for row,crop,result in zip(pending,crops,self.rec.predict(crops,batch_size=8),strict=True):
            value=normalized(result["rec_text"])
            score=float(result["rec_score"])
            row.update(unit_raw=row["unit"],unit_candidate=value,unit_score=score)
            if score>=threshold and value in UNITS:
                row.update(unit=UNITS[value],unit_method="cell_ocr")
                recovered+=1
            elif normalized(row["unit"])=="шt" and value=="шt":
                row.update(unit="шт.",unit_method="unit_homoglyph")
                recovered+=1
            elif value in ("шт","шt") and normalized(row["unit"]) not in UNITS:
                from PIL import Image
                cell_image=Image.fromarray(crop)
                check=normalized("".join(t for _,_,t in Reader("tesseract").words(cell_image,"7")))
                row["unit_crosscheck"]=check
                if check in ("шт","шt"):
                    row.update(unit="шт.",unit_method="two_readers")
                    recovered+=1
        return recovered

    def words(self, image, psm="11"):
        if self.engine == "tesseract":
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            cmd = [
                os.getenv("TESSERACT_CMD", "tesseract"),
                "stdin",
                "stdout",
                "--tessdata-dir",
                ".cache/tessdata",
                "-l",
                "rus+eng",
                "--psm",
                psm,
                "-c",
                "tessedit_create_tsv=1",
            ]
            proc = subprocess.run(
                cmd, input=buf.getvalue(), capture_output=True, check=True
            )
            for r in csv.DictReader(
                io.StringIO(proc.stdout.decode("utf-8-sig")),
                delimiter="\t",
                quoting=csv.QUOTE_NONE,
            ):
                if r["level"] == "5" and r["text"]:
                    yield int(r["left"]) + int(r["width"]) / 2, int(r["top"]) + int(
                        r["height"]
                    ) / 2, r["text"]
            return
        arr = np.asarray(image)
        if self.engine == "easyocr":
            results = self.reader.readtext(arr, batch_size=4, canvas_size=2560)
            for box, text, _ in results:
                x, y = np.mean(box, axis=0)
                yield x, y, text
            return
        boxes = next(iter(self.det.predict(arr)))["dt_polys"]
        crops, points = [], []
        for box in boxes:
            x, y = np.maximum(np.min(box, axis=0), 0).astype(int)
            x2, y2 = np.max(box, axis=0).astype(int)
            if x2 > x and y2 > y:
                crops.append(arr[y : y2 + 1, x : x2 + 1].copy())
                points.append(((x + x2) / 2, (y + y2) / 2))
        if crops:
            for pt, result in zip(
                points, self.rec.predict(crops, batch_size=8), strict=True
            ):
                yield pt[0], pt[1], result["rec_text"]


def api_rows(engine, image, log, columns=None):
    import requests
    from tables import COLUMNS
    if columns is None:
        columns=COLUMNS
    from html.parser import HTMLParser

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode()
    if engine == "qwen-api":
        prompt = (
            "Transcribe the data rows of this Russian equipment specification verbatim. "
            "Preserve blank positions, quantities and notes. Return JSON object with rows, "
            "each an array of strings in printed column order: " + ", ".join(columns)
        )
        response = requests.post(
            os.environ["QWEN_URL"],
            timeout=180,
            headers={"Authorization": "Bearer " + os.environ["QWEN_KEY"]},
            json={
                "model": "qwen3.5-397b-a17b",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": "data:image/png;base64," + encoded
                                },
                            },
                        ],
                    }
                ],
                "response_format": {"type": "json_object"},
            },
        )
        response.raise_for_status()
        data = response.json()
        log.event("api_usage", usage=data.get("usage"))
        rows = json.loads(data["choices"][0]["message"]["content"])["rows"]
    else:
        response = requests.post(
            os.environ["PADDLE_VL_URL"],
            timeout=180,
            headers={"Authorization": "token " + os.environ["PADDLE_VL_TOKEN"]},
            json={
                "file": encoded,
                "fileType": 1,
                "useDocOrientationClassify": False,
                "useDocUnwarping": False,
            },
        )
        response.raise_for_status()

        class TableParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.rows, self.row, self.cell = [], None, None

            def handle_starttag(self, tag, attrs):
                if tag == "tr":
                    self.row = []
                if tag in ("td", "th"):
                    self.cell = []

            def handle_data(self, data):
                if self.cell is not None:
                    self.cell.append(data)

            def handle_endtag(self, tag):
                if (
                    tag in ("td", "th")
                    and self.row is not None
                    and self.cell is not None
                ):
                    self.row.append(" ".join(self.cell).strip())
                    self.cell = None
                if tag == "tr" and self.row is not None:
                    self.rows.append(self.row)
                    self.row = None

        parser = TableParser()
        for entry in response.json()["result"]["layoutParsingResults"]:
            parser.feed(entry["markdown"]["text"])
        rows = parser.rows
    if not rows:
        raise ValueError("API returned no table rows")
    return [
        {**dict.fromkeys(COLUMNS,""),**dict(zip(columns, r, strict=True)), "row":i+1}
        for i, r in enumerate(rows)
        if isinstance(r, list) and all(isinstance(v, str) for v in r)
    ]
