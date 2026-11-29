"""Periodic and on-demand selling-price publication with 1C readback and recovery."""

import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
from sqlalchemy import select, func
from app.config import settings
from app.database import SessionLocal
from app.models import Product, MobaPrice, ProductPriceEvidence, Category
from app.models.stock import Stock
from app.services.competitive_pricing import (
    Offers,
    locked,
    source_for,
    target_price,
    match_offer,
    candidates,
    reviewed_market_ceiling,
    catalogue_price_candidates,
    owner_price_hold,
)
from app.services.onec_lock import sync_lock
from app.services.onec_odata import OneCClient, changed_price_rows
from app.services import sp_offers
from app.services.pricing import selling_price
from app.services.price_policy import validate_snapshot, load_policies
from run_onec_sync import save_private, return_prices

FOLDER = Path("var/competitive-prices")
D = Decimal


def safe_failure_reason(error):
    """Only our fixed validation messages may reach the protected status feed."""
    message = str(error)
    allowed = (
        "Сейчас идёт обмен с 1С;",
        "Предыдущая публикация требует сверки перед следующей записью",
        "Пакет старше суток требует сверки перед повторной записью",
        "Незавершённый пакет конкурентных цен требует сверки pending.json",
        "Неоднозначный тип ОПТ 1С",
        "Неоднозначные розничный тариф или валюта 1С",
        "Разная налоговая база тарифов",
    )
    if isinstance(error, ValueError) and message.startswith(allowed):
        return message[:220]
    return type(error).__name__


def accounting(client):
    opt = [r for r in client.price_types() if r["Description"] in ("ОПТ", "Оптовая")]
    if len(opt) != 1:
        raise ValueError("Неоднозначный тип ОПТ 1С")
    types = client.price_types()
    retail = [r for r in types if r["Description"] in ("Розница", "Розничная")]
    rub = [
        r["Ref_Key"]
        for r in client.rows("Catalog_Валюты", {"$select": "Ref_Key,Code"})
        if r["Code"] == "643"
    ]
    if len(retail) != 1 or len(rub) != 1:
        raise ValueError("Неоднозначные розничный тариф или валюта 1С")
    keys = {
        r["Ref_Key"]: r["Номенклатура_Key"]
        for r in client.rows(
            "Catalog_КлючиАналитикиУчетаНоменклатуры",
            {"$select": "Ref_Key,Номенклатура_Key"},
        )
    }
    sums = defaultdict(lambda: [D(0), D(0)])
    incl = opt[0]["ЦенаВключаетНДС"]
    if incl != retail[0]["ЦенаВключаетНДС"]:
        raise ValueError("Разная налоговая база тарифов")
    for r in client.rows("AccumulationRegister_СебестоимостьТоваров/Balance()"):
        guid = keys.get(r["АналитикаУчетаНоменклатуры_Key"])
        if guid:
            sums[guid][0] += D(str(r["КоличествоBalance"]))
            suffix = "" if incl else "БезНДС"
            sums[guid][1] += D(str(r["Стоимость" + suffix + "Balance"])) + D(
                str(r["ДопРасходы" + suffix + "Balance"])
            )
    costs = {
        g: total / qty for g, (qty, total) in sums.items() if qty > 0 and total > 0
    }
    return (
        costs,
        {"wholesale": opt[0]["Ref_Key"], "retail": retail[0]["Ref_Key"]},
        rub[0],
    )


