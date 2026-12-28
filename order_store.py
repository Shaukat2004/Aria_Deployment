import json
import re
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from settings_store import connect_database, is_postgres

ROOT = Path(__file__).parent
ORDER_DATA_PATH = ROOT / "mock_orders.json"
POLICIES_PATH = ROOT / "policies.json"

HANDOFF_REASONS = {
    "damaged_delivery",
    "customer_requested",
    "out_of_policy",
}

def _insert_orders(connection: Any, orders: list[dict[str, Any]]) -> None:
    connection.executemany(
        """
        INSERT INTO mock_orders
            (order_id, customer_name, phone_last4, item, value_rupees,
             payment_method, status, notes, delivered_days_ago)
        VALUES
            (:order_id, :customer_name, :phone_last4, :item, :value_rupees,
             :payment_method, :status, :notes, :delivered_days_ago)
        """,
        orders,
    )


def initialize_order_data() -> None:
    orders = json.loads(ORDER_DATA_PATH.read_text(encoding="utf-8"))
    with closing(connect_database()) as connection, connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS mock_orders (
                order_id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                phone_last4 TEXT NOT NULL,
                item TEXT NOT NULL,
                value_rupees INTEGER NOT NULL,
                payment_method TEXT NOT NULL,
                status TEXT NOT NULL,
                notes TEXT NOT NULL,
                delivered_days_ago INTEGER
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS order_dataset_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS support_handoffs (
                handoff_id TEXT PRIMARY KEY,
                room_name TEXT NOT NULL,
                reason TEXT NOT NULL,
                summary TEXT NOT NULL,
                customer_name TEXT,
                order_id TEXT,
                order_item TEXT,
                order_status TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        if is_postgres():
            for column in ("customer_name", "order_id", "order_item", "order_status"):
                connection.execute(f"ALTER TABLE support_handoffs ADD COLUMN IF NOT EXISTS {column} TEXT")
        else:
            handoff_columns = {row["name"] for row in connection.execute("PRAGMA table_info(support_handoffs)")}
            for column in ("customer_name", "order_id", "order_item", "order_status"):
                if column not in handoff_columns:
                    connection.execute(f"ALTER TABLE support_handoffs ADD COLUMN {column} TEXT")
        for order in orders:
            order_id = str(order["order_id"])
            if order_id.isdigit():
                legacy_order_id = f"ORD-{order_id}"
                if is_postgres():
                    connection.execute(
                        "UPDATE mock_orders SET order_id = ? WHERE order_id = ? AND NOT EXISTS (SELECT 1 FROM mock_orders WHERE order_id = ?)",
                        (order_id, legacy_order_id, order_id),
                    )
                else:
                    connection.execute(
                        "UPDATE OR IGNORE mock_orders SET order_id = ? WHERE order_id = ?",
                        (order_id, legacy_order_id),
                    )
                connection.execute(
                    "DELETE FROM mock_orders WHERE order_id = ?",
                    (legacy_order_id,),
                )
        initialized = connection.execute(
            "SELECT 1 FROM order_dataset_state WHERE key = 'initialized'"
        ).fetchone()
        if initialized is None:
            existing_orders = connection.execute(
                "SELECT COUNT(*) FROM mock_orders"
            ).fetchone()[0]
            if existing_orders == 0:
                _insert_orders(connection, orders)
            connection.execute(
                "INSERT INTO order_dataset_state (key, value) VALUES ('initialized', '1')"
            )


def list_orders() -> list[dict[str, Any]]:
    initialize_order_data()
    with closing(connect_database()) as connection:
        order_sort = (
            "CASE WHEN order_id ~ '^[0-9]+$' THEN CAST(order_id AS BIGINT) ELSE NULL END, order_id"
            if is_postgres() else "CAST(order_id AS INTEGER), order_id"
        )
        rows = connection.execute(
            f"""
            SELECT order_id, customer_name, phone_last4, item, value_rupees,
                   payment_method, status, notes, delivered_days_ago
            FROM mock_orders
            ORDER BY {order_sort}
            """
        ).fetchall()
    return [dict(row) for row in rows]


def create_order(order: dict[str, Any]) -> None:
    initialize_order_data()
    order_values = {**order, "order_id": normalize_order_id(str(order["order_id"]))}
    with closing(connect_database()) as connection, connection:
        _insert_orders(connection, [order_values])


def update_order(order_id: str, changes: dict[str, Any]) -> bool:
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        cursor = connection.execute(
            """
            UPDATE mock_orders
            SET customer_name = ?, phone_last4 = ?, item = ?, value_rupees = ?,
                payment_method = ?, status = ?, notes = ?, delivered_days_ago = ?
            WHERE order_id = ?
            """,
            (
                changes["customer_name"],
                changes["phone_last4"],
                changes["item"],
                changes["value_rupees"],
                changes["payment_method"],
                changes["status"],
                changes["notes"],
                changes["delivered_days_ago"],
                normalize_order_id(order_id),
            ),
        )
    return cursor.rowcount > 0


def delete_order(order_id: str) -> bool:
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        cursor = connection.execute(
            "DELETE FROM mock_orders WHERE order_id = ?",
            (normalize_order_id(order_id),),
        )
    return cursor.rowcount > 0


def reset_order_data() -> list[dict[str, Any]]:
    orders = json.loads(ORDER_DATA_PATH.read_text(encoding="utf-8"))
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        if not is_postgres():
            connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM mock_orders")
        _insert_orders(connection, orders)
        connection.execute(
            """
            INSERT INTO order_dataset_state (key, value) VALUES ('initialized', '1')
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """
        )
    return list_orders()


def load_policies() -> dict[str, Any]:
    return json.loads(POLICIES_PATH.read_text(encoding="utf-8"))


def normalize_order_id(order_id: str) -> str:
    normalized = order_id.strip().upper()
    if normalized.startswith("ORD-") and normalized[4:].isdigit():
        return normalized[4:]
    return normalized


def _valid_phone_last4(phone_last4: str) -> bool:
    digits = "".join(character for character in phone_last4 if character.isdigit())
    return len(digits) == 4


def verify_order(order_id: str, phone_last4: str) -> dict[str, Any] | None:
    if not _valid_phone_last4(phone_last4):
        return None
    digits = "".join(character for character in phone_last4 if character.isdigit())
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        row = connection.execute(
            """
            SELECT order_id, customer_name, item, value_rupees, payment_method,
                   status, notes, delivered_days_ago
            FROM mock_orders
            WHERE order_id = ? AND phone_last4 = ?
            """,
            (normalize_order_id(order_id), digits),
        ).fetchone()
    return dict(row) if row is not None else None


def cancel_verified_order(order_id: str, phone_last4: str) -> dict[str, Any]:
    if not _valid_phone_last4(phone_last4):
        return {"ok": False, "reason": "verification_failed"}
    digits = "".join(character for character in phone_last4 if character.isdigit())
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        if not is_postgres():
            connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT order_id, status
            FROM mock_orders
            WHERE order_id = ? AND phone_last4 = ?
            """,
            (normalize_order_id(order_id), digits),
        ).fetchone()
        if row is None:
            return {"ok": False, "reason": "verification_failed"}
        if row["status"] == "Cancelled":
            return {"ok": True, "reason": "already_cancelled", "status": "Cancelled"}
        if row["status"] != "Processing":
            return {"ok": False, "reason": "not_cancellable", "status": row["status"]}
        connection.execute(
            "UPDATE mock_orders SET status = 'Cancelled' WHERE order_id = ?",
            (row["order_id"],),
        )
    return {"ok": True, "reason": "cancelled", "status": "Cancelled"}


def is_explicit_cancellation_confirmation(utterance: str) -> bool:
    normalized = " ".join(re.sub(r"[.,!?;:]+", " ", utterance.casefold()).split()).strip("'\"")
    negative_prefixes = (
        "no",
        "nope",
        "not now",
        "don't",
        "do not",
        "nahi",
        "nahin",
        "मत",
        "नहीं",
        "नही",
    )
    if any(normalized == phrase or normalized.startswith(f"{phrase} ") for phrase in negative_prefixes):
        return False
    positive_phrases = {
        "yes",
        "yes please",
        "yes please cancel it",
        "yes please cancel",
        "yeah",
        "yep",
        "sure",
        "confirm",
        "confirmed",
        "please cancel",
        "please cancel it",
        "cancel it",
        "go ahead",
        "please go ahead",
        "proceed",
        "हाँ",
        "हां",
        "जी",
        "जी हाँ",
        "जी हां",
        "बिल्कुल",
        "कर दीजिए",
        "कर दीजिये",
        "कर दो",
        "हाँ कर दीजिए",
        "हां कर दीजिए",
        "haan",
        "haan ji",
        "hanji",
        "bilkul",
        "kar dijiye",
        "kar do",
    }
    return normalized in positive_phrases


def create_handoff(
    room_name: str,
    reason: Literal["damaged_delivery", "customer_requested", "out_of_policy"],
    summary: str,
    customer_name: str | None = None,
    order_id: str | None = None,
    order_item: str | None = None,
    order_status: str | None = None,
) -> str:
    if reason not in HANDOFF_REASONS:
        raise ValueError("Unsupported support handoff reason.")
    handoff_id = uuid.uuid4().hex
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        connection.execute(
            """
            INSERT INTO support_handoffs (
                handoff_id, room_name, reason, summary, customer_name,
                order_id, order_item, order_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                handoff_id,
                room_name,
                reason,
                summary[:500],
                customer_name,
                order_id,
                order_item,
                order_status,
            ),
        )
    return handoff_id


def list_handoffs() -> list[dict[str, Any]]:
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        rows = connection.execute(
            """
            SELECT
                handoff_id, reason, summary, customer_name, order_id,
                order_item, order_status, status, created_at
            FROM support_handoffs
            WHERE status IN ('pending', 'claimed', 'connected')
            ORDER BY created_at DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def get_handoff(handoff_id: str) -> dict[str, Any] | None:
    initialize_order_data()
    with closing(connect_database()) as connection:
        row = connection.execute(
            "SELECT * FROM support_handoffs WHERE handoff_id = ?",
            (handoff_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def claim_handoff(handoff_id: str) -> dict[str, Any] | None:
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        if not is_postgres():
            connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM support_handoffs WHERE handoff_id = ?",
            (handoff_id,),
        ).fetchone()
        if row is None:
            return None
        if row["status"] == "pending":
            connection.execute(
                "UPDATE support_handoffs SET status = 'claimed' WHERE handoff_id = ?",
                (handoff_id,),
            )
            row = connection.execute(
                "SELECT * FROM support_handoffs WHERE handoff_id = ?",
                (handoff_id,),
            ).fetchone()
    return dict(row) if row is not None else None


def mark_handoff_connected(handoff_id: str) -> None:
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        connection.execute(
            """
            UPDATE support_handoffs
            SET status = 'connected'
            WHERE handoff_id = ? AND status = 'claimed'
            """,
            (handoff_id,),
        )


def close_handoff(handoff_id: str) -> bool:
    initialize_order_data()
    with closing(connect_database()) as connection, connection:
        cursor = connection.execute(
            """
            UPDATE support_handoffs
            SET status = 'completed'
            WHERE handoff_id = ? AND status IN ('claimed', 'connected')
            """,
            (handoff_id,),
        )
    return cursor.rowcount > 0
