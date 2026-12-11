import unittest
from unittest.mock import Mock, patch

from PIL import Image

from engines import crosscheck_temperatures, temperature_review


class TemperatureTest(unittest.TestCase):
    def test_confused_prefix_requires_review_without_rewriting_ocr(self):
        for text in ("1150 °C", "1180°С", "1150°C, t200°C"):
            row = dict(description=text)
            self.assertTrue(temperature_review(row))
            self.assertEqual(row["description"],text)
            self.assertIn("name",row["review_required"])
        for text in ("t150 °C", "150°C", "model1150°C", "Ру16"):
            self.assertFalse(temperature_review(dict(description=text)))

    def test_second_reader_preserves_both_readings(self):
        row = dict(description="1150 °C",bbox=[0,0,100,30],row=1)
        image = Image.new("RGB",(100,30),"white")
        with patch("engines.Reader") as reader:
            reader.return_value.words.return_value = [(20,10,"+150"),(40,10,"°C")]
            crosscheck_temperatures(image,[0,100],[row],0,Mock())
        self.assertEqual(row["description"],"1150 °C")
        self.assertEqual(row["description_crosscheck"]["text"],"+150 °C")
        self.assertIn("name",row["review_required"])
