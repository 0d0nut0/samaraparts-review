"""Разбор поискового запроса: раскладка, слитное написание, бренды кириллицей."""
import unittest

from app.services.search import parse


class SearchParseTest(unittest.TestCase):
    def test_cyrillic_lookalikes_in_model_numbers(self):
        self.assertEqual(parse("самсунг а51 дисплей")["latin"], ["a51"])  # «а» набрана в русской раскладке
        self.assertEqual(parse("realme с67 акб")["latin"], ["realme", "c67"])

    def test_glued_model_and_number(self):
        self.assertEqual(parse("iphone11 акб")["latin"], ["iphone", "11"])
        self.assertEqual(parse("redmi9a")["latin"], ["redmi", "9a"])
        self.assertEqual(parse("11pro")["latin"], ["11", "pro"])
        self.assertEqual(parse("n975f")["latin"], ["n975f"])  # короткие коды моделей не режем

    def test_brand_synonyms_are_not_stemmed(self):
        self.assertEqual(parse("редми ноут 8")["cyr"], ["редми", "ноут"])
        self.assertEqual(parse("сяоми")["cyr"], ["сяоми"])

    def test_part_words_are_still_stemmed(self):
        self.assertEqual(parse("honor 10i дисплей в рамке")["cyr"], ["диспл", "рамк"])


if __name__ == "__main__":
    unittest.main()
