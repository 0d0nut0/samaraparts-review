"""Политика конфиденциальности в Word (docs/privacy_policy.docx) — из того же текста, что страница /privacy (app/legal.py).

python -m scripts.build_privacy_docx      (нужен python-docx: pip install -r requirements-dev.txt)
"""
from pathlib import Path

from docx import Document
from docx.shared import Pt

from app import legal
from app.shop_info import SHOP

TARGET = Path(__file__).resolve().parent.parent / "docs" / "privacy_policy.docx"


def main() -> None:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(12)
    doc.add_heading("Политика обработки персональных данных", level=0)
    doc.add_paragraph(f"{SHOP['seller']}, ИНН {SHOP['inn']}, ОГРНИП {SHOP['ogrnip']}")
    for title, blocks in legal.sections():
        doc.add_heading(title, level=1)
        for block in blocks:
            if isinstance(block, str):
                doc.add_paragraph(block)
            else:
                for item in block:
                    doc.add_paragraph(item, style="List Bullet")
    doc.add_heading("Согласие на обработку персональных данных (текст у форм)", level=1)
    doc.add_paragraph(legal.consent_text())
    doc.save(TARGET)
    print(f"Сохранено: {TARGET}")


if __name__ == "__main__":
    main()
