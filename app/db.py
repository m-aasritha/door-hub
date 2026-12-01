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


def init_db() -> None:
    Base.metadata.create_all(engine)
