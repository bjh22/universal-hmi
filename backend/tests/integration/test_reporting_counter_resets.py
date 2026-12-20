"""Report counts, rate and OEE stay right when the good-count counter resets
inside the time range."""

from datetime import datetime, timedelta, timezone

import pytest

from app.models.tag import Tag
from app.models.trend import TrendData
from app.services.reporting_service import compute_report, compute_time_series

START = datetime(2024, 3, 4, tzinfo=timezone.utc)  # a Monday
SETTINGS = {"good_count_tag": "Line.Good", "target_rate": 1000.0}


async def _add_counter(session, samples: list[tuple[datetime, float | None]]) -> None:
    tag = Tag(name="Line.Good", trending_enabled=True)
    session.add(tag)
    await session.flush()
    for ts, value in samples:
        session.add(TrendData(tag_id=tag.id, timestamp=ts, value=value))
    await session.commit()


def _daily_reset_samples(days: int) -> list[tuple[datetime, float]]:
    """Each day: counter resets at 06:00 and counts 100 parts an hour to 18:00."""
    samples = []
    for day in range(days):
        day_start = START + timedelta(days=day, hours=6)
        for hour in range(13):
            samples.append((day_start + timedelta(hours=hour), float(hour * 100)))
    return samples


class TestReportAcrossResets:
    async def test_week_with_daily_resets(self, db_session):
        await _add_counter(db_session, _daily_reset_samples(7))
        report = await compute_report(db_session, SETTINGS, START, START + timedelta(days=7))
        # 1,200 parts a day for 7 days (each day counts up from its reset)
        assert report["count"] == 8400
        assert report["rate"] and report["rate"] > 0
        assert report["oee"] and report["oee"] > 0

    async def test_range_that_spans_one_reset(self, db_session):
        await _add_counter(db_session, _daily_reset_samples(2))
        # Day 1 from noon (600) to day 2 at noon (600 after a reset to 0)
        report = await compute_report(
            db_session, SETTINGS,
            START + timedelta(hours=12), START + timedelta(days=1, hours=12),
        )
        assert report["count"] == 600 + 600

    async def test_none_samples_are_skipped(self, db_session):
        samples = _daily_reset_samples(1)
        samples.insert(3, (samples[2][0] + timedelta(minutes=30), None))
        await _add_counter(db_session, samples)
        report = await compute_report(db_session, SETTINGS, START, START + timedelta(days=1))
        assert report["count"] == 1200

    async def test_one_sample_counts_nothing(self, db_session):
        await _add_counter(db_session, [(START + timedelta(hours=1), 500.0)])
        report = await compute_report(db_session, SETTINGS, START, START + timedelta(days=1))
        assert report["count"] == 0


class TestTimeSeriesAcrossResets:
    async def test_days_add_up_to_the_week(self, db_session):
        await _add_counter(db_session, _daily_reset_samples(7))
        end = START + timedelta(days=7)
        series = await compute_time_series(db_session, SETTINGS, START, end, "day")
        report = await compute_report(db_session, SETTINGS, START, end)
        counts = [entry["count"] for entry in series]
        assert len(counts) == 7
        assert all(c > 0 for c in counts)
        assert sum(counts) == report["count"]

    async def test_week_bucket_counts_every_day(self, db_session):
        await _add_counter(db_session, _daily_reset_samples(7))
        end = START + timedelta(days=7)
        series = await compute_time_series(db_session, SETTINGS, START, end, "week")
        assert [entry["count"] for entry in series] == [8400]

    @pytest.mark.parametrize("granularity", ["day", "week", "month"])
    async def test_sample_on_the_range_end_is_counted(self, db_session, granularity):
        end = START + timedelta(days=1)
        await _add_counter(db_session, [(START, 0.0), (START + timedelta(hours=1), 50.0), (end, 80.0)])
        series = await compute_time_series(db_session, SETTINGS, START, end, granularity)
        assert sum(entry["count"] for entry in series) == 80
