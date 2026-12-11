"""Offline, editable review of an inventory build. Raw OCR and build outputs stay available."""
import hashlib
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from evidence import literal_row
from inventory import publish_file


CARD = ("ID", "PDF", "Страница", "Скан", "Позиция", "Наименование", "Модель",
        "Количество", "Единица", "Система", "Описание", "Примечание",
        "Решение по выгрузке", "Проверка инженером", "Основание")
PROP = ("ID", "Позиция", "Свойство", "Значение", "Единица", "Цитата", "Страница источника", "Скан")
FIELDS = ("name", "model", "quantity", "unit", "system", "description", "note")
EXPORT, HOLD, SKIP = "Выгрузить", "Удержать", "Исключить"
WAIT, ACCEPT, CLARIFY = "Ожидает", "Принято", "На уточнении"


def read(path):
    return json.loads(path.read_bytes())


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def source_id(source):
    line = source.get("row")
    if line is None:
        line = "manual:" + str(source["position"])
    return f"{source['sha256']}:{source['page']}:{line}"


def collect(args):
    folder = args.out
    audit = read(folder / f"audit-{args.engine}.json")
    items = {source_id(i["source"]): i for i in read(folder / f"inventory-{args.engine}.json")}
    book = load_workbook(folder / f"review-{args.engine}.xlsx", read_only=True)
    try:
        register = {r[0]: r for r in book["Оборудование"].iter_rows(min_row=2, values_only=True)}
    finally:
        book.close()
    baseline = {}
    images = {}
    decisions = {r["id"]: r for r in audit["rows"]}
    for path in sorted((folder / "pages").glob(f"*-{args.engine}-{args.dpi}-{args.revision}.json")):
        page = read(path)
        sha, n = page["sha256"], page["page"]
        if page.get("evidence"):
            images[sha, n] = page["evidence"]["image"]
        for row in page["rows"]:
            source = dict(sha256=sha, page=n, file=page["file"], row=row["row"],
                          position=row["position"], fragment=row.get("fragment"))
            rid = source_id(source)
            if rid not in decisions:
                continue
            r = register.get(rid)
            item = items.pop(rid, None)
            if item is None:
                item = decisions[rid].get("candidate")
            if item is None:
                item = dict(source=source, description=row["description"], model=row["model"],
                            quantity_raw=row["quantity_raw"], name=None, quantity=None,
                            unit=None, system=None, characteristics={}, note=row["note"])
                if r:
                    item.update(name=r[4] if r[4] != row["description"] else None,
                                model=r[5] or "", quantity=r[6], unit=r[7])
            entry = decisions[rid]
            decision = {"exported": EXPORT, "held": HOLD, "skipped": SKIP}[entry["disposition"]]
            baseline[rid] = (item, decision, entry["reason"])
    if decisions.keys() - baseline.keys():
        raise ValueError("Не все строки аудита найдены. Проверьте --dpi и --revision.")
    for rid, item in items.items():
        if item["source"].get("row") is not None:
            raise ValueError("Позиция JSON отсутствует в аудите: " + rid)
        baseline[rid] = (item, EXPORT, "Добавлена оператором")
    return baseline, images


def make_sheet(book, name, header, widths):
    sh = book.create_sheet(name)
    sh.freeze_panes = "E2" if header == CARD else "C2"
    sh.append(header)
    for i, width in enumerate(widths, 1):
        sh.column_dimensions[get_column_letter(i)].width = width
        cell = sh.cell(1, i)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="305469")
    return sh


def choice(sheet, col, options):
    rule = DataValidation(type="list", formula1='"' + ",".join(options) + '"',
                          showErrorMessage=True, allow_blank=False)
    sheet.add_data_validation(rule)
    rule.add(f"{col}2:{col}1048576")


