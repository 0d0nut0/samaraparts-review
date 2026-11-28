import os
from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()

class Settings(BaseSettings):
    DATABASE_URL: str
    REDIS_URL: str
    SECRET_KEY: str
    ENV: str = "dev"
    HTTPS_ONLY: bool = False
    ALLOWED_HOSTS: str = ""  # comma-separated exact additional hostnames
    MAINTENANCE_FILE: str = 'var/catalog-rebuild.flag'

    # Обмен с 1С по протоколу CommerceML («Обмен с сайтами» в УТ 11). Выключен, пока не настроен узел в 1С.
    ONEC_EXCHANGE_ENABLED: bool = False
    ONEC_EXCHANGE_LOGIN: str = ""         # логин/пароль, которые указываются в узле обмена в 1С
    ONEC_EXCHANGE_PASSWORD: str = ""
    ONEC_PRICE_TYPE_BASE: str = "Розничная"  # наименование вида цены 1С → our_base
    ONEC_PRICE_TYPE_OPT: str = "Оптовая"     # → our_opt
    ONEC_PRICE_TYPE_PURCHASE: str = "Закупочная"
    ONEC_DEFAULT_CITY_ID: int | None = None  # склад сайта для остатков без разбивки по складам 1С
    ONEC_STAGE_PRODUCT_PHOTOS: bool = False
    ONEC_UPLOAD_DIR: str = "var/1c_exchange"
    ONEC_FILE_LIMIT: int = 50 * 1024 * 1024  # максимальный размер части файла от 1С
    MOBA_SNAPSHOT_PATH: str = "var/prices/latest.json"
    # Verified supplier bindings are refreshed by the 1C-first publication worker.
    COMPETITIVE_PRICING_ENABLED: bool = False
    COMPETITOR_FEED_URL: str = ""
    MOBA_AUTO_PRICING_ENABLED: bool = False
    # Private buying tariff; no configured account means no SuperOPT access.
    SUPER_OPT_OWNER_USER_ID: int | None = None
    ONEC_IDENTITY_QUARANTINE_LIMIT: int = 5
    MOBA_HTTP_PROXY: str = ""
    ONEC_CATALOG_MAP: str = "var/onec_catalog_map.json"
    ONEC_IMPORT_STOCKS: bool = True
    ONEC_SOURCE_ONLY: bool = False
    # Extra 1C role required; product name changes are blocked until tested.
    ONEC_CATALOG_WRITE_ENABLED: bool = False
    EXCEL_PRICES_WRITE_ENABLED: bool = False
    EXCEL_MOBA_MAX_AGE_HOURS: int = 48
    ONEC_ODATA_URL: str = ""
    ONEC_ODATA_LOGIN: str = ""
    ONEC_ODATA_PASSWORD: str = ""

    # Публичный адрес сайта (ссылки в Telegram, sitemap, canonical): https://parts.example.ru
    GOOGLE_SITE_VERIFICATION: str = ""
    YANDEX_SITE_VERIFICATION: str = ""
    INDEXNOW_KEY: str = ""
    SITE_URL: str = "http://localhost:8000"

    # Письма подтверждения регистрации. 587 — STARTTLS, 465 — SMTP_SSL.
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""
    SMTP_SSL: bool = False
    SMTP_STARTTLS: bool = True
    SMTP_TIMEOUT: int = 15
    REGISTRATION_EMAIL_ENABLED: bool = True

    # Bank details supplied and verified by accounting for the payment invoice.
    INVOICE_BANK_NAME: str = ""
    INVOICE_BANK_BIK: str = ""
    INVOICE_BANK_ACCOUNT: str = ""
    INVOICE_BANK_CORR_ACCOUNT: str = ""
    INVOICE_TAX_LABEL: str = ""

    SAMARA_PHONE: str = ""
    KAZAN_PHONE: str = ""

    # Telegram-бот работает на той же базе, что и сайт (python -m app.bot)
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_BOT_USERNAME: str = ""      # без @ — для ссылок t.me/<бот>?start=…
    TELEGRAM_API_URL: str = ""           # только для тестов: свой сервер вместо api.telegram.org

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()

# Backward compatible constants
DATABASE_URL = settings.DATABASE_URL
REDIS_URL = settings.REDIS_URL
SECRET_KEY = settings.SECRET_KEY
ENV = settings.ENV
HTTPS_ONLY = settings.HTTPS_ONLY
