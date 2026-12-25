"""Deterministic demo data.

The same seed always gives the same rows, so expected answers in the eval set
stay correct. A few customers are planted so that "best customer last month"
has a different answer for each reasonable meaning of "best".
"""

import random
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from importlib import resources
from typing import Any

import psycopg
from psycopg import sql

SEED = 42
DATA_START = datetime(2025, 1, 1, tzinfo=UTC)
DATA_END = datetime(2026, 7, 1, tzinfo=UTC)  # exclusive
LAST_MONTH_START = datetime(2026, 6, 1, tzinfo=UTC)

# Resetting drops a schema, so refuse to run against anything we did not create.
RESETTABLE_DATABASES = re.compile(r"askkdb_(target|test_gw\d)")

BIG_SPENDER_REFUNDED = 1  # highest gross sales, most of it refunded
FREQUENT_SMALL_BUYER = 2  # most orders, little money
STEADY_HIGH_VALUE = 3  # highest sales after refunds
TOP_SUBSCRIBER = 4  # most active subscriptions
PLANTED = (BIG_SPENDER_REFUNDED, FREQUENT_SMALL_BUYER, STEADY_HIGH_VALUE, TOP_SUBSCRIBER)

N_CUSTOMERS = 500
N_ORDERS = 4000
COUNTRIES = ("India", "United States", "Germany", "Brazil", "Japan", "United Kingdom")
FIRST = ("Aarav", "Maya", "Liam", "Sofia", "Kenji", "Lucia", "Noah", "Priya", "Emma", "Diego")
LAST = ("Shah", "Miller", "Fischer", "Costa", "Tanaka", "Clark", "Iyer", "Silva", "Brown", "Mehta")
CATEGORIES = ("Electronics", "Books", "Home", "Sports", "Beauty")
PLANS = {"basic": Decimal("9.00"), "plus": Decimal("19.00"), "pro": Decimal("49.00")}
REASONS = ("damaged", "late delivery", "wrong item", "changed mind")

_PRIMARY_KEYS = {
    "customers": "customer_id",
    "products": "product_id",
    "subscriptions": "subscription_id",
    "orders": "order_id",
    "order_items": "order_item_id",
    "refunds": "refund_id",
}

Row = tuple[Any, ...]


class UnsafeResetError(RuntimeError):
    """Raised instead of dropping a schema in a database we do not own."""


class _Builder:
    def __init__(self) -> None:
        self.rng = random.Random(SEED)
        self.customers: list[Row] = []
        self.products: list[Row] = []
        self.subscriptions: list[Row] = []
        self.orders: list[Row] = []
        self.items: list[Row] = []
        self.refunds: list[Row] = []

    def _between(self, start: datetime, end: datetime) -> datetime:
        return start + timedelta(seconds=self.rng.randrange(int((end - start).total_seconds())))

    def build(self) -> None:
        self._customers()
        self._products()
        self._subscriptions()
        self._random_orders()
        self._planted_last_month()

    def _customers(self) -> None:
        for cid in range(1, N_CUSTOMERS + 1):
            planted = cid in PLANTED
            name = f"{self.rng.choice(FIRST)} {self.rng.choice(LAST)}"
            status = self.rng.choices(("active", "inactive", "banned"), (82, 15, 3))[0]
            self.customers.append(
                (
                    cid,
                    name,
                    f"{name.lower().replace(' ', '.')}.{cid}@example.com",
                    None if self.rng.random() < 0.2 else f"+1-555-{self.rng.randrange(10**4):04d}",
                    self.rng.choice(COUNTRIES),
                    "active" if planted else status,
                    DATA_START if planted else self._between(DATA_START, DATA_END),
                )
            )

    def _products(self) -> None:
        for pid in range(1, 41):
            category = CATEGORIES[(pid - 1) % len(CATEGORIES)]
            price = Decimal(self.rng.randrange(500, 20_000)) / 100
            self.products.append((pid, f"{category} item {pid}", category, price, pid % 13 != 0))

    def _add_subscription(self, cid: int, plan: str, start: datetime, end: datetime | None) -> None:
        self.subscriptions.append(
            (
                len(self.subscriptions) + 1,
                cid,
                plan,
                PLANS[plan],
                "cancelled" if end else "active",
                start,
                end,
            )
        )

    def _subscriptions(self) -> None:
        for cid, *_, created in self.customers:
            if cid in PLANTED or self.rng.random() > 0.55:
                continue
            start = self._between(created, DATA_END)
            cancelled = self.rng.random() < 0.3
            end = self._between(start, DATA_END) if cancelled else None
            self._add_subscription(cid, self.rng.choice(tuple(PLANS)), start, end)
        for plan in ("basic", "plus", "pro"):
            self._add_subscription(TOP_SUBSCRIBER, plan, LAST_MONTH_START, None)

    def _add_order(self, cid: int, ordered: datetime, status: str, lines: list[Row]) -> int:
        order_id = len(self.orders) + 1
        total = Decimal(0)
        for product_id, quantity, price in lines:
            self.items.append((len(self.items) + 1, order_id, product_id, quantity, price))
            total += quantity * price
        completed = ordered + timedelta(minutes=5) if status == "completed" else None
        self.orders.append((order_id, cid, status, ordered, completed, total))
        return order_id

    def _add_refund(self, order_id: int, amount: Decimal, when: datetime) -> None:
        self.refunds.append(
            (len(self.refunds) + 1, order_id, amount, self.rng.choice(REASONS), when)
        )

    def _random_orders(self) -> None:
        # Five minutes short of the end, so a completion never falls outside the data.
        last_order_time = DATA_END - timedelta(minutes=5)
        shoppers = [c for c in self.customers if c[0] not in PLANTED]
        for _ in range(N_ORDERS):
            customer = self.rng.choice(shoppers)
            ordered = self._between(
                min(customer[6], last_order_time - timedelta(1)), last_order_time
            )
            status = self.rng.choices(("completed", "pending", "cancelled"), (86, 5, 9))[0]
            lines: list[Row] = [
                (p[0], self.rng.randint(1, 3), p[3])
                for p in self.rng.sample(self.products, self.rng.randint(1, 4))
            ]
            order_id = self._add_order(customer[0], ordered, status, lines)
            if status == "completed" and self.rng.random() < 0.08:
                # A quarter of refunded orders are refunded in two parts.
                parts = 2 if self.rng.random() < 0.25 else 1
                share = (self.orders[-1][5] / 4).quantize(Decimal("0.01"))
                for _ in range(parts):
                    self._add_refund(order_id, share, self._between(ordered, DATA_END))

    def _planted_last_month(self) -> None:
        day = LAST_MONTH_START + timedelta(days=3)
        big = self._add_order(BIG_SPENDER_REFUNDED, day, "completed", [(1, 100, Decimal("300.00"))])
        for part in range(2):
            self._add_refund(big, Decimal("14000.00"), day + timedelta(days=part + 1))
        for n in range(25):
            self._add_order(
                FREQUENT_SMALL_BUYER,
                day + timedelta(hours=n),
                "completed",
                [(2, 1, Decimal("5.00"))],
            )
        for n in range(4):
            self._add_order(
                STEADY_HIGH_VALUE,
                day + timedelta(days=n),
                "completed",
                [(3, 10, Decimal("500.00"))],
            )


