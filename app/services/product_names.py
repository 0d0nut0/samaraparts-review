"""Owner-approved display labels, independent of supplier matching identity."""
import re


def clean_product_name(name):
    battery_iphone = bool(re.search(r'(?:аккумулятор|акб).*iphone', name, re.I))
    name = re.sub(r'\([^)]*(?:снят|перекле|заменили|заменён|заменен|new\s+glass)[^)]*\)', '', name, flags=re.I)
    name = re.sub(r'\b(?:сняты[йе]|снята[я]|переклеен+[ыа][йяе]|переклееный)\b\s*', '', name, flags=re.I)
    name = re.sub(r'\bOR(?:100%?)?(?!\w)', 'Премиум' if battery_iphone else 'OR', name, flags=re.I)
    name = re.sub(r'\(\s*\)', '', name)
    return re.sub(r'\s+', ' ', name).strip(' -')