def sources():
    errors = {}
    mpath = FOLDER / "moba.json"
    try:
        data = json.loads(mpath.read_text())
        validate_snapshot(data)
        if datetime.now(timezone.utc) - datetime.fromisoformat(
            data["fetched_at"]
        ) > timedelta(hours=24):
            raise ValueError("Прайс Moba старше суток")
        if data["source"] != "https://samara.moba.ru":
            raise ValueError("Требуется склад Самары")
    except (OSError, ValueError):
        from scripts.fetch_moba_catalog import collect

        try:
            asyncio.run(
                collect(mpath, FOLDER / "moba-pages", base="https://samara.moba.ru")
            )
            data = json.loads(mpath.read_text())
            validate_snapshot(data)
        except Exception as exc:
            data = {"products": []}
            errors["moba"] = str(exc)[:180]
    regional = []
    regional_catalogue = []
    for row in data["products"]:
        # Owner confirmed 28.11: use the published Samara catalogue quote even
        # when the supplier has no stock. This never changes our own stock.
        reference_row = dict(row, wholesale=row.get("discountPrice"),
                             retail=row.get("price"), vendor="Moba",
                             meta={**row.get("meta", {}), "allow_catalogue_quote": True})
        regional_catalogue.append(reference_row)
        if any(value is not None and D(str(value)) > 0
               for value in (row.get("discountPrice"), row.get("price"))):
            regional.append(reference_row)
    ml = []
    reviewed_quotes = Path("deploy/reviewed_competitor_quotes.json")
    if settings.COMPETITOR_FEED_URL or reviewed_quotes.is_file():
        # Operator feed or manually reviewed quotes; never search-page scraping.
        try:
            feed_path = FOLDER / (
                "quotes-"
                + sha256((settings.COMPETITOR_FEED_URL or "reviewed").encode()).hexdigest()[:12]
                + ".json"
            )
            if not settings.COMPETITOR_FEED_URL:
                feed = json.loads(reviewed_quotes.read_text())
                errors["regional_feed"] = "Вручную проверенные котировки; массовые прайсы Liberti и Профи пока не подключены"
            elif (
                feed_path.exists()
                and datetime.now(timezone.utc).timestamp() - feed_path.stat().st_mtime
                < 3600
            ):
                feed = json.loads(feed_path.read_text())
            else:
                with httpx.Client(timeout=40) as client:
                    response = client.get(settings.COMPETITOR_FEED_URL)
                    response.raise_for_status()
                    if len(response.content) > 20_000_000:
                        raise ValueError("Прайс слишком большой")
                    feed = response.json()
                save_private(feed_path, feed)
            stamp = datetime.fromisoformat(feed["observed_at"])
            if (
                feed.get("currency") != "RUB"
                or feed.get("tax_basis") != "same_as_parts"
            ):
                raise ValueError("Нужно подтверждение валюты и налоговой базы прайса")
            if stamp.tzinfo is None or not timedelta(0) <= datetime.now(
                timezone.utc
            ) - stamp <= timedelta(hours=24):
                raise ValueError("Устаревший прайс конкурентов")
            for row in feed["offers"]:
                try:
                    observed = datetime.fromisoformat(row.get('observed_at', feed['observed_at']))
                    if observed.tzinfo is None or not timedelta(0) <= datetime.now(timezone.utc) - observed <= timedelta(hours=24):
                        continue
                except (ValueError, TypeError):
                    continue
                if (
                    row["vendor"] not in ("Liberti", "Профи", "ML-MOS")
                    or not row.get("article")
                    or not row.get("name")
                ):
                    continue
                values = [
                    D(str(row[k]))
                    for k in ("wholesale", "retail")
                    if row.get(k) is not None
                ]
                if any(not n.is_finite() or n <= 0 or n > 99999990 for n in values):
                    continue
                if int(row.get("quantity", 0)) <= 0 or not row.get("url"):
                    continue
                if row['vendor'] == 'ML-MOS' and row.get('city') == 'Москва':
                    ml.append(row)
                elif (
                    row["vendor"] in ("Liberti", "Профи")
                    and row.get("city") == "Самара"
                ):
                    regional.append(row)
        except Exception as exc:
            errors["regional_feed"] = str(exc)[:180]
    else:
        errors["regional_feed"] = (
            "Не подключены массовые прайсы Liberti и Профи"
        )
    sota = {}
    try:
        sota_path = FOLDER / "sota.xlsx"
        if (
            sota_path.exists()
            and datetime.now(timezone.utc).timestamp() - sota_path.stat().st_mtime
            < 3600
        ):
            payload = sota_path.read_bytes()
        else:
            payload = asyncio.run(sp_offers.fetch_feed())
            sota_path.write_bytes(payload)
        stamp, sota = sp_offers.read_feed(
            payload, datetime.now(sp_offers.MOSCOW).date()
        )
    except Exception as exc:
        errors["sota"] = str(exc)[:180]
    regional_catalogue.extend(r for r in regional if r.get('vendor') != 'Moba')
    return Offers(regional, catalogue_rows=regional_catalogue), Offers(ml), sota, errors


