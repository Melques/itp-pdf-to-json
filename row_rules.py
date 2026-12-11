"""Interpret table roles and measurement evidence without discarding source text."""
import re


def compact(text):
    text=text.translate(str.maketrans({"a":"а","p":"р","y":"у","o":"о","c":"с","e":"е",
                                      "A":"А","P":"Р","Y":"У","O":"О","C":"С","E":"Е"}))
    return re.sub(r"[^а-яёa-z0-9]", "", text.casefold())


def structural_reason(row):
    description=compact(row["description"])
    quantity=compact(row["quantity_raw"])
    if not row["quantity_raw"] and any(compact(row.get(k,"")).startswith("примечание")
                                        for k in ("description","model","note")):
        return "table note"
    if description in ("наименование","наименованиеитехническаяхарактеристика","характеристиканаименованиеитехническая") and quantity in ("кол","колво","количество"):
        return "printed column header"
    if not row["quantity_raw"] and not row["unit"] and not row["model"]:
        if description.startswith(("примечание","комплектациящитауправления")):
            return "table title or note"
        if description in ("оборудование","арматура","apматypa","детали","изоляция",
                           "трубопроводы","трудопрободы","защитныесредства",
                           "первичныйзапасматериалов","знакибезопасности","допматериалы",
                           "приборыиоборудование","кабелиипровода","материалыдляпроводок",
                           "закладныедеталидлякип","показывающиеприборыдлясправки",
                           "показывающиепридорыдлясправки"):
            return "section heading"
    return None


def unit_evidence(row, columns, infer_counts=False):
    """Return (unit, method, quote). Inferred piece counts require an explicit opt-in."""
    text=row["description"]
    # A pack size or fractional count needs an operator to identify the purchasing unit.
    packaged=bool(re.search(r"\(\s*\d+\s*шт|шт\s*/\s*ролл",text,re.I))
    units={"шт":"шт.","кг":"кг","м":"м","m":"м","м.п":"м"}
    matches=re.findall(r"\(\s*(шт\.?|кг|м\.?|m|м\.п\.?)\s*\)",text,re.I)
    found={units[m.lower().rstrip(".")] for m in matches}
    if len(found)==1 and not packaged:
        unit=found.pop()
        if unit=="шт." and not re.fullmatch(r"\d+\s*\*?",row["quantity_raw"].strip()):
            return None
        return unit,"description",matches[0]
    # The noun and a whole-number quantity express a count of discrete components.
    if (infer_counts and "quantity_raw" in columns and not row["unit"].strip() and not packaged
            and re.fullmatch(r"\d+\s*\*?",row["quantity_raw"].strip())):
        nouns=("модуль","термодатчик","клапан","регулятор","насос","преобразователь",
               "устройство","реле","расходомер","блок","щит","манометр","термометр",
               "корпус","разъем","разъём","контактор","контакт","таймер","перекл",
               "автомат","авт","шина","лампа","держатель","зажим","решетка","решётка",
               "бирка","сальник","блоки")
        words=re.findall(r"[а-яё]+",text.casefold())
        if any(word in nouns for word in words[:6]):
            return "шт.","inferred_component_count",text
    return None


def page_rows(page):
    """Keep raw rows immutable and carry group descriptions to dimension-only continuations."""
    columns=page.get("columns") or []
    missing_unit=bool(columns) and "unit" not in columns
    position_key=None
    if columns and columns[0].startswith("column_"):
        if any("поз" in compact(r.get(columns[0],"")) for r in page["rows"]):
            position_key=columns[0]
    group=None
    after_note=False
    result=[]
    for raw in page["rows"]:
        row=dict(raw)
        if position_key:
            row["position"]=raw.get(position_key,"")
        row["_original"]=raw
        row["_structural_reason"]=structural_reason(row)
        if missing_unit and compact(row["description"]) in ("щитуправления","шитуправления") and not row["quantity_raw"]:
            row["_structural_reason"]="assembly heading"
        if missing_unit and after_note and not re.fullmatch(r"\d+(?:[.,]\d+)?\s*\*?",row["quantity_raw"].strip()):
            row["_structural_reason"]="footer below table footnote"
        if missing_unit and re.match(r"^\s*\*\s*[-–—]?\s*учтено",row["description"],re.I):
            after_note=True
            row["_structural_reason"]="table footnote"
        description=row["description"]
        dimension_only=re.match(r"^\s*[ДD][уy]\s*\d",description,re.I)
        if (dimension_only or (not description and row["quantity_raw"])) and group:
            row["_context"]=group
        if description and not row["quantity_raw"] and not row["unit"] and not row["_structural_reason"]:
            group=raw
        elif row["_structural_reason"]:
            group=None
        result.append(row)
    # Standalone text immediately followed by dimension-only rows is a shared product description.
    parents={r["_context"]["row"] for r in result if r.get("_context")}
    for row in result:
        if row["row"] in parents:
            row["_structural_reason"]="shared description for following dimension rows"
    return result
