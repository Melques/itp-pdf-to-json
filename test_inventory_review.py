"""A disputed numeric OCR value must be held until an operator resolves it."""
import json
import tempfile
import sqlite3
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch
from openpyxl import load_workbook

from inventory import build, parse_description


class ReviewGateTest(unittest.TestCase):
    def test_transient_model_error_retries_without_changing_model(self):
        import requests
        failed = requests.Response()
        failed.status_code = 500
        failed._content = b'{"error":"model failed to load"}'
        good = requests.Response()
        good.status_code = 200
        parsed = dict(name="Valve", name_quote="Valve", fields=[], uncertain=[])
        good._content = json.dumps({"message": {"content": json.dumps(parsed)}}).encode()
        session = MagicMock()
        session.post.side_effect = [failed, good]
        log = MagicMock()
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE interpretations(id TEXT PRIMARY KEY,result TEXT)")
            with patch("inventory.time.sleep"), patch.dict("os.environ", {"ITP_LOCAL_LLAMA_URL": ""}):
                result = parse_description(session, db, "http://127.0.0.1:11434", "test-model",
                                           "digest", dict(description="Valve", model="", note=""), log)
            self.assertEqual(result, parsed)
            self.assertEqual(session.post.call_count, 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM interpretations").fetchone()[0], 1)
            self.assertTrue(all(c.kwargs["json"]["model"] == "test-model" for c in session.post.call_args_list))
            self.assertEqual(log.event.call_args_list[0].args[0], "qwen_retry")

    def test_numeric_but_disputed_quantity_is_not_exported(self):
        Path("tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir="tmp") as directory:
            out = Path(directory)
            (out / "pages").mkdir()
            row = dict(position="23", description="Отборное устройство", model="1,6-80У",
                       code="", supplier="", unit="шт.", quantity_raw="47*", mass="", note="",
                       row=2, review_required={"quantity": "Спорное исправление 4 / 7*"})
            page = dict(file="input.pdf", sha256="a" * 64, page=31, status="ok", rows=[row])
            (out / "pages" / (("a" * 64) + "-31-paddle-216-2.json")).write_text(
                json.dumps(page), encoding="utf-8")
            session = MagicMock()
            session.get.return_value.json.return_value = {
                "models": [{"name": "test-model", "digest": "test-digest"}]}
            session.__enter__.return_value = session
            args = Namespace(out=out, engine="paddle", dpi=216, revision=2, review=None,
                             model="test-model", pages=None)
            with patch("inventory.requests.Session", return_value=session), \
                    patch("inventory.parse_description") as parse, \
                    patch.dict("os.environ", {"ITP_LOCAL_LLAMA_URL": ""}):
                build(args, MagicMock())
            parse.assert_called_once()
            self.assertEqual(json.loads((out / "inventory-paddle.json").read_bytes()), [])
            audit = json.loads((out / "audit-paddle.json").read_bytes())
            self.assertEqual(audit["held"], 1)
            self.assertIn("quantity", audit["rows"][0]["reason"])
            workbook = load_workbook(out / "review-paddle.xlsx")
            for cells in workbook["Проверка"].iter_rows(min_row=2):
                if cells[6].value == "quantity":
                    cells[8].value = 7
            workbook.save(out / "review-paddle.xlsx")
            workbook.close()
            parsed = dict(name=row["description"], name_quote=row["description"],
                          fields=[], uncertain=[])
            with patch("inventory.requests.Session", return_value=session), \
                    patch("inventory.parse_description", return_value=parsed), \
                    patch.dict("os.environ", {"ITP_LOCAL_LLAMA_URL": ""}):
                build(args, MagicMock())
            items = json.loads((out / "inventory-paddle.json").read_bytes())
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["quantity"], 7)
            self.assertEqual(items[0]["quantity_raw"], "47*")
            # A later OCR result accepts spacing before a footnote marker and
            # must not inherit the operator's correction for the old content.
            row.pop("review_required")
            row["quantity_raw"] = "3 *"
            (out / "pages" / (("a" * 64) + "-31-paddle-216-2.json")).write_text(
                json.dumps(page), encoding="utf-8")
            with patch("inventory.requests.Session", return_value=session), \
                    patch("inventory.parse_description", return_value=parsed), \
                    patch.dict("os.environ", {"ITP_LOCAL_LLAMA_URL": ""}):
                build(args, MagicMock())
            items = json.loads((out / "inventory-paddle.json").read_bytes())
            self.assertEqual(items[0]["quantity"], 3)
            self.assertEqual(items[0]["quantity_raw"], "3 *")


if __name__ == "__main__":
    unittest.main()
