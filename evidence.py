"""OCR evidence outside itemised tables, scoped to the same PDF."""
import re
import json
from pathlib import Path

from PIL import Image


EXTRA_HEAD = ("SHA-256 PDF","Страница источника","ID строки спецификации","Название свойства",
              "Значение","Единица","Цитата","Решение")


NEW_HEAD=("SHA-256 PDF","Страница","Идентификатор на странице","Исходное описание","Наименование",
          "Модель","Количество","Единица","Решение")


def selected_entries(path,sheet_name,header):
    from openpyxl import load_workbook
    if not path.exists():
        return []
    wb=load_workbook(path,read_only=True)
    try:
        if sheet_name not in wb:
            return []
        rows=iter(wb[sheet_name].values)
        if tuple(next(rows)) != header:
            raise ValueError("Изменены заголовки листа "+sheet_name)
        return [tuple(r[:len(header)])+(None,)*max(0,len(header)-len(r))
                for r in rows if any(v is not None for v in r)]
    finally:
        wb.close()


def literal_row(sheet, values, link_index=None, link=None):
    from openpyxl.cell import WriteOnlyCell
    cells=[]
    for i,v in enumerate(values):
        cell=WriteOnlyCell(sheet,value=v)
        if isinstance(v,str):
            cell.data_type="s"
        if i==link_index and link:
            cell.hyperlink=link
            cell.style="Hyperlink"
        cells.append(cell)
    sheet.append(cells)


