"""Отображаемое имя аккаунта: общее правило для сайта и бота."""
import unittest

from app.services.accounts import AccountError, display_name


class DisplayNameTest(unittest.TestCase):
    def test_spaces_are_collapsed(self):
        self.assertEqual(display_name("  Иван   Петров \n"), "Иван Петров")

    def test_empty_resets_to_login(self):
        self.assertIsNone(display_name("   "))
        self.assertIsNone(display_name(""))

    def test_length_limits(self):
        with self.assertRaises(AccountError):
            display_name("И")
        with self.assertRaises(AccountError):
            display_name("а" * 101)
        self.assertEqual(display_name("Ян"), "Ян")

    def test_control_characters_rejected(self):
        with self.assertRaises(AccountError):
            display_name("Иван‮Петров")  # смена направления текста — подмена имени
        with self.assertRaises(AccountError):
            display_name("Иван\x00")

    def test_html_is_kept_as_text(self):
        # Экранирование — при выводе (шаблоны, esc в боте); само имя не портим
        self.assertEqual(display_name("<b>Сервис</b>"), "<b>Сервис</b>")


if __name__ == "__main__":
    unittest.main()
