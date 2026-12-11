import unittest
import json
import tempfile
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch

from engineering import characteristic_issue, compare, parameters, review_reason
from inventory import interpretation, build


class EngineeringTest(unittest.TestCase):
    def test_parameter_markers_preserve_type_and_values(self):
        self.assertEqual(parameters("t150 °C, Ду50, Ру16, δ=3 мм, L=100 мм"),{
            "температура":[150.0],"диаметр":[50.0],"номинальное давление":[16.0],
            "толщина":[3.0],"длина":[100.0]})
        self.assertEqual(parameters("PN16, DN50, Ø80, t=-20°C"),{
            "номинальное давление":[16.0],"диаметр":[50.0,80.0],"температура":[-20.0]})

    def test_disagreement_needs_two_variants_and_is_not_a_correction(self):
        original="1150°C, 080 мм, 1100 мм"
        readings=["t150°C, Ø80 мм, L=100 мм"]*2
        issues=compare(original,readings)
        self.assertEqual({i["parameter"] for i in issues},{"температура","диаметр","длина"})
        self.assertEqual(compare(original,readings[:1]),[])
        self.assertEqual(compare("t150°C",["+150°C","150 °С"]),[])
        with self.assertRaises(ValueError):
            review_reason(dict(description=original,issues=issues),"modified")

    def test_pressure_cannot_be_exported_as_size(self):
        self.assertTrue(characteristic_issue("Размеры","Ры40"))
        self.assertIsNone(characteristic_issue("Давление","PN16"))
        result=dict(name="Кран",name_quote="Кран",fields=[
            dict(key="Размеры",value=40,unit="",quote="Ру40")])
        _,attrs,issues=interpretation(result,"Кран Ру40")
        self.assertEqual(attrs,{})
        self.assertIn("attribute:Размеры",issues)
        self.assertEqual(parameters("Ру1б"),{})

    def test_build_holds_an_ocr_disagreement_even_when_required_values_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            (out/"pages").mkdir()
            row=dict(row=1,position="1",description="Кран DN50",model="",note="",
                     quantity_raw="2",unit="шт.")
            sha="a"*64
            page=dict(file="test.pdf",sha256=sha,page=1,status="ok",rows=[row])
            (out/"pages"/f"{sha}-1-paddle-216-1.json").write_text(json.dumps(page),encoding="utf8")
            report=out/"checks.json"
            report.write_text(json.dumps(dict(rows=[dict(id=f"{sha}:1:1",description=row["description"],
                issues=[dict(parameter="диаметр",original=[50],candidate=[80])])])),encoding="utf8")
            args=Namespace(out=out,engine="paddle",dpi=216,revision=1,review=None,
                           model="test",pages=None,engineering_checks=report)
            session=MagicMock()
            session.__enter__.return_value=session
            session.get.return_value.json.return_value={"models":[dict(name="test",digest="model")]}
            with patch("inventory.requests.Session",return_value=session), patch("inventory.parse_description") as model, patch.dict("os.environ",{"ITP_LOCAL_LLAMA_URL":""}):
                build(args,MagicMock())
            model.assert_called_once()
            self.assertEqual(json.loads((out/"inventory-paddle.json").read_bytes()),[])
            self.assertEqual(json.loads((out/"audit-paddle.json").read_bytes())["held"],1)