def _load_sql(name: str) -> bytes:
    return resources.files("askkdb.db.sql").joinpath(name).read_bytes()


@lru_cache(maxsize=1)
def demo_data() -> dict[str, list[Row]]:
    """Every table's rows, in an order that satisfies the foreign keys."""
    data = _Builder()
    data.build()
    return {
        "customers": data.customers,
        "products": data.products,
        "subscriptions": data.subscriptions,
        "orders": data.orders,
        "order_items": data.items,
        "refunds": data.refunds,
    }


@lru_cache(maxsize=1)
def _copy_payloads() -> dict[str, bytes]:
    """The rows in COPY text format. Sending one block beats sending row by row."""
    return {
        table: "".join(
            "\t".join("\\N" if value is None else str(value) for value in row) + "\n"
            for row in rows
        ).encode()
        for table, rows in demo_data().items()
    }


def reset_database(conninfo: str) -> dict[str, int]:
    """Rebuild the demo schema and data in one transaction. Returns row counts."""
    payloads = _copy_payloads()
    with psycopg.connect(conninfo) as conn:
        if not RESETTABLE_DATABASES.fullmatch(conn.info.dbname):
            raise UnsafeResetError(f"refusing to reset database '{conn.info.dbname}'")
        conn.execute(_load_sql("schema.sql"))
        for table, payload in payloads.items():
            copy = sql.SQL("COPY shop.{} FROM STDIN").format(sql.Identifier(table))
            with conn.cursor().copy(copy) as writer:
                writer.write(payload)
        conn.execute(_load_sql("after_load.sql"))
        for table, rows in demo_data().items():
            # The rows above brought their own ids, so new ones must start after them.
            restart = sql.SQL("ALTER TABLE shop.{} ALTER {} RESTART WITH {}")
            key = _PRIMARY_KEYS[table]
            conn.execute(restart.format(sql.Identifier(table), sql.Identifier(key), len(rows) + 1))
        conn.execute(_load_sql("grants.sql"))
        conn.execute(_load_sql("receipts.sql"))
    # Fresh statistics, so later query-cost checks are not based on empty tables.
    with psycopg.connect(conninfo, autocommit=True) as conn:
        names = sql.SQL(", ").join(sql.Identifier("shop", table) for table in payloads)
        conn.execute(sql.SQL("ANALYZE {}").format(names))
    return {table: len(rows) for table, rows in demo_data().items()}
