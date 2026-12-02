import json
from datetime import datetime, timezone

from sqlalchemy import ForeignKey, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from . import config

engine = create_engine(
    config.DATABASE_URL,
    connect_args={"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    """SQLite drops tzinfo, so values read back are naive UTC; always emit an explicit UTC offset so browsers
    do not misread them as local time."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(20), unique=True, index=True, nullable=True)  # E.164, e.g. +919876543210
    email_verified: Mapped[bool] = mapped_column(default=False)
    phone_verified: Mapped[bool] = mapped_column(default=False)


class AuthChallenge(Base):
    """One pending one-time-code check (sign-up or login). Only a keyed hash of the code is stored."""
    __tablename__ = "auth_challenges"
    id: Mapped[str] = mapped_column(String(48), primary_key=True)  # random, unguessable
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(16))   # signup | login
    channel: Mapped[str] = mapped_column(String(8))    # email | sms
    destination: Mapped[str] = mapped_column(String(255), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(default=0)
    resends: Mapped[int] = mapped_column(default=0)
    last_sent_at: Mapped[datetime] = mapped_column(default=_now)
    consumed: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    place_id: Mapped[str] = mapped_column(String(255))
    restaurant_name: Mapped[str] = mapped_column(String(255))
    rest_lat: Mapped[float]
    rest_lng: Mapped[float]
    dest_address: Mapped[str] = mapped_column(String(500))
    dest_lat: Mapped[float]
    dest_lng: Mapped[float]
    items_json: Mapped[str] = mapped_column(Text)
    total_paise: Mapped[int]
    status: Mapped[str] = mapped_column(String(32), default="placed")
    eta_seconds: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "restaurant": {"place_id": self.place_id, "name": self.restaurant_name,
                           "lat": self.rest_lat, "lng": self.rest_lng},
            "destination": {"address": self.dest_address, "lat": self.dest_lat, "lng": self.dest_lng},
            "items": json.loads(self.items_json),
            "total_paise": self.total_paise,
            "status": self.status,
            "eta_seconds": self.eta_seconds,
            "created_at": _iso_utc(self.created_at),
        }


def _migrate() -> None:
    """Tiny forward-only migration: add the 2FA columns to a `users` table created by an older version, so existing
    databases keep working (existing users get email_verified=false and verify by code at their next login)."""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    if "users" not in insp.get_table_names():
        return
    have = {c["name"] for c in insp.get_columns("users")}
    false = "FALSE" if engine.dialect.name == "postgresql" else "0"
    with engine.begin() as cx:
        if "phone" not in have:
            cx.execute(text("ALTER TABLE users ADD COLUMN phone VARCHAR(20)"))
        if "email_verified" not in have:
            cx.execute(text(f"ALTER TABLE users ADD COLUMN email_verified BOOLEAN NOT NULL DEFAULT {false}"))
        if "phone_verified" not in have:
            cx.execute(text(f"ALTER TABLE users ADD COLUMN phone_verified BOOLEAN NOT NULL DEFAULT {false}"))
        cx.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_phone ON users (phone)"))


def init_db() -> None:
    Base.metadata.create_all(engine)
    _migrate()
