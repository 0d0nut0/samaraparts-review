"""
Дерево каталога: 6 разделов (корневые категории с иконкой) → группы → подгруппы.
Количество товаров считается по видимым товарам витрины и кэшируется в памяти процесса.
"""
import time
import json
from dataclasses import dataclass, field

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Category, MobaPrice, Product

CACHE_TTL = 300  # секунд


@dataclass
class Node:
    id: int
    name: str
    slug: str
    icon: str | None
    position: int
    parent_id: int | None
    own_count: int = 0
    count: int = 0  # вместе с потомками
    children: list["Node"] = field(default_factory=list)
    member_ids: list[int] = field(default_factory=list)
    sku_members: tuple[str, ...] | None = None  # virtual collection, not a 1C category


@dataclass
class Tree:
    sections: list[Node]
    by_slug: dict[str, Node]
    by_id: dict[int, Node]

    def descendant_ids(self, node: Node) -> list[int]:
        ids, stack = [], [node]
        while stack:
            n = stack.pop()
            ids.extend(n.member_ids or [n.id])
            stack.extend(n.children)
        return ids

    def path(self, node: Node) -> list[Node]:
        out = []
        while node:
            out.append(node)
            node = self.by_id.get(node.parent_id) if node.parent_id else None
        return list(reversed(out))


_cache: tuple[float, Tree] | None = None


def invalidate() -> None:
    global _cache
    _cache = None


async def get_tree(db: AsyncSession) -> Tree:
    global _cache
    if _cache and time.monotonic() - _cache[0] < CACHE_TTL:
        return _cache[1]

    cats = (await db.execute(select(Category))).scalars().all()
    counts = dict(
        (
            await db.execute(
                select(Product.category_id, func.count(Product.id))
                .join(MobaPrice, MobaPrice.sku == Product.sku)
                .where(Product.is_active == 1)
                .group_by(Product.category_id)
            )
        ).all()
    )

    # Presentation aliases only: retain all 1C category IDs and old URLs.
    labels = {'винт': 'Винты', 'винты': 'Винты',
              'беспроводное': 'Беспроводные зарядные устройства',
              'беспроводные': 'Беспроводные наушники'}
    grouped = {}
    by_id = {}
    for c in sorted(cats, key=lambda c: (c.name.casefold() != 'винты', c.id)):
        name = labels.get(c.name.strip().casefold(), c.name)
        key = (c.parent_id, name.casefold())
        node = grouped.get(key)
        if node is None:
            node = Node(c.id, name, c.slug, c.icon, c.position, c.parent_id)
            grouped[key] = node
        node.member_ids.append(c.id)
        node.own_count += counts.get(c.id, 0)
        by_id[c.id] = node
    nodes = {n.id: n for n in by_id.values()}
    for n in nodes.values():
        if n.parent_id in by_id:
            parent = by_id[n.parent_id]
            n.parent_id = parent.id
            parent.children.append(n)

    def total(n: Node) -> int:
        n.count = n.own_count + sum(total(c) for c in n.children)
        n.children = sorted((c for c in n.children if c.count), key=lambda c: (c.position, c.name))
        return n.count

    roots = [n for n in nodes.values() if n.parent_id is None]
    for r in roots:
        total(r)
    # Разделы — корневые категории с иконкой; пустые технические корни moba не показываем
    sections = sorted((r for r in roots if r.icon), key=lambda r: r.position)
    tree = Tree(sections, {c.slug: by_id[c.id] for c in cats}, by_id)
    # Service Pack is a second way to browse existing products, never a stock
    # import or a rewrite of the source categories. Keep all nine links visible.
    from app.services import service_original
    service_root = Node(-1000, service_original.TITLE, service_original.ROOT_SLUG, "✓", -1, None, sku_members=())
    children = {}
    for index, (key, label) in enumerate(service_original.PARTS, 1):
        child = Node(-1000 - index, label, f"{service_original.ROOT_SLUG}-{key}", None, index, service_root.id, sku_members=())
        children[key] = child
        service_root.children.append(child)
    service_skus = {key: [] for key in children}
    service_rows = (await db.execute(
        select(Product.sku, Product.name, MobaPrice.name, Product.onec_id)
        .join(MobaPrice, MobaPrice.sku == Product.sku).where(Product.is_active == 1)
    )).all()
    from app.services.onec_exchange import _catalog_maps
    _, original_names = _catalog_maps()
    from app.services.sp_offers import MANIFEST
    verified_names = {(row['sku'], row['guid']): row['name']
                      for row in json.loads(MANIFEST.read_text()) if row['guid']}
    for sku, source_name, public_name, guid in service_rows:
        approved = original_names.get(guid, {})
        if approved.get('display') == source_name:
            source_name = approved['original']

        # The working name carries the source grade. Never override a source
        # copy/OEM designation with a stale or more flattering public name.
        key = service_original.part_key(source_name or public_name or "",
                                        complete_name=verified_names.get((sku, guid)))
        if key:
            service_skus[key].append(sku)
    for key, child in children.items():
        child.sku_members = tuple(service_skus[key])
        child.count = child.own_count = len(child.sku_members)
        tree.by_id[child.id] = child
        tree.by_slug[child.slug] = child
    service_root.sku_members = tuple(sku for child in children.values() for sku in child.sku_members)
    service_root.count = len(service_root.sku_members)
    tree.sections.insert(0, service_root)
    tree.by_id[service_root.id] = service_root
    tree.by_slug[service_root.slug] = service_root
    _cache = (time.monotonic(), tree)
    return tree
