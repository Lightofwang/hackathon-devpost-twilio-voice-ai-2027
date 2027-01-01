"""SQLite initialization, schema management, and seed data for CallDesk."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_SETTINGS: dict[str, Any] = {
    "business_name": "CallDesk 星辰理发与护理",
    "open_time": "09:00",
    "close_time": "18:00",
    "slot_step_min": 30,
    "lead_time_min": 30,
    "work_days": [1, 2, 3, 4, 5, 6, 7],
    "hold_audio_url": "",
    "transfer_digits": "",
    "services": [
        {"name": "剪发造型", "aliases": ["剪头发", "剪发", "理发", "haircut"], "duration_min": 30, "price": 68},
        {"name": "深度洗护", "aliases": ["洗护", "洗头", "护理", "spa"], "duration_min": 45, "price": 98},
        {"name": "常规咨询", "aliases": ["咨询", "问诊", "consult", "consultation"], "duration_min": 30, "price": 0},
        {"name": "设备检修", "aliases": ["检修", "维修", "修理", "repair"], "duration_min": 60, "price": 150},
    ],
    "templates": {
        "greeting": "您好，欢迎致电 {business_name}！我是智能语音助手，可以帮您预约、改期、取消、查询工单或转接人工。",
        "booking_confirmed": "已为{customer_name}预约{start_at}的{service}（时长{duration_min}分钟），预约号 {appointment_id}。",
        "reschedule_confirmed": "已将您的预约（{appointment_id}）改期至 {start_at}。",
        "cancel_confirmed": "已为您取消预约（{appointment_id}），该时段已重新释放。",
        "confirm_confirmed": "好的，已为您确认预约 {appointment_id}：{start_at} 的{service}（时长{duration_min}分钟）。我们届时准时为您保留时段，期待您的光临！",
        "waitlist_confirmed": "已为您登记候补（{waitlist_id}），日期 {desired_date}{time_label}，项目 {service}。一旦有空位释放，系统会第一时间提醒门店回电。",
        "escalate": "好的，已为您创建人工跟进工单 {ticket_id}，客服人员预计{eta}回电联系您。",
        "fallback": "抱歉我没完全听清。您可以说“预约明天下午三点剪头发”、“改期”、“取消预约”、“查工单 TK-1001”或“转人工”。",
    },
}


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_now() -> datetime:
    """Return current local naive datetime for scheduling calculations."""
    return datetime.now()


def generate_id(prefix: str) -> str:
    """Generate a short readable uppercase ID with prefix."""
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def get_connection(db_path: str) -> sqlite3.Connection:
    """Open a SQLite connection with row factory and WAL mode."""
    path = Path(db_path)
    if db_path != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 3000;")
    return conn


@contextmanager
def db_session(db_path: str) -> Iterator[sqlite3.Connection]:
    """Context manager yielding a committed/rolled-back SQLite connection."""
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    """Safely add a missing column to an existing SQLite table for backward-compatible upgrades."""
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def init_db(db_path: str, seed: bool = True) -> None:
    """Create tables if missing and optionally seed initial demo data."""
    with db_session(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS appointments (
                id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                service TEXT NOT NULL,
                start_at TEXT NOT NULL,
                duration_min INTEGER NOT NULL DEFAULT 30,
                status TEXT NOT NULL DEFAULT 'booked',
                confirmation_status TEXT NOT NULL DEFAULT 'unconfirmed',
                reminded_at TEXT NOT NULL DEFAULT '',
                confirmed_at TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_appointments_start_at ON appointments(start_at);
            CREATE INDEX IF NOT EXISTS idx_appointments_status ON appointments(status);

            CREATE TABLE IF NOT EXISTS calls (
                id TEXT PRIMARY KEY,
                twilio_sid TEXT NOT NULL DEFAULT '',
                caller_name TEXT NOT NULL DEFAULT '匿名来电',
                phone_masked TEXT NOT NULL DEFAULT '****',
                direction TEXT NOT NULL DEFAULT 'inbound',
                mode TEXT NOT NULL DEFAULT 'local',
                outcome TEXT NOT NULL DEFAULT 'in_progress',
                intent_sequence TEXT NOT NULL DEFAULT '[]',
                tool_calls_json TEXT NOT NULL DEFAULT '[]',
                state_json TEXT NOT NULL DEFAULT '{}',
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_ms INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_calls_started_at ON calls(started_at);
            CREATE INDEX IF NOT EXISTS idx_calls_outcome ON calls(outcome);

            CREATE TABLE IF NOT EXISTS call_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                call_id TEXT NOT NULL,
                speaker TEXT NOT NULL,
                text TEXT NOT NULL,
                intent TEXT NOT NULL DEFAULT '',
                tool_calls_json TEXT NOT NULL DEFAULT '[]',
                ts TEXT NOT NULL,
                FOREIGN KEY (call_id) REFERENCES calls(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_call_turns_call_id ON call_turns(call_id);

            CREATE TABLE IF NOT EXISTS tickets (
                id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL DEFAULT '',
                phone_masked TEXT NOT NULL DEFAULT '****',
                issue TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                eta TEXT NOT NULL DEFAULT '30分钟内',
                note TEXT NOT NULL DEFAULT '',
                call_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS idempotency_keys (
                key TEXT PRIMARY KEY,
                tool_name TEXT NOT NULL,
                result_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS waitlist (
                id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                phone_masked TEXT NOT NULL DEFAULT '****',
                service TEXT NOT NULL,
                desired_date TEXT NOT NULL,
                preferred_time TEXT NOT NULL DEFAULT '',
                duration_min INTEGER NOT NULL DEFAULT 30,
                status TEXT NOT NULL DEFAULT 'waiting',
                notified_by_appt_id TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                call_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_waitlist_date_status ON waitlist(desired_date, status);

            CREATE TABLE IF NOT EXISTS blackouts (
                id TEXT PRIMARY KEY,
                block_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '临时停接',
                service_scope TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_blackouts_date ON blackouts(block_date);
            """
        )
        # Upgrade pre-existing SQLite files created before confirmation tracking existed
        _ensure_column(
            conn,
            "appointments",
            "confirmation_status",
            "confirmation_status TEXT NOT NULL DEFAULT 'unconfirmed'",
        )
        _ensure_column(conn, "appointments", "reminded_at", "reminded_at TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "appointments", "confirmed_at", "confirmed_at TEXT NOT NULL DEFAULT ''")
        if seed:
            _seed_defaults(conn)


def _seed_defaults(conn: sqlite3.Connection) -> None:
    now_iso = utc_now_iso()
    existing_settings = conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
    if existing_settings == 0:
        conn.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("business_rules", json.dumps(DEFAULT_SETTINGS, ensure_ascii=False), now_iso),
        )

    existing_tickets = conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
    if existing_tickets == 0:
        sample_tickets = [
            (
                "TK-1001",
                "李女士",
                "***5678",
                "设备上门检修工单",
                "in_progress",
                "今日 17:30 前",
                "工程师张师傅已接单，正在前往途中。",
                "",
                now_iso,
                now_iso,
            ),
            (
                "TK-1002",
                "陈先生",
                "***9012",
                "会员套餐变更核对",
                "resolved",
                "已处理",
                "已完成余额迁移并短信通知客户。",
                "",
                now_iso,
                now_iso,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO tickets (
                id, customer_name, phone_masked, issue, status, eta, note, call_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            sample_tickets,
        )

    existing_appts = conn.execute("SELECT COUNT(*) FROM appointments").fetchone()[0]
    if existing_appts == 0:
        today_str = local_now().date().isoformat()
        tomorrow_str = (local_now().date() + timedelta(days=1)).isoformat()
        sample_appts = [
            (
                "APT-DEMO01",
                "林小雨",
                "13900001234",
                "剪发造型",
                f"{today_str}T10:00",
                30,
                "booked",
                "示例预约：早间档位",
                now_iso,
                now_iso,
            ),
            (
                "APT-DEMO02",
                "周明远",
                "13800004321",
                "深度洗护",
                f"{tomorrow_str}T10:30",
                45,
                "booked",
                "示例预约：明日上午",
                now_iso,
                now_iso,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO appointments (
                id, customer_name, phone, service, start_at, duration_min, status, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            sample_appts,
        )

    existing_waitlist = conn.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0]
    if existing_waitlist == 0:
        tomorrow_str = (local_now().date() + timedelta(days=1)).isoformat()
        conn.execute(
            """
            INSERT INTO waitlist (
                id, customer_name, phone, phone_masked, service, desired_date,
                preferred_time, duration_min, status, notified_by_appt_id, notes, call_id,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting', '', ?, '', ?, ?)
            """,
            (
                "WL-DEMO01",
                "顾清欢",
                "13700006789",
                "***6789",
                "深度洗护",
                tomorrow_str,
                "10:30",
                45,
                "示例候补：若 APT-DEMO02 取消将自动标为待通知",
                now_iso,
                now_iso,
            ),
        )

    existing_blackouts = conn.execute("SELECT COUNT(*) FROM blackouts").fetchone()[0]
    if existing_blackouts == 0:
        demo_blk_date = (local_now().date() + timedelta(days=5)).isoformat()
        conn.execute(
            """
            INSERT INTO blackouts (
                id, block_date, start_time, end_time, reason, service_scope, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "BLK-DEMO01",
                demo_blk_date,
                "12:00",
                "13:00",
                "午间消毒与设备巡检",
                "",
                now_iso,
            ),
        )

    existing_calls = conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
    if existing_calls == 0:
        call_id = "CALL-DEMO01"
        conn.execute(
            """
            INSERT INTO calls (
                id, twilio_sid, caller_name, phone_masked, direction, mode, outcome,
                intent_sequence, tool_calls_json, state_json, started_at, ended_at, duration_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                call_id,
                "",
                "林小雨",
                "***1234",
                "inbound",
                "local",
                "booked",
                json.dumps(["book"]),
                json.dumps(
                    [
                        {
                            "tool": "check_availability",
                            "args": {"date": local_now().date().isoformat(), "service": "剪发造型"},
                            "status": "ok",
                        },
                        {
                            "tool": "book_appointment",
                            "args": {"customer_name": "林小雨", "service": "剪发造型"},
                            "status": "ok",
                        },
                    ],
                    ensure_ascii=False,
                ),
                json.dumps({"intent": "book", "completed": True}, ensure_ascii=False),
                now_iso,
                now_iso,
                1420,
            ),
        )
        conn.executemany(
            """
            INSERT INTO call_turns (call_id, speaker, text, intent, tool_calls_json, ts)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (call_id, "caller", "你好，我想预约今天上午十点剪头发。", "book", "[]", now_iso),
                (
                    call_id,
                    "agent",
                    "已为林小雨预约今天 10:00 的剪发造型（时长30分钟），预约号 APT-DEMO01。",
                    "book",
                    "[]",
                    now_iso,
                ),
            ],
        )


def load_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Load merged business rules & templates from SQLite."""
    row = conn.execute("SELECT value_json FROM settings WHERE key = 'business_rules'").fetchone()
    if not row:
        return json.loads(json.dumps(DEFAULT_SETTINGS))
    stored = json.loads(row["value_json"])
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    for k, v in stored.items():
        if k == "templates" and isinstance(v, dict):
            merged["templates"].update(v)
        else:
            merged[k] = v
    return merged


def save_settings(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist updated business rules & templates and return the merged object."""
    current = load_settings(conn)
    for k, v in payload.items():
        if k == "templates" and isinstance(v, dict):
            current["templates"].update(v)
        elif v is not None:
            current[k] = v
    now_iso = utc_now_iso()
    conn.execute(
        """
        INSERT INTO settings (key, value_json, updated_at)
        VALUES ('business_rules', ?, ?)
        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
        """,
        (json.dumps(current, ensure_ascii=False), now_iso),
    )
    return current