class ProjectEvidence:
    def __init__(self, paths, workbook, edits_path):
        self.out = paths[0].parent.parent
        self.pages={}
        self.seen=set()
        self.sheet=workbook.create_sheet("Дополнения")
        self.sheet.append(EXTRA_HEAD)
        self.edits=selected_entries(edits_path,"Дополнения",EXTRA_HEAD)
        new_sheet=workbook.create_sheet("Новые позиции")
        new_sheet.append(NEW_HEAD)
        entered=selected_entries(edits_path,"Новые позиции",NEW_HEAD)
        known=set()
        self.new_items=[]
        self.files={}
        self.locations={}
        self.active_doc=None
        self.active_pages=[]
        self.model_matches={}
        for entry in entered:
            sha,n,pos,desc,name,model,qty,unit,decision=entry
            k=(sha,n,str(pos))
            if k in known:
                raise ValueError("Повторный идентификатор на листе Новые позиции")
            known.add(k)
            literal_row(new_sheet,entry)
            if decision not in (None,"","применить","пропустить"):
                raise ValueError("Неизвестное решение на листе Новые позиции")
            if decision=="применить":
                if not all(isinstance(v,str) and v.strip() for v in (desc,name,unit)) or pos in (None,""):
                    raise ValueError("Для новой позиции обязательны идентификатор, описание, наименование и единица")
                if not re.fullmatch(r"\d+(?:[.,]\d+)?",str(qty)):
                    raise ValueError("Некорректное количество новой позиции")
                self.new_items.append(dict(name=name,model=str(model or ""),description=desc,
                    characteristics={},unit=unit,quantity=float(str(qty).replace(",",".")),quantity_raw=str(qty),
                    note="",system=None,source=dict(sha256=sha,page=n,position=str(pos),method="operator")))
        self.sheet.freeze_panes="D2"
        context=workbook.create_sheet("Материалы")
        context.append(("PDF","Страница","Скан","Текст OCR","SHA-256 PDF"))
        context.column_dimensions["D"].width=95
        for path in paths:
            p=json.loads(path.read_bytes())
            e=p.get("evidence")
            if e is None:
                continue
            self.pages.setdefault(p["sha256"],{})[p["page"]]=e["image"]
            self.locations.setdefault(p["sha256"],[]).append(path)
            self.files[p["sha256"]]=p["file"]
            lines=e["lines"]
            for i,line in enumerate(lines,1):
                m=re.search(r"(?<!\w)(\d+(?:[.,]\d+)?)\s*(шт|компл)\b",line,re.I)
                key=(p["sha256"],p["page"],str(i))
                if m and key not in known:
                    literal_row(new_sheet,[*key,line,None,None,m[1],m[2],None])
            # Keep even empty or lengthy pages visible and within Excel's cell size.
            text="\n".join(lines) or "Текст не распознан — проверьте изображение"
            for i in range(0,len(text),30000):
                literal_row(context,[p["file"],p["page"],"Открыть",text[i:i+30000],p["sha256"]],
                            2,(self.out/e["image"]).resolve().as_uri())
        self.by_row={}
        for entry in self.edits:
            sha,n,rid,key,value,unit,quote,decision=entry
            if decision not in (None,"","применить","пропустить"):
                raise ValueError("Неизвестное решение на листе Дополнения")
            if decision=="применить":
                if n not in self.pages.get(sha,{}) or not str(rid).startswith(str(sha)+":"):
                    raise ValueError("Дополнение ссылается на другой документ или страницу")
                if not isinstance(key,str) or not key.strip() or type(value) not in (str,int,float) or value=="" or not isinstance(unit,(str,type(None))) or not isinstance(quote,str) or not quote.strip():
                    raise ValueError("Для дополнения нужны название, значение и цитата")
                self.by_row.setdefault(rid,[]).append(entry)
            literal_row(self.sheet,entry)
            self.seen.add((sha,n,rid))
        self.applied=set()

    def attach(self,item,rid):
        sha=item["source"]["sha256"]
        if self.active_doc!=sha:
            self.active_doc=sha
            self.active_pages=[]
            self.model_matches={}
            for path in self.locations.get(sha,[]):
                data=json.loads(path.read_bytes())
                self.active_pages.append((data["page"],data["evidence"]))
        model=item["model"]
        if model not in self.model_matches:
            self.model_matches[model]=related_pages(self.active_pages,model)
        matches=self.model_matches[model]
        for m in matches:
            k=(sha,m["page"],rid)
            if k not in self.seen:
                literal_row(self.sheet,[sha,m["page"],rid,None,None,None,m["text"],None])
                self.seen.add(k)
        for entry in self.by_row.get(rid,[]):
            _,n,_,key,value,unit,quote,_=entry
            # Attributes from another sheet never change the number of installed units.
            item["characteristics"][key]={"value":value,"unit":unit or "","quote":quote,
                                         "source_page":n,"fragment":self.pages[sha][n]}
            self.applied.add(rid)

    def validate(self):
        if self.by_row.keys()-self.applied:
            raise ValueError("На листе Дополнения указан отсутствующий ID позиции")
        for item in self.new_items:
            source=item["source"]
            e=self.pages.get(source["sha256"],{}).get(source["page"])
            if not e:
                raise ValueError("Новая позиция ссылается на отсутствующий лист")
            source.update(file=self.files[source["sha256"]],fragment=e)


def page_evidence(image, reader, out, key):
    preview = image.copy()
    preview.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    rel = Path("context") / (key + ".png")
    dest = out / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    preview.save(dest)
    # Reconstruct reading lines without flattening the page into one paragraph.
    bands = []
    for x, y, word in sorted(reader.words(preview, "11"), key=lambda token: token[1]):
        if not bands or y - bands[-1][0] > 7:
            bands.append((y, []))
        bands[-1][1].append((x, word))
    lines = [" ".join(word for _, word in sorted(words)) for _, words in bands]
    return {"image":rel.as_posix(), "lines":lines}


def related_pages(pages, model):
    text = str(model).strip()
    if len(text)<5 or not re.search(r"\d",text) or not re.search(r"[^\W\d_]",text):
        return []
    pattern=re.compile(r"(?<!\w)"+re.escape(text)+r"(?![\w/-])",re.I)
    matches=[]
    for page, evidence in pages:
        lines=evidence["lines"]
        for i,line in enumerate(lines):
            if pattern.search(line):
                matches.append(dict(page=page,fragment=evidence["image"],
                                    text="\n".join(lines[max(0,i-1):i+2])))
    return matches
