import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from registry import ACCEPT, EXPORT, WAIT, finalize, make_book, read


class RegistryTest(unittest.TestCase):
    def test_reviewed_source_matches_transcription(self):
        root = Path(__file__).parent
        result = root/"output/acceptance/reviewed-inventory-tesseract.json"
        if not result.is_file():
            self.skipTest("Требуется результат finalize для основной партии")
        reference = read(root/"examples/source-reference.json")
        items = read(result)
        actual = {(i["source"]["page"],i["source"]["row"]):i for i in items}
        expected = {(r["page"],r["row"]):r for r in reference["rows"] if not r.get("hold")}
        self.assertEqual(len(actual), len(items))
        self.assertEqual(actual.keys(),expected.keys())
        for key, row in expected.items():
            item = actual[key]
            self.assertEqual(item["source"]["sha256"],reference["sha256"])
            self.assertEqual(item["source"]["position"],row["position"])
            for field in ("name","model","quantity","unit"):
                self.assertEqual(item[field],row[field],(key,field))
            self.assertEqual(item["characteristics"].keys(),row["characteristics"].keys())
            for name, prop in row["characteristics"].items():
                for field, value in prop.items():
                    self.assertEqual(item["characteristics"][name][field],value,(key,name,field))

    def test_edit_exported_fields_and_property_then_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            s = dict(sha256="f"*64,file="ИТП.pdf",page=26,row=1,position="0",fragment="scan.png")
            rid = f"{s['sha256']}:26:1"
            item = dict(name="Шоровой кран",model="Temper",quantity=2,unit="шт.",
                        description="Шоровой кран, Ры40",system=None,note="",source=s,
                        characteristics={"Размер":{"value":40,"unit":"","quote":"Ры40"}})
            base = {rid:(item,EXPORT,"Обязательные поля заполнены")}
            path = folder/"review.xlsx"
            make_book(path,folder,base,{})
            records, audit = finalize(path,base,{})
            self.assertEqual(records,[item])
            self.assertEqual(audit[rid]["engineer"],WAIT)
            book = load_workbook(path)
            cards, props = book.worksheets[:2]
            cards["E2"],cards["F2"],cards["N2"] = "01","Шаровой кран",ACCEPT
            props["C2"],props["F2"] = "Номинальное давление","Ру40"
            book.save(path)
            book.close()
            records, audit = finalize(path,base,{})
            self.assertEqual(records[0]["source"]["position"],"01")
            self.assertEqual(records[0]["name"],"Шаровой кран")
            self.assertEqual(records[0]["characteristics"],
                             {"Номинальное давление":{"value":40,"unit":"","quote":"Ру40"}})
            self.assertEqual(audit[rid]["engineer"],ACCEPT)
            self.assertEqual(audit[rid]["changes"]["name"]["before"],"Шоровой кран")
            self.assertEqual((records,audit),finalize(path,base,{}))
            with self.assertRaisesRegex(ValueError,"другой сборке"):
                finalize(path,{}, {})
