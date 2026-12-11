import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch

from inventory import build


class ComponentBuildTest(unittest.TestCase):
    def test_missing_unit_keeps_name_and_opt_in_count_inference_is_traceable(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            (out/"pages").mkdir()
            header=dict(row=1,description="Наименование",position="Поз.",quantity_raw="Кол-во",
                        unit="",model="",note="")
            component=dict(row=2,description="Модуль управления",position="X1",quantity_raw="1",
                           unit="",model="",note="")
            page=dict(file="input.pdf",sha256="a"*64,page=1,status="ok",
                      columns=["position","description","quantity_raw"],rows=[header,component])
            path=out/"pages"/f"{'a'*64}-1-paddle-216-1.json"
            path.write_text(json.dumps(page),encoding="utf8")
            original=path.read_bytes()
            args=Namespace(out=out,engine="paddle",dpi=216,revision=1,review=None,
                           model="test",pages=None,infer_component_units=False)
            session=MagicMock()
            session.__enter__.return_value=session
            session.get.return_value.json.return_value={"models":[dict(name="test",digest="digest")]}
            parsed=dict(name="Модуль управления",name_quote="Модуль управления",fields=[],uncertain=[])
            with (
                patch("inventory.requests.Session",return_value=session),
                patch("inventory.parse_description",return_value=parsed),
                patch.dict("os.environ",{"ITP_LOCAL_LLAMA_URL":""}),
            ):
                build(args,MagicMock())
                audit=json.loads((out/"audit-paddle.json").read_bytes())
                self.assertEqual(audit["dispositions"],dict(exported=0,held=1,skipped=1))
                held=audit["rows"][1]
                self.assertEqual(held["candidate"]["name"],"Модуль управления")
                self.assertEqual(held["reason"],"required fields need review: unit")
                args.infer_component_units=True
                build(args,MagicMock())
            items=json.loads((out/"inventory-paddle.json").read_bytes())
            self.assertEqual(len(items),1)
            self.assertEqual(items[0]["unit"],"шт.")
            self.assertEqual(items[0]["unit_source"]["method"],"inferred_component_count")
            self.assertEqual(items[0]["description"],component["description"])
            self.assertEqual(path.read_bytes(),original)
