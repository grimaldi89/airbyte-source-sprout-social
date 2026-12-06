from datetime import datetime, timedelta, timezone

from sprout_mock.data import Dataset

UTC = timezone.utc
NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)


def dataset(now=NOW, **kw):
    return Dataset(now=lambda: now, **kw)


def test_deterministic():
    a, b = dataset(), dataset()
    start = NOW - timedelta(days=10)
    assert a.messages(100001, start, NOW) == b.messages(100001, start, NOW)
    assert a.listening("81391723128379", start, NOW) == b.listening("81391723128379", start, NOW)


def test_seed_changes_data():
    start = NOW - timedelta(days=10)
    assert dataset().posts([2000002], start, NOW) != dataset(seed="other").posts([2000002], start, NOW)


def test_nothing_after_now():
    records = dataset().messages(100001, NOW - timedelta(days=2), NOW + timedelta(days=5))
    assert records and all(r["_created"] <= NOW for r in records)


def test_nothing_before_history():
    d = dataset(history_days=30)
    assert d.posts([2000002], NOW - timedelta(days=60), NOW - timedelta(days=31)) == []


def test_post_metrics_grow_for_a_week():
    post = dataset().posts([2000002], NOW - timedelta(days=3), NOW)[0]
    metric = ["lifetime.impressions"]
    values = [dataset(NOW + timedelta(days=d)).post_metrics(post, metric)["lifetime.impressions"] for d in (0, 2, 10, 20)]
    assert values == sorted(values) and values[0] < values[2]
    assert values[2] == values[3]  # final after a week


def test_cases_update_after_opening():
    start, end = NOW - timedelta(days=3), NOW - timedelta(days=2)
    before = {c["case_id"]: c["_updated"] for c in dataset(NOW).cases_created(start, end)}
    after = {c["case_id"]: c["_updated"] for c in dataset(NOW + timedelta(days=5)).cases_created(start, end)}
    assert before.keys() == after.keys()
    assert all(after[k] >= before[k] for k in before)
    assert any(after[k] > before[k] for k in before)


def test_case_ids_unique_and_findable():
    d = dataset()
    cases = d.cases_created(NOW - timedelta(days=7), NOW)
    ids = [c["case_id"] for c in cases]
    assert len(ids) == len(set(ids))
    assert d.case_by_id(ids[0])["case_id"] == ids[0]
    assert d.case_by_id("123") is None


def test_message_by_guid():
    d = dataset()
    messages = d.messages(100002, NOW - timedelta(days=3), NOW)
    for record in messages[:5]:
        found = d.message_by_guid(record["guid"])
        assert found["text"] == record["text"]
    assert d.message_by_guid("x:1_2020010100") is None
    assert d.message_by_guid("garbage") is None


def test_profile_metrics_only_for_network():
    d = dataset()
    x = d.profile_day_metrics(2000001, NOW.date(), ["impressions", "not_a_metric"])
    assert "not_a_metric" not in x
    gmb = d.profile_day_metrics(2000010, NOW.date(), ["impressions"])
    assert gmb == {}
