"""Download public weights once; no project documents are opened."""
import os
from pathlib import Path
from urllib.request import urlretrieve

root = Path(".cache").resolve()
os.environ["PADDLE_PDX_CACHE_HOME"] = str(root / "paddlex")
os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")


def main():
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("--tesseract-only",action="store_true")
    args=p.parse_args()

    tess = root / "tessdata"
    tess.mkdir(parents=True, exist_ok=True)
    for language in ("rus", "eng"):
        target = tess / (language + ".traineddata")
        if not target.is_file():
            tmp = target.with_suffix(".download")
            urlretrieve(
                "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/main/"
                + target.name,
                tmp,
            )
            tmp.replace(target)
    if args.tesseract_only:
        return
    from paddleocr import TextDetection, TextRecognition
    import easyocr
    easyocr.Reader(
        ["ru", "en"], gpu=False, model_storage_directory=str(root / "easyocr")
    )
    TextDetection(model_name="PP-OCRv5_server_det", enable_mkldnn=False)
    TextRecognition(model_name="eslav_PP-OCRv5_mobile_rec", enable_mkldnn=False)


if __name__ == "__main__":
    main()