def read_reference(path, baseline, images):
    reference = read(path)
    sha = reference["sha256"]
    files = {i["source"]["file"] for i,_,_ in baseline.values() if i["source"]["sha256"] == sha}
    if len(files) != 1:
        raise ValueError("Документ разметки отсутствует в этой партии")
    filename, = files
    overrides = {}
    for row in reference["rows"] + reference["drawings"]:
        page = row["page"]
        if "row" in row:
            rid = f"{sha}:{page}:{row['row']}"
            item = baseline[rid][0].copy()
            item["source"] = dict(item["source"],position=row["position"])
        else:
            source = dict(sha256=sha, file=filename, page=page, position=row["position"],
                          fragment=images[sha,page], method="operator")
            rid = source_id(source)
            item = dict(source=source, description=row["name"], quantity_raw="")
        if rid in overrides:
            raise ValueError("Повтор ID в разметке: " + rid)
        item.update({k:row.get(k) for k in ("name","model","quantity","unit","system","characteristics")})
        item["note"] = row.get("note","")
        reason = row.get("reason", row.get("note") or "Сверено со сканом спецификации")
        overrides[rid] = (item, HOLD if row.get("hold") else EXPORT, reason)
    for location, reason in reference["excluded"].items():
        rid = f"{sha}:{location}"
        if rid in overrides:
            raise ValueError("Для одной строки заданы два решения: " + rid)
        overrides[rid] = (baseline[rid][0], SKIP, reason)
    if any(rid.startswith(sha+":") and rid not in overrides for rid in baseline):
        raise ValueError("Разметка пропускает строки исходной партии")
    return overrides


def make_book(path, folder, baseline, images, overrides=None):
    if path.exists():
        raise FileExistsError(f"Книга уже существует: {path}. Для новой версии задайте --review.")
    book = Workbook()
    book.remove(book.active)
    cards = make_sheet(book, "Оборудование", CARD, [23,32,12,12,16,45,30,14,12,17,65,28,23,23,58])
    props = make_sheet(book, "Характеристики", PROP, [23,16,36,27,16,62,24,12])
    choice(cards, "M", [EXPORT,HOLD,SKIP])
    choice(cards, "N", [WAIT,ACCEPT,CLARIFY])
    entries = {**baseline, **(overrides or {})}
    for rid, (item, decision, reason) in entries.items():
        if item.get("unit_source",{}).get("method")=="inferred_component_count":
            reason += " | Единица шт. выведена из количества отдельных компонентов. Подтвердите единицу."
        if item.get("name_method")=="source_description":
            reason += " | Сохранено полное исходное наименование."
        s = item["source"]
        fragment = s.get("fragment")
        url = (folder / fragment).resolve().as_uri() if fragment else None
        literal_row(cards, [rid,s["file"],s["page"],"Открыть" if url else None,s["position"],
                            *(item.get(k) for k in FIELDS),decision,
                            CLARIFY if decision == HOLD else WAIT,reason], 3, url)
        for key, prop in item["characteristics"].items():
            page = prop.get("source_page", s["page"])
            image = prop.get("fragment") or (fragment if page == s["page"] else images.get((s["sha256"],page)))
            literal_row(props, [rid,s["position"],key,prop["value"],prop["unit"],prop.get("quote"),
                                page,"Открыть" if image else None], 7, (folder/image).resolve().as_uri() if image else None)
    for sh, link_column in ((cards,4),(props,8)):
        for row in sh.iter_rows(min_row=2, min_col=link_column, max_col=link_column):
            if row[0].hyperlink:
                row[0].hyperlink.ref = row[0].coordinate
        sh.auto_filter.ref = sh.dimensions
    meta = book.create_sheet("Версия")
    meta.append(["Снимок сборки", fingerprint(baseline)])
    for rid in entries.keys() - baseline.keys():
        meta.append(["Дополнительная позиция",rid])
    meta.sheet_state = "hidden"
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp)/"registry.xlsx"
        book.save(staged)
        publish_file(staged, path)


def checked_rows(sheet, header):
    rows = iter(sheet.rows)
    if tuple(cell.value for cell in next(rows)) != header:
        raise ValueError("Изменены заголовки: " + sheet.title)
    for cells in rows:
        if any(c.data_type == "f" for c in cells):
            raise ValueError("Замените формулу значением на листе " + sheet.title)
        row = tuple(c.value for c in cells)
        if any(v is not None for v in row):
            yield row


