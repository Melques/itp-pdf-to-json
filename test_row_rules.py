import unittest

from row_rules import page_rows, unit_evidence


def row(number, description, quantity="", unit=""):
    return dict(row=number,description=description,quantity_raw=quantity,unit=unit,model="",position="")


class RowRulesTest(unittest.TestCase):
    def test_explicit_units_do_not_confuse_pack_sizes(self):
        self.assertEqual(unit_evidence(row(1,"Крепеж (кг)","0,5"),[]),("кг","description","кг"))
        self.assertEqual(unit_evidence(row(1,"Кабель-канал (м)","6"),[])[0],"м")
        self.assertIsNone(unit_evidence(row(1,"Маркер (шт.) 1000шт/ролл","0,4"),[]))
        self.assertIsNone(unit_evidence(row(1,"Хомут (100шт)","1"),[],True))

    def test_count_inference_is_opt_in_and_excludes_wires(self):
        columns=["position","description","quantity_raw"]
        module=row(1,"Модуль управления","1")
        self.assertIsNone(unit_evidence(module,columns))
        self.assertEqual(unit_evidence(module,columns,True)[0],"шт.")
        self.assertIsNone(unit_evidence(row(2,"Провод ПВ-3","20"),columns,True))
        self.assertEqual(unit_evidence(module,columns+["unit"],True)[0],"шт.")
        self.assertIsNone(unit_evidence(row(1,"Модуль","1","???"),columns,True))

    def test_header_and_context_preserve_original_rows(self):
        header=row(1,"Наименование","Кол-во")
        group=row(2,"Цилиндры из каменной ваты, толщина 30 мм")
        detail=row(3,"Ду50 L=1200 mm","18","шт.")
        original=dict(detail)
        result=page_rows(dict(columns=["position","description","quantity_raw","unit"],rows=[header,group,detail]))
        self.assertEqual(result[0]["_structural_reason"],"printed column header")
        self.assertEqual(result[1]["_structural_reason"],"shared description for following dimension rows")
        self.assertEqual(result[2]["_context"],group)
        self.assertEqual(detail,original)

    def test_parent_model_and_empty_child_description_are_retained(self):
        group=row(1,"Маты прошивные из каменной ваты")
        group["model"]="ТЕХНО 80 ФА"
        child=row(2,"","2","шт.")
        child["model"]="2400 мм × 1200 мм"
        result=page_rows(dict(columns=["description","model","unit","quantity_raw"],rows=[group,child]))
        self.assertEqual(result[1]["_context"]["model"],group["model"])
        self.assertEqual(result[0]["_structural_reason"],"shared description for following dimension rows")

    def test_stamp_date_below_footnote_is_not_equipment(self):
        note=row(1,"* - учтено в АТМ.С")
        stamp=row(2,"Mb!","18. 08. 2025")
        result=page_rows(dict(columns=["position","description","quantity_raw"],rows=[note,stamp]))
        self.assertEqual(result[1]["_structural_reason"],"footer below table footnote")
