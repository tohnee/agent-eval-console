from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import Attempt, ProviderConfig
from app.services.scheduler import create_suite_run


def test_scheduler_keeps_provider_quartet_blocks(monkeypatch):
    monkeypatch.setattr(
        "app.services.scheduler.benchmark_by_id",
        lambda _: {"id": "bench", "name": "Bench", "harness": "agent"},
    )
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        providers = [
            ProviderConfig(slot=f"m{i}", display_name=f"M{i}", model_id=f"m{i}", api_base="https://example.com/v1")
            for i in range(4)
        ]
        session.add_all(providers)
        session.commit()
        profile = {"id": "p", "name": "P", "benchmarks": [{"id": "bench", "tasks": 3, "repeats": 2, "seed": 10, "weight": 1, "harness": "agent"}]}
        run = create_suite_run(session, profile, providers, providers[0], None, True)
        attempts = session.query(Attempt).filter_by(suite_run_id=run.id).order_by(Attempt.created_at, Attempt.id).all()

    assert len(attempts) == 8
    assert {attempt.seed for attempt in attempts[:4]} == {10}
    assert {attempt.seed for attempt in attempts[4:]} == {11}