def finalize(path, baseline, images):
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        if book["Версия"]["B1"].value != fingerprint(baseline):
            raise ValueError("Книга относится к другой сборке")
        entries = dict(baseline)
        filenames = {i["source"]["sha256"]:i["source"]["file"] for i,_,_ in baseline.values()}
        for r in checked_rows(book["Оборудование"], CARD):
            if r[0] in entries:
                continue
            sha = str(r[0]).split(":")[0]
            if ((sha,r[2]) not in images or filenames.get(sha) != r[1] or not r[4]
                    or r[0] != f"{sha}:{r[2]}:manual:{r[4]}"):
                raise ValueError(f"Некорректный источник новой строки: {r[0]}")
            src = dict(sha256=sha,file=r[1],page=r[2],position=r[4],fragment=images[sha,r[2]],method="operator")
            entries[r[0]] = (dict(source=src, characteristics={}, quantity_raw=""), HOLD, "")
        attrs = {}
        for rid, _, key, val, unit, quote, page, _ in checked_rows(book["Характеристики"], PROP):
            if rid not in entries or not isinstance(key,str) or not key.strip() or val in (None,""):
                raise ValueError(f"Некорректное свойство: {rid} / {key}")
            s = entries[rid][0]["source"]
            if type(page) is not int or (page != s["page"] and (s["sha256"],page) not in images):
                raise ValueError(f"Проверьте страницу источника: {rid} / {key}")
            group = attrs.setdefault(rid,{})
            if key in group or type(val) not in (int,float,str) or (isinstance(val,float) and not math.isfinite(val)):
                raise ValueError(f"Повтор или недопустимое значение: {rid} / {key}")
            old = entries[rid][0]["characteristics"].get(key, {})
            prop = dict(value=val,unit=str(unit or ""))
            if quote:
                prop["quote"] = str(quote)
            if page != s["page"] or "source_page" in old:
                prop.update(source_page=page, fragment=images.get((s["sha256"],page), s.get("fragment")))
            group[key] = prop
        records, audit = [], {}
        for r in checked_rows(book["Оборудование"], CARD):
            rid, decision, engineer, reason = r[0], *r[12:15]
            if rid not in entries or rid in audit or decision not in (EXPORT,HOLD,SKIP) or engineer not in (WAIT,ACCEPT,CLARIFY):
                raise ValueError(f"Проверьте ID и статусы: {rid}")
            old, previous, _ = entries[rid]
            if (r[1],r[2]) != (old["source"]["file"],old["source"]["page"]):
                raise ValueError("Изменена привязка к источнику: " + rid)
            position = "" if r[4] is None else str(r[4])
            item = dict(old, source=dict(old["source"],position=position), characteristics=attrs.get(rid,{}))
            item.update(zip(FIELDS,r[5:12]))
            for field in ("name","model","unit","system","description","note"):
                if item[field] is not None:
                    item[field] = str(item[field]).strip()
            for field in ("model","description","note"):
                item[field] = item[field] or ""
            if decision == EXPORT and engineer == CLARIFY:
                raise ValueError("Сначала разрешите уточнение или удержите карточку: " + rid)
            if decision == EXPORT:
                q = item["quantity"]
                if not item["name"] or not item["unit"] or type(q) not in (int,float) or not math.isfinite(q) or q < 0:
                    raise ValueError("Для выгрузки нужны название, количество и единица: " + rid)
                records.append(item)
            changes = {k:{"before":old.get(k),"after":v} for k,v in item.items() if old.get(k)!=v}
            audit[rid] = dict(previous=previous,decision=decision,engineer=engineer,reason=reason,changes=changes)
        if audit.keys() != entries.keys():
            raise ValueError("В книге потеряны строки. Для исключения укажите решение в строке.")
        if any(row[1] not in audit for row in book["Версия"].iter_rows(min_row=2,values_only=True)):
            raise ValueError("В книге потеряны дополнительные позиции")
        return records, audit
    finally:
        book.close()


def run(args, log):
    from itp import save
    baseline, images = collect(args)
    path = args.review or args.out / f"registry-{args.engine}.xlsx"
    if args.command == "prepare-review":
        overrides = read_reference(args.reference, baseline, images) if args.reference else None
        make_book(path, args.out, baseline, images, overrides)
    else:
        items, decisions = finalize(path, baseline, images)
        save(args.out/f"reviewed-audit-{args.engine}.json", decisions)
        save(args.out/f"reviewed-inventory-{args.engine}.json", items)
    log.event("registry", rows=len(baseline), workbook=str(path))