def full_name(product):
    row = original_names().get(product.onec_id, {})
    return (
        row["original"]
        if row.get("display") == product.name and row.get("original")
        else product.name
    )


def accounting_names():
    """Refresh 1C print names within 15 minutes of a rename or new receipt."""
    path = FOLDER / 'onec-catalogue-names-v2.json'
    if path.exists() and datetime.now(timezone.utc).timestamp() - path.stat().st_mtime < 900:
        return json.loads(path.read_text())
    client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
    try:
        rows = client.rows('Catalog_Номенклатура', {
            '$filter': 'IsFolder eq false and DeletionMark eq false',
            '$select': 'Ref_Key,Description,НаименованиеПолное', '$orderby': 'Ref_Key'})
        names = {r['Ref_Key']: r for r in rows}
        if not rows or len(names) != len(rows):
            raise ValueError('1С вернула пустой каталог или повторяющиеся идентификаторы названий')
        save_private(path, names)
        return names
    finally:
        client.close()


from functools import lru_cache


@lru_cache(maxsize=1)
def original_names():
    path = Path(__file__).resolve().parents[1] / "deploy/catalog_source_names.json"
    return json.loads(path.read_text()) if path.exists() else {}


def signature(product, qty):
    return sha256(
        json.dumps(
            [
                "2026-11-29-price-source-before-identity-fallback",
                product.name,
                full_name(product),
                product.onec_id,
                str(product.purchase_price),
                qty,
                product.prices_locked,
                product.wholesale_locked,
                product.retail_locked,
            ]
        ).encode()
    ).hexdigest()


