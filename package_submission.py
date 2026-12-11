"""Create a portable handover with code, target results, and linked scans."""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from openpyxl import load_workbook

from verify_result import verify


FILES = (
    "README.md", "Dockerfile", "compose.yaml", ".dockerignore", ".gitignore",
    "requirements.txt", "inventory.schema.json",
)


def package(out, destination):
    status = verify(out)
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as temporary:
        stage = Path(temporary)/"itp-spec-extractor"
        stage.mkdir()
        for name in FILES:
            shutil.copy2(name, stage/name)
        for source in Path(".").glob("*.py"):
            shutil.copy2(source, stage/source.name)
        if Path("examples").exists():
            shutil.copytree("examples", stage/"examples")
        batch = stage/"output"/"itp-paddle"
        batch.mkdir(parents=True)
        for name in ("pages","fragments","context"):
            shutil.copytree(out/name, batch/name)
        for pattern in ("inventory-*.json","audit-*.json","validation*.json","completion-status.json",
                        "review-*.xlsx","registry-*.xlsx","engineering-*.json"):
            for source in out.glob(pattern):
                shutil.copy2(source,batch/source.name)
        links = 0
        for path in batch.glob("*.xlsx"):
            book = load_workbook(path)
            for sheet in book:
                for row in sheet:
                    for cell in row:
                        if not cell.hyperlink:
                            continue
                        target = cell.hyperlink.target
                        if target.startswith("file:"):
                            original = Path(unquote(urlparse(target).path).lstrip("/"))
                        else:
                            original = out/target
                        relative = original.resolve().relative_to(out.resolve())
                        if not (batch/relative).is_file():
                            raise ValueError(f"Missing linked scan: {relative}")
                        cell.hyperlink.target = relative.as_posix()
                        links += 1
            book.save(path)
            book.close()
        # Exercise the public entry point after relocating the batch.
        subprocess.run(
            [sys.executable, str(stage/"itp.py"), "finalize", "--engine", "paddle",
             "--revision", "2", "--out", str(batch)],
            check=True, capture_output=True, text=True,
        )
        source = json.loads(next((out/"pages").glob("*.json")).read_bytes())
        schema = json.loads(Path("inventory.schema.json").read_bytes())
        items = json.loads((batch/"inventory-paddle.json").read_bytes())
        # Check all documented properties, including nested characteristic values.
        for item in items:
            assert all(k in item for k in schema["items"]["required"])
            assert all(k in item["source"] for k in ("file","sha256","page","position"))
            assert isinstance(item["model"],str) and isinstance(item["description"],str)
            assert isinstance(item["characteristics"],dict)
            for prop in item["characteristics"].values():
                assert type(prop["value"]) in (str,int,float) and isinstance(prop["unit"],str)
        status.update(source=source["file"],sha256=source["sha256"],portable_links=links,
                      source_pdf_included=False,engineering_review="pending",
                      inferred_component_units=sum(i.get("unit_source",{}).get("method")=="inferred_component_count" for i in items),
                      source_description_names=sum(i.get("name_method")=="source_description" for i in items),
                      empty_characteristic_cards=sum(not i["characteristics"] for i in items))
        (stage/"submission-status.json").write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding="utf8")
        (stage/"START_HERE.md").write_text(
            "# Результат тестового задания\n\n"
            f"Обработан PDF «{source['file']}», {status['source_pages']} страниц.\n\n"
            f"- Результат находится в output/itp-paddle/inventory-paddle.json, {status['exported']} карточек.\n"
            "- В review-paddle.xlsx находятся вопросы и исходные OCR-данные.\n"
            "- registry-paddle.xlsx позволяет редактировать карточки и каждую характеристику.\n"
            f"- Из {status['source_rows']} OCR-строк {status['held']} удержаны до проверки, "
            f"{status['skipped']} пропущены с причиной в audit-paddle.json.\n"
            f"- validation-target.json содержит сверку количества и единиц для {status['checked_specification_rows']} строк.\n\n"
            "Для отдельных компонентов единица шт. может быть выведена из поштучного количества. "
            "Такие значения отмечены в unit_source.method как inferred_component_count и требуют подтверждения. "
            "name_method=source_description означает полное исходное наименование. "
            "Исходные технические сведения сохранены в description и source.context, "
            "полнота выделения отдельных характеристик ещё требует проверки.\n\n"
            "Распакуйте архив целиком перед открытием Excel. Ссылки на сканы относительные. "
            "Исходный PDF предоставляется отдельно. Для просмотра JSON, Excel и сканов модели не требуются.\n\n"
            "Для применения исправлений установите зависимости из requirements.txt и выполните из корня проекта\n\n"
            "```powershell\npython itp.py finalize --engine paddle --revision 2 --out output/itp-paddle\n```\n\n"
            "Команда сохраняет reviewed-inventory-paddle.json и журнал изменений. "
            "Инженерная проверка характеристик ожидается. "
            "Часть позиций требует исправления наименования, количества или единицы перед выгрузкой.\n",
            encoding="utf8")
        manifest = {}
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                manifest[path.relative_to(stage).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        (stage/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf8")
        archive = destination/"itp-spec-extractor-submission.zip"
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=3) as zipped:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    zipped.write(path,path.relative_to(stage.parent))
        with zipfile.ZipFile(archive) as zipped:
            if zipped.testzip():
                raise ValueError("Archive integrity check failed")
        return archive, status


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out",type=Path,default=Path("output/itp-paddle"))
    parser.add_argument("--destination",type=Path,default=Path("output/submission"))
    args = parser.parse_args()
    from metrics import RunLog
    with RunLog(args.destination,dict(command="package-submission",out=str(args.out))) as log:
        archive, status = package(args.out,args.destination)
        log.event("package",archive=str(archive),**status)
        print(archive)
