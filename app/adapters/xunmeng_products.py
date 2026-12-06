"""Parse a single, scope-bound Xunmeng product list from a flat UIA tree."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal

from app.adapters.uia_sales import PLATFORMS, WINDOWS
from app.platform_product_identity import (
    PLATFORM_PRODUCT_IDENTITY_SCHEMA_VERSION,
    canonical_identity_json,
    identity_digest,
)

PLATFORM = PLATFORMS["xunmeng"]
TABS = ("全部", "出售中", "已下架", "已过期", "已冻结")
STATUS = {"出售中": "online", "已下架": "offline", "已过期": "expired", "已冻结": "frozen"}


class Tree:
    """Parent indices are capture-local. Never use a fixture index as a locator."""

    def __init__(self, nodes):
        self.nodes = nodes
        self.children = defaultdict(list)
        for i, node in enumerate(nodes):
            parent = node["parent"]
            if parent is not None and (type(parent) is not int or not 0 <= parent < i):
                raise ValueError("XUNMENG_TREE_INVALID")
            self.children[parent].append(i)

    def branch(self, root):
        yield root
        for child in self.children[root]:
            yield from self.branch(child)

    @classmethod
    def supplier_window(cls, nodes):
        tree = cls(nodes)
        if (tree.children[None] != [0] or nodes[0]["control_type"] != "WindowControl"
                or nodes[0]["name"] != WINDOWS["xunmeng"]):
            raise ValueError("XUNMENG_SUPPLIER_WINDOW_UNCONFIRMED")
        return tree

    def texts(self, indices):
        return [self.nodes[i]["name"].strip() for i in indices
                if self.nodes[i]["control_type"] == "TextControl" and self.nodes[i]["name"].strip()]

    def has_class(self, index, name):
        return name in self.nodes[index]["class_name"].split()


@dataclass(frozen=True)
class Product:
    name: str
    grade: str
    stems_per_bunch: int | None
    status: str
    inventory: int | None
    price: Decimal | None
    cumulative_sold: int | None
    video_status: str
    unique: bool = False

    @property
    def identity(self):
        if not (self.name and self.grade and self.stems_per_bunch):
            return None
        return {"schema_version": PLATFORM_PRODUCT_IDENTITY_SCHEMA_VERSION,
                "identity_type": "xunmeng_name_grade_spec",
                "components": {"platform_product_name": self.name, "grade": self.grade,
                               "stems_per_bunch": self.stems_per_bunch}}

    @property
    def digest(self):
        return identity_digest(self.identity) if self.identity else None


@dataclass(frozen=True)
class ProductList:
    tab: str
    rows: tuple[Product, ...]
    marker: str
    completeness: str
    load_completed: bool

    def mapping_rows(self, sku_by_digest):
        """Only explicit SKU assignments on a complete all-products scan qualify."""
        if self.tab != "全部":
            raise ValueError("XUNMENG_ALL_PRODUCTS_REQUIRED")
        emitted = set()
        for row in self.rows:
            digest = row.digest
            if not digest or digest in emitted:
                continue
            emitted.add(digest)
            sku = sku_by_digest.get(digest)
            if not row.unique:
                status = "DISABLED"
            elif self.completeness == "COMPLETE" and sku:
                status = "VERIFIED"
            else:
                status = "UNMAPPED"
            yield dict(mapping_id="XM-" + digest[7:], platform_name=PLATFORM,
                       mapping_kind="PRODUCT", platform_product_name=row.name, grade=row.grade,
                       platform_product_identity_json=canonical_identity_json(row.identity),
                       platform_product_identity_digest=digest, mapping_status=status,
                       internal_sku=sku if status == "VERIFIED" else None)


def _card(tree, root):
    def field(group):
        groups = [i for i in tree.children[root] if tree.has_class(i, group)]
        values = tree.texts(tree.branch(groups[0])) if len(groups) == 1 else []
        return values[0] if len(values) == 1 else ""

    name, grade = field("u-line-1"), field("u-m-l-4")
    grade_match = re.fullmatch(r"([A-EO]\+?)级", grade.replace("Ｏ", "O"))
    price, stock = field("price"), field("stock")
    tokens = tree.texts(tree.branch(root))
    specs = [tokens[i-1] for i, s in enumerate(tokens) if i and s in {"枝/扎", "支/扎"}]
    sold = [s[2:] for s in tokens if re.fullmatch(r"已售[0-9]+", s)]
    videos = [s.rstrip(" >") for s in tokens if s.startswith(("视频", "未拍摄"))]
    return Product(name, grade_match[1] if grade_match else "",
                   int(specs[0]) if len(specs) == 1 and specs[0].isascii() and specs[0].isdigit() else None,
                   STATUS.get(field("product-item-info-status"), ""),
                   int(stock) if re.fullmatch(r"[0-9]+", stock) else None,
                   Decimal(price).quantize(Decimal("0.01")) if re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", price) else None,
                   int(sold[0]) if len(sold) == 1 else None, videos[0] if len(videos) == 1 else "")


def parse_product_list(nodes, *, selected_tab, load_completed=False, previous_loaded=None):
    """selected_tab is confirmed by navigation; the two empty reads must be post-load."""
    tree = Tree.supplier_window(nodes)
    heads = [i for i in range(len(nodes)) if tree.has_class(i, "status-head-li-title")]
    if (selected_tab not in TABS or tuple(t for i in heads for t in tree.texts(tree.branch(i))) != TABS
            or len({nodes[i]["parent"] for i in heads}) != 1):
        raise ValueError("XUNMENG_PRODUCT_TABS_UNCONFIRMED")
    scope = nodes[heads[0]]["parent"]
    scrolls = [i for i in tree.children[scope] if tree.has_class(i, "wx-scroll-view")]
    if len(scrolls) != 1 or any(n.get("name") == "确认修改" for n in nodes):
        raise ValueError("XUNMENG_PRODUCT_LIST_UNCONFIRMED")
    indices = list(tree.branch(scrolls[0]))
    rows = [_card(tree, i) for i in indices if tree.has_class(i, "product-item")]
    counts = Counter(r.digest for r in rows)
    rows = tuple(replace(r, unique=bool(r.digest and counts[r.digest] == 1 and
                         not any(not other.digest and (not other.name or other.name == r.name)
                                 and (not other.grade or other.grade == r.grade) for other in rows)))
                 for r in rows)
    tokens = tree.texts(indices)
    markers = [x for x in tokens if x in {"没有商品", "没有更多了", "加载更多", "加载中"}]
    marker = markers[0] if len(markers) == 1 else ""
    complete = (bool(rows) and marker == "没有更多了") or (
        not rows and marker == "没有商品" and load_completed is True
        and previous_loaded is not None and previous_loaded.load_completed
        and previous_loaded.tab == selected_tab and previous_loaded.marker == marker and not previous_loaded.rows
    )
    if selected_tab != "全部" and any(r.status != STATUS[selected_tab] for r in rows):
        raise ValueError("XUNMENG_PRODUCT_TAB_MISMATCH")
    return ProductList(selected_tab, rows, marker, "COMPLETE" if complete else "PARTIAL", load_completed is True)