def execute(force=False, apply=False):
    os.umask(0o077)
    FOLDER.mkdir(parents=True, exist_ok=True)
    with sync_lock() as exchange_folder:
        with SessionLocal() as db:
            catalogue_products = db.scalars(
                select(Product).order_by(Product.id)
            ).all()
            products = [p for p in catalogue_products if p.is_active == 1]
            listings = {m.sku: m for m in db.scalars(select(MobaPrice))}
            evidence = {e.sku: e for e in db.scalars(select(ProductPriceEvidence))}
            policies = load_policies()
            category_rows = {c.id: c for c in db.scalars(select(Category))}
            cats = {}
            for key, category in category_rows.items():
                names = []
                seen = set()
                while category and category.id not in seen:
                    seen.add(category.id)
                    names.append(category.name)
                    category = category_rows.get(category.parent_id)
                cats[key] = " ".join(names)
            quantities = dict(
                db.execute(
                    select(Stock.product_id, func.sum(Stock.quantity)).group_by(
                        Stock.product_id
                    )
                ).all()
            )
            sp = {
                r["guid"]: r
                for r in json.loads(sp_offers.MANIFEST.read_text())
                if r.get("guid")
            }
            name_errors = {}
            try:
                printed_names = accounting_names()
            except Exception as exc:
                printed_names = {}
                name_errors['onec_names'] = type(exc).__name__
            previous_path = FOLDER / "latest.json"
            previous_report = (
                json.loads(previous_path.read_text()) if previous_path.exists() else {}
            )
            counts = Counter()
            eligible = []
            today = datetime.now(timezone.utc).date().isoformat()
            from app.services.catalogue_matching import verified_legacy_name
            from app.services.service_original import part_key
            for p in products:
                if owner_price_hold(p):
                    counts['owner_manual_pending'] += 1
                    continue
                printed = printed_names.get(p.onec_id, {})
                complete_name = printed.get('НаименованиеПолное') if printed.get('Description') in (full_name(p), p.name) else None
                legacy = verified_legacy_name(p, full_name(p), printed, policies.get(p.sku, {}))
                if not part_key(complete_name or '') and legacy.get('name'):
                    complete_name = legacy['name']
                source = source_for(
                    full_name(p), cats.get(p.category_id, ""), p.onec_id in sp, complete_name=complete_name
                )
                if source == "excluded":
                    counts["excluded"] += 1
                    continue
                if locked(p, "wholesale") and locked(p, "retail"):
                    counts["locked"] += 1
                    continue
                qty = quantities.get(p.id, 0)
                if qty <= 0 and source != "sota":
                    continue
                if not p.onec_id:
                    counts["missing_1c_identity"] += 1
                    continue
                ev = evidence.get(p.sku)
                prior = (ev.evidence or {}).get("competitive", {}) if ev else {}
                sig = signature(p, qty)
                if force or prior.get("signature") != sig or prior.get("day") != today:
                    eligible.append((p, source, sig))
            summary = {
                "time": datetime.now(timezone.utc).isoformat(),
                "counts": dict(counts),
                "processed": len(eligible),
                "updated": 0,
                "eligible_sources": dict(Counter(source for _, source, _ in eligible)),
            }
            if apply and (FOLDER / "pending.json").exists():
                pending = json.loads((FOLDER / "pending.json").read_text())
                if pending["state"] != "complete":
                    return recover(db, pending, listings, evidence, exchange_folder)
            regional, ml, sota, errors = sources()
            summary["sources"] = errors
            summary['sources'].update(name_errors)
            summary["source_rows"] = {
                "regional": len(regional.products),
                "sota_names": len(sota),
                "ml_mos": len(ml.products),
                "ml_mos_catalogue": len(ml.catalogue().products),
            }
            from app.services.catalogue_matching import match_catalogue
            match_path = FOLDER / 'catalogue-matches.json'
            previous_matches = json.loads(match_path.read_text()) if match_path.exists() else {}
            catalogue = match_catalogue(catalogue_products, cats, quantities, policies, evidence, sp,
                                        regional, ml, sota, full_name, previous_matches, printed_names)
            summary['catalogue_matching'] = catalogue['summary']
            catalogue_by_sku = {r['sku']: r for r in catalogue['items']}
            save_private(match_path if apply else FOLDER / 'catalogue-matches-preview.json', catalogue)
            if not eligible:
                if previous_report:
                    summary = {**previous_report, 'checked_at': summary['time'],
                               'catalogue_matching': catalogue['summary']}
                save_private(FOLDER / 'latest.json', summary)
                return summary
            client = OneCClient(
                settings.ONEC_ODATA_URL,
                settings.ONEC_ODATA_LOGIN,
                settings.ONEC_ODATA_PASSWORD,
            )
            try:
                # Refresh and lock candidates after network reads, before deciding or writing.
                ids = [p.id for p, source, sig in eligible]
                db.scalars(
                    select(Product)
                    .where(Product.id.in_(ids))
                    .order_by(Product.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).all()
                refreshed = db.scalars(
                    select(MobaPrice)
                    .where(MobaPrice.sku.in_([p.sku for p, source, sig in eligible]))
                    .order_by(MobaPrice.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).all()
                listings.update({m.sku: m for m in refreshed})
                eligible = [
                    (p, source, sig)
                    for p, source, sig in eligible
                    if signature(p, quantities.get(p.id, 0)) == sig
                ]
                costs, types, rub = accounting(client)
                from app.services.catalogue_matching import catalogue_cost_check
                cost_report = catalogue_cost_check(catalogue, catalogue_products, costs)
                current = client.current_prices()
                changes = []
                losses = []
                decisions = []
                for p, source, sig in eligible:
                    mp = listings.get(p.sku)
                    ev = evidence.get(p.sku)
                    saved = {
                        **policies.get(p.sku, {}),
                        **(dict(ev.evidence or {}) if ev else {}),
                    }
                    pair = None
                    offer = None
                    available = False
                    if source == "sota":
                        row = sp.get(p.onec_id)
                        matches = (
                            sota.get(sp_offers.norm(row["name"]), [])
                            if row and row["guid"] == p.onec_id
                            else sota.get(sp_offers.norm(full_name(p)), [])
                        )
                        if len(matches) == 1:
                            pair, available = matches[0]
                        else:
                            audit = catalogue_by_sku.get(p.sku, {})
                            refs = [r for r in audit.get('references', []) if r['vendor'] == 'Sota'] if audit.get('price_ready') else []
                            if len(refs) == 1:
                                confirmed = sota.get(sp_offers.norm(refs[0]['name']), [])
                                if len(confirmed) == 1:
                                    pair, available = confirmed[0]
                    else:
                        # Reuse the fresh, guarded catalogue decision, including
                        # verified worksheet frame/quality information. A second
                        # raw-name search must not bypass those constraints.
                        matches = catalogue_price_candidates(
                            SimpleNamespace(name=full_name(p), onec_id=p.onec_id, sku=p.sku),
                            catalogue_by_sku.get(p.sku, {}), ml if source == 'ml-mos' else regional, source)
                        if not matches:
                            ceiling = reviewed_market_ceiling(SimpleNamespace(name=full_name(p), onec_id=p.onec_id, sku=p.sku), ml if source == 'ml-mos' else regional, source)
                            if ceiling:
                                matches = [ceiling, *ceiling.get('meta', {}).get('additional_quotes', [])]
                        if matches:
                            offer = min(
                                matches,
                                key=lambda r: (
                                    D(str(r["wholesale"]))
                                    if r.get("wholesale")
                                    else D("Infinity")
                                ),
                            )
                            pair = tuple(
                                min(
                                    (
                                        D(str(r[tier]))
                                        for r in matches
                                        if r.get(tier) is not None
                                        and D(str(r[tier])) > 0
                                    ),
                                    default=None,
                                )
                                for tier in ("retail", "wholesale")
                            )
                    if not pair:
                        counts["unmatched"] += 1
                        continue
                    if mp is None:
                        counts["missing_listing"] += 1
                        continue
                    proposed = {}
                    statuses = {}
                    for tier, value, old in (
                        (
                            "retail",
                            pair[0],
                            (
                                mp.sp_retail
                                if source == "sota" and mp.sp_retail
                                else mp.our_base or p.price_base
                            ),
                        ),
                        (
                            "wholesale",
                            pair[1],
                            (
                                mp.sp_wholesale
                                if source == "sota" and mp.sp_wholesale
                                else mp.our_opt or p.price_opt
                            ),
                        ),
                    ):
                        if locked(p, tier):
                            statuses[tier] = "locked"
                            continue
                        old = selling_price(old)
                        market = D(str(value)) if value is not None else None
                        target, status = target_price(
                            old, market, costs.get(p.onec_id), direct=source == "sota", discount_required=source == 'ml-mos'
                        )
                        statuses[tier] = status
                        if status == "loss" and tier == "wholesale":
                            from decimal import ROUND_FLOOR

                            market = (market / 10).to_integral_value(
                                rounding=ROUND_FLOOR
                            ) * 10
                            losses.append(
                                dict(
                                    name=p.name,
                                    sku=p.sku,
                                    cost=str(costs[p.onec_id]),
                                    current=str(old),
                                    market=str(market),
                                    loss=str(costs[p.onec_id] - market),
                                )
                            )
                        if target is not None and target != old:
                            proposed[tier] = target
                    final_opt = proposed.get(
                        "wholesale",
                        (
                            mp.sp_wholesale
                            if source == "sota" and mp.sp_wholesale
                            else mp.our_opt or p.price_opt
                        ),
                    )
                    final_retail = proposed.get(
                        "retail",
                        (
                            mp.sp_retail
                            if source == "sota" and mp.sp_retail
                            else mp.our_base or p.price_base
                        ),
                    )
                    if final_opt and final_retail and final_retail < final_opt:
                        if locked(p, "retail") or source == "sota":
                            proposed = {}
                            statuses["retail"] = "retail_below_opt"
                        elif (mp.our_base or p.price_base or 0) >= final_opt:
                            proposed["retail"] = final_opt
                        else:
                            proposed = {}
                            statuses["retail"] = "existing_tariff_conflict"
                    decisions.append(
                        (
                            p,
                            mp,
                            ev,
                            saved,
                            dict(
                                signature=sig,
                                day=today,
                                name=full_name(p),
                                article=offer["article"] if offer else None,
                                supplier_name=offer["name"] if offer else None,
                                comparison_kind=offer.get('meta', {}).get('comparison_kind', 'equivalent') if offer else None,
                                source=source,
                                status=statuses,
                                available=available,
                            ),
                            proposed,
                        )
                    )
                    counts.update(statuses.values())
                    if proposed:
                        changes.append(dict(id=p.onec_id, sku=p.sku, **proposed))
                checked = {p.sku for p, source, sig in eligible}
                active_skus = {
                    p.sku
                    for p in products
                    if quantities.get(p.id, 0) > 0
                    and not locked(p, "wholesale")
                    and source_for(
                        full_name(p), cats.get(p.category_id, ""), p.onec_id in sp
                    )
                    != "excluded"
                }
                retained = [
                    r
                    for r in previous_report.get("losses", [])
                    if r["sku"] not in checked and r["sku"] in active_skus
                ]
                summary.update(
                    counts=dict(counts), updated=len(changes), losses=retained + losses
                )
                summary['losses'] = cost_report['losses']
                summary['unknown_cost_products'] = cost_report['unknown_cost_products']
                save_private(FOLDER / "latest-preview.json", summary)
                if not apply:
                    db.rollback()
                    return summary
                before = {
                    p.sku: dict(
                        product_opt=p.price_opt,
                        product_base=p.price_base,
                        product_card=p.price_card,
                        our_opt=mp.our_opt,
                        our_base=mp.our_base,
                        our_card=mp.our_card,
                        override_opt=mp.override_opt,
                        override_base=mp.override_base,
                        sp_wholesale=mp.sp_wholesale,
                        sp_retail=mp.sp_retail,
                        competitive_exact_opt=mp.competitive_exact_opt,
                        competitive_exact_retail=mp.competitive_exact_retail,
                        evidence=saved,
                    )
                    for p, mp, ev, saved, decision, proposed in decisions
                    if proposed
                }
                journal = FOLDER / "pending.json"
                # Recover the previous posted intent before any newer prices are published.
                if journal.exists():
                    pending = json.loads(journal.read_text())
                    if pending["state"] != "complete":
                        raise ValueError(
                            "Незавершённый пакет конкурентных цен требует сверки pending.json"
                        )
                intent = dict(
                    state="prepared",
                    before=before,
                    items=changes,
                    types=types,
                    rub=rub,
                    register=[
                        r
                        for (g, t), r in current.items()
                        if g in {x["id"] for x in changes} and t in types.values()
                    ],
                    decisions={
                        p.sku: decision
                        for p, mp, ev, saved, decision, proposed in decisions
                        if proposed
                    },
                    locks={
                        p.sku: [locked(p, "wholesale"), locked(p, "retail")]
                        for p, mp, ev, saved, decision, proposed in decisions
                        if proposed
                    },
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
                save_private(journal, intent)
                rows = changed_price_rows(changes, types, current, rub)
                docs = return_prices(
                    client,
                    rows,
                    rub=rub,
                    folder=exchange_folder,
                    stamp="competitive",
                    price_table="Товары2_5",
                )
                for p, mp, ev, saved, decision, proposed in decisions:
                    if ev is None:
                        ev = ProductPriceEvidence(
                            sku=p.sku,
                            pricing_mode="manual",
                            batch_id="competitive",
                            evidence={},
                        )
                        db.add(ev)
                    ev.evidence = {**saved, "competitive": decision}
                    for tier, value in proposed.items():
                        if tier == "wholesale":
                            mp.competitive_exact_opt = False
                            p.price_opt = mp.our_opt = mp.override_opt = (
                                mp.onec_seen_opt
                            ) = value
                            if decision["source"] == "sota":
                                mp.sp_wholesale = value
                        else:
                            mp.competitive_exact_retail = False
                            p.price_base = p.price_card = mp.our_base = mp.our_card = (
                                mp.override_base
                            ) = mp.onec_seen_base = value
                            if decision["source"] == "sota":
                                mp.sp_retail = value
                    if decision["source"] == "sota":
                        row = sp.get(p.onec_id)
                        mp.sp_source = row["url"] if row else sp_offers.FEED
                        mp.sp_checked_at = datetime.now(timezone.utc)
                        mp.sp_delivery = (
                            "3–4 дня"
                            if decision["available"] and not mp.sp_preorder_paused
                            else None
                        )
                        if not locked(p, "wholesale"):
                            mp.sp_wholesale = mp.our_opt
                        if not locked(p, "retail"):
                            mp.sp_retail = mp.our_base
                db.commit()
                completed = {**intent, "state": "complete", "documents": docs}
                save_private(journal, completed)
                if changes:
                    save_private(
                        FOLDER
                        / (
                            "changes-"
                            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
                            + ".json"
                        ),
                        completed,
                    )
                save_private(FOLDER / "latest.json", summary)
                return summary
            finally:
                client.close()


def recover(db, pending, listings, evidence, exchange_folder):
    """Finish an interrupted, read-back 1C publication without taking new prices."""
    if datetime.now(timezone.utc) - datetime.fromisoformat(
        pending["created_at"]
    ) > timedelta(hours=24):
        raise ValueError("Пакет старше суток требует сверки перед повторной записью")
    products = {
        p.sku: p
        for p in db.scalars(
            select(Product).where(Product.sku.in_(pending["before"])).with_for_update()
        )
    }
    client = OneCClient(
        settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD
    )
    try:
        for item in pending["items"]:
            p = products[item["sku"]]
            old = pending["before"][p.sku]
            mp = listings[p.sku]
            assert [locked(p, "wholesale"), locked(p, "retail")] == pending["locks"][
                p.sku
            ]
            assert p.onec_id == item["id"]
            assert p.price_opt in (
                D(str(old["product_opt"])) if old["product_opt"] is not None else None,
                (
                    D(str(item.get("wholesale")))
                    if item.get("wholesale") is not None
                    else p.price_opt
                ),
            )
            assert p.price_base in (
                (
                    D(str(old["product_base"]))
                    if old["product_base"] is not None
                    else None
                ),
                (
                    D(str(item.get("retail")))
                    if item.get("retail") is not None
                    else p.price_base
                ),
            )
        rows = changed_price_rows(
            pending["items"],
            pending["types"],
            client.current_prices(),
            pending["rub"],
        )
        docs = return_prices(
            client,
            rows,
            rub=pending["rub"],
            folder=exchange_folder,
            stamp="competitive-retry",
            price_table="Товары2_5",
        )
        for item in pending["items"]:
            p = products[item["sku"]]
            mp = listings[p.sku]
            if "wholesale" in item:
                mp.competitive_exact_opt = False
                value = D(str(item["wholesale"]))
                p.price_opt = mp.our_opt = mp.override_opt = mp.onec_seen_opt = value
                if mp.sp_source:
                    mp.sp_wholesale = value
            if "retail" in item:
                mp.competitive_exact_retail = False
                value = D(str(item["retail"]))
                p.price_base = p.price_card = mp.our_base = mp.our_card = (
                    mp.override_base
                ) = mp.onec_seen_base = value
                if mp.sp_source:
                    mp.sp_retail = value
            ev = evidence.get(p.sku)
            if ev is None:
                ev = ProductPriceEvidence(
                    sku=p.sku,
                    pricing_mode="manual",
                    batch_id="competitive",
                    evidence={},
                )
                db.add(ev)
            ev.evidence = {
                **pending["before"][p.sku]["evidence"],
                "competitive": pending["decisions"][p.sku],
            }
        db.commit()
        save_private(
            FOLDER / "pending.json", {**pending, "state": "complete", "documents": docs}
        )
        result = dict(recovered=len(pending["items"]))
        save_private(FOLDER / "latest.json", result)
        return result
    finally:
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if settings.COMPETITIVE_PRICING_ENABLED:
        os.umask(0o077)
        FOLDER.mkdir(parents=True, exist_ok=True)
        import fcntl

        worker_lock = (FOLDER / "worker.lock").open("a")
        try:
            fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(0)
        attempted = dict(
            started_at=datetime.now(timezone.utc).isoformat(), state="running"
        )
        save_private(FOLDER / "attempt.json", attempted)
        try:
            result = execute(args.force, args.apply)
            save_private(
                FOLDER / "attempt.json",
                {
                    **attempted,
                    "state": "complete",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            print(json.dumps(result, ensure_ascii=False, default=str), flush=True)
        except Exception as error:
            save_private(
                FOLDER / "attempt.json",
                {
                    **attempted,
                    "state": "error",
                    "error_type": type(error).__name__,
                    "reason": safe_failure_reason(error),
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            raise
