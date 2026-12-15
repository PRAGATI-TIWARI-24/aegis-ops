import os
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, Text, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

DATABASE_URL = os.getenv(
    "AEGIS_DATABASE_URL",
    "postgresql+psycopg://aegis:aegispass@127.0.0.1:5432/aegisops",
)

Base = declarative_base()


class PolicyDecisionLog(Base):
    __tablename__ = "policy_decisions"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    scenario = Column(String(64), default="live")
    cpu_util_pct = Column(Float, nullable=False)
    mem_percent = Column(Float, nullable=False)
    rps_pay = Column(Float, nullable=False)
    p95_latency_ms = Column(Float, nullable=False)
    is_anomaly = Column(Boolean, default=False)
    anomaly_score = Column(Float, default=0.0)
    root_cause = Column(String(128), default="healthy_workload")
    hpa_replicas = Column(Integer, nullable=False)
    naive_ml_replicas = Column(Integer, nullable=False)
    aegisops_replicas = Column(Integer, nullable=False)
    aegisops_action = Column(String(64), nullable=False)
    auto_healed = Column(Boolean, default=False)


class SimulationRunLog(Base):
    __tablename__ = "simulation_runs"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    csv_source = Column(String(256), nullable=False)
    total_steps = Column(Integer, nullable=False)
    savings_vs_naive_ml_pct = Column(Float, nullable=False)
    savings_vs_naive_ml_inr = Column(Float, nullable=False)
    summary_json = Column(Text, nullable=False)


def _create_resilient_engine():
    try:
        eng = create_engine(DATABASE_URL, pool_pre_ping=True)
        with eng.connect():
            pass
        print("[DB] Connected to PostgreSQL (aegisops)")
        return eng, "postgresql"
    except Exception as exc:
        print(f"[DB WARN] PostgreSQL connection failed: {exc}")
        fallback_url = "sqlite:///./aegisops_local.db"
        eng = create_engine(fallback_url, connect_args={"check_same_thread": False})
        print("[DB] Fallback to SQLite (aegisops_local.db)")
        return eng, "sqlite_fallback"

engine, DB_BACKEND = _create_resilient_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)