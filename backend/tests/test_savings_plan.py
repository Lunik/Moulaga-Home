"""Contracts for the private savings plan and its return calculation."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from http.cookies import SimpleCookie

import pytest
from conftest import load_app
from fastapi.testclient import TestClient

from app.routers.savings_plan import compute_account_return

TODAY = date.today()


def _days_ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


@pytest.fixture
def client(tmp_path, monkeypatch):
    main, _ = load_app(tmp_path, monkeypatch)
    with TestClient(main.create_app()) as test_client:
        yield test_client


def _activate(client: TestClient, profile_id: int) -> None:
    response = client.post(f"/api/profiles/{profile_id}/select", json={})
    assert response.status_code == 200
    cookie = SimpleCookie(response.headers["set-cookie"])
    client.cookies.set("moulaga_profile_session", cookie["moulaga_profile_session"].value)


@pytest.fixture
def profiles(client) -> tuple[int, int]:
    alice = client.post("/api/profiles", json={"name": "Alice"}).json()["id"]
    _activate(client, alice)
    bob = client.post("/api/profiles/manage", json={"name": "Bob"}).json()["id"]
    return alice, bob


def _account(client: TestClient, owners: list[int], kind: str = "pea") -> int:
    response = client.post(
        "/api/accounts", json={"name": f"Compte {kind}", "type": kind, "owner_profile_ids": owners}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _operation(client: TestClient, holding_id: int, kind: str, quantity: str, price: str, day: str):
    response = client.post(
        "/api/holding-operations",
        json={
            "holding_id": holding_id,
            "operation_type": kind,
            "quantity": quantity,
            "unit_price": price,
            "occurred_on": day,
        },
    )
    assert response.status_code == 201, response.text


def _holding(client: TestClient, account_id: int, price: str) -> int:
    response = client.post(
        "/api/holdings",
        json={
            "account_id": account_id,
            "name": "ETF synthetique",
            "asset_class": "equity",
            "quantity": "0",
            "average_price": "0",
            "current_price": price,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


# --- Calculation ----------------------------------------------------------- #
def _compute(flows, *, value="1000", start="1000", days=365, rate="2"):
    return compute_account_return(
        current_value=Decimal(value),
        start_value=Decimal(start),
        started_on=date(2025, 1, 1),
        today=date(2025, 1, 1) + timedelta(days=days),
        reference_rate=Decimal(rate),
        flows=flows,
    )


def test_deposit_counts_as_invested_money_and_is_weighted_by_time():
    # Halfway through a 200-day period, 1000 is added.
    result = _compute([(date(2025, 4, 11), Decimal("1000"))], value="2150", days=200)

    assert result.net_invested == Decimal("1000")
    assert result.average_capital == Decimal("1500")


def test_flows_before_the_start_day_already_belong_to_the_start_value():
    result = _compute(
        [(date(2024, 12, 31), Decimal("400")), (date(2025, 1, 1), Decimal("600"))]
    )

    assert result.net_invested == Decimal("600")
    assert result.average_capital == Decimal("1600")


def test_reference_compounds_yearly_and_only_from_each_deposit():
    assert _compute([]).reference_gain.quantize(Decimal("0.01")) == Decimal("20.00")
    assert _compute([], days=730).reference_gain.quantize(Decimal("0.01")) == Decimal("40.40")
    sale = _compute([(date(2026, 1, 1), Decimal("-500"))], days=730)
    # 1000 for two years minus 500 withdrawn for the second one.
    assert sale.reference_gain.quantize(Decimal("0.01")) == Decimal("30.40")


def test_first_day_has_no_time_to_weight():
    result = _compute([(date(2025, 1, 1), Decimal("500"))], days=0)

    assert result.average_capital == Decimal("1500")
    assert result.reference_gain == 0


# --- Followed accounts ----------------------------------------------------- #
def test_performance_does_not_count_deposits_as_gain(client, profiles):
    alice, _ = profiles
    account = _account(client, [alice])
    holding = _holding(client, account, "110")
    _operation(client, holding, "buy", "10", "100", _days_ago(300))
    _operation(client, holding, "buy", "5", "104", _days_ago(100))
    _operation(client, holding, "sell", "1", "108", _days_ago(50))

    created = client.post(
        "/api/savings-plan/accounts",
        json={"account_id": account, "started_on": _days_ago(200), "start_value": "1000.00"},
    )
    assert created.status_code == 201, created.text

    performance = client.get("/api/savings-plan/performance").json()
    row = performance["accounts"][0]
    assert row["current_value"] == "1540.00"
    assert row["net_invested"] == "412.00"  # 520 bought, 108 sold
    assert row["gain"] == "128.00"
    # 1000 + 520 * 100/200 - 108 * 50/200 = 1233
    assert row["return_rate"] == "10.38"
    assert Decimal(row["reference_gain"]) > 0
    assert row["reference_rate"] == "1.700"
    assert row["prices_updated_on"]
    for field in ("start_value", "net_invested", "current_value", "gain", "return_rate"):
        assert performance[field] == row[field]


def test_following_from_today_uses_the_current_value(client, profiles):
    alice, _ = profiles
    account = _account(client, [alice])
    holding = _holding(client, account, "110")
    _operation(client, holding, "buy", "10", "100", _days_ago(10))

    row = client.post(
        "/api/savings-plan/accounts",
        json={"account_id": account, "started_on": TODAY.isoformat()},
    ).json()

    assert row["start_value"] == "1100.00"
    assert row["gain"] == "0.00"
    assert row["return_rate"] == "0.00"


def test_operations_of_the_start_day_are_never_a_gain(client, profiles):
    alice, bob = profiles
    account = _account(client, [alice, bob])
    holding = _holding(client, account, "100")
    _operation(client, holding, "buy", "10", "100", _days_ago(10))
    _operation(client, holding, "buy", "2", "100", TODAY.isoformat())
    created = client.post(
        "/api/savings-plan/accounts",
        json={"account_id": account, "started_on": TODAY.isoformat()},
    ).json()
    assert created["account_start_value"] == "1000.00"
    assert (created["net_invested"], created["gain"]) == ("100.00", "0.00")

    for kind, quantity, net_invested in (("buy", "3", "250.00"), ("sell", "9", "-200.00")):
        _operation(client, holding, kind, quantity, "100", TODAY.isoformat())
        row = client.get("/api/savings-plan/performance").json()["accounts"][0]
        assert (row["net_invested"], row["gain"]) == (net_invested, "0.00")
        assert row["return_rate"] == "0.00"


def test_following_an_account_is_validated(client, profiles):
    alice, bob = profiles
    account = _account(client, [alice])
    url = "/api/savings-plan/accounts"
    today = {"account_id": account, "started_on": TODAY.isoformat()}

    assert client.post(url, json=today).status_code == 422  # no holdings yet
    _operation(client, _holding(client, account, "10"), "buy", "1", "10", _days_ago(10))
    assert client.post(url, json={**today, "started_on": _days_ago(5)}).status_code == 422
    assert client.post(url, json={**today, "started_on": _days_ago(-1)}).status_code == 422
    assert client.post(url, json={**today, "reference_rate": "-1"}).status_code == 422
    checking = _account(client, [alice], "checking")
    assert client.post(url, json={**today, "account_id": checking}).status_code == 422
    _activate(client, bob)
    private = _account(client, [bob])
    _activate(client, alice)
    assert client.post(url, json={**today, "account_id": private}).status_code == 404

    tracked = client.post(url, json=today)
    assert tracked.status_code == 201
    assert client.post(url, json=today).status_code == 409

    item = f"{url}/{tracked.json()['id']}"
    assert client.patch(item, json={"start_value": None}).status_code == 422
    assert client.patch(item, json={"started_on": _days_ago(-1)}).status_code == 422
    updated = client.patch(item, json={"started_on": _days_ago(5), "start_value": "8.00"}).json()
    assert updated["gain"] == "2.00"
    assert client.delete(item).status_code == 204
    empty = client.get("/api/savings-plan/performance").json()
    assert empty["accounts"] == []
    assert empty["gain"] == "0.00"
    assert empty["return_rate"] is None


def test_shared_account_reports_each_owner_share_and_follows_ownership(client, profiles):
    alice, bob = profiles
    account = _account(client, [alice, bob])
    holding = _holding(client, account, "110")
    _operation(client, holding, "buy", "10", "100", _days_ago(300))
    row = client.post(
        "/api/savings-plan/accounts",
        json={"account_id": account, "started_on": _days_ago(200), "start_value": "1000.00"},
    ).json()

    assert row["account_start_value"] == "1000.00"
    assert row["start_value"] == "500.00"
    assert row["current_value"] == "550.00"
    assert row["gain"] == "50.00"
    assert row["return_rate"] == "10.00"

    response = client.patch(f"/api/accounts/{account}", json={"owner_profile_ids": [bob]})
    assert response.status_code == 200, response.text
    assert client.get("/api/savings-plan/performance").json()["accounts"] == []


# --- Steps and journal ----------------------------------------------------- #
def test_step_lifecycle_dates_completion(client, profiles):
    url = "/api/savings-plan/steps"
    step = client.post(
        url, json={"title": "  Renforcer le PEA ", "target_amount": "5000.00"}
    ).json()
    assert step["title"] == "Renforcer le PEA"
    assert (step["status"], step["done_amount"], step["completed_on"]) == ("todo", "0.00", None)

    item = f"{url}/{step['id']}"
    partial = client.patch(item, json={"status": "in_progress", "done_amount": "1000.00"}).json()
    assert (partial["done_amount"], partial["target_amount"]) == ("1000.00", "5000.00")
    done = client.patch(item, json={"status": "done"}).json()
    assert done["completed_on"] == TODAY.isoformat()
    assert client.patch(item, json={"status": "todo"}).json()["completed_on"] is None
    assert client.patch(item, json={"target_amount": None}).json()["target_amount"] is None

    for invalid in ({"title": " "}, {"title": None}, {"status": "lost"}, {"done_amount": "-1"}):
        assert client.patch(item, json=invalid).status_code == 422
    assert client.delete(item).status_code == 204
    assert client.get(url).json() == []


def test_steps_list_dated_first_and_done_last(client, profiles):
    url = "/api/savings-plan/steps"
    for title, extra in (
        ("faite", {"status": "done", "due_date": _days_ago(9)}),
        ("sans date", {}),
        ("plus tard", {"due_date": _days_ago(-9)}),
        ("en retard", {"due_date": _days_ago(1)}),
    ):
        assert client.post(url, json={"title": title, **extra}).status_code == 201

    assert [item["title"] for item in client.get(url).json()] == [
        "en retard", "plus tard", "sans date", "faite",
    ]


def test_decision_journal_is_newest_first(client, profiles):
    url = "/api/savings-plan/decisions"
    old = client.post(url, json={"decided_on": _days_ago(20), "title": "Ancienne"}).json()
    client.post(
        url,
        json={
            "decided_on": _days_ago(2),
            "title": "Recente",
            "reason": "Raison",
            "review_condition": "Condition",
        },
    )
    assert [item["title"] for item in client.get(url).json()] == ["Recente", "Ancienne"]

    item = f"{url}/{old['id']}"
    assert client.patch(item, json={"reason": "Precisee"}).json()["reason"] == "Precisee"
    assert client.patch(item, json={"decided_on": None}).status_code == 422
    assert client.delete(item).status_code == 204


def test_plan_is_private_to_its_profile(client, profiles):
    alice, bob = profiles
    # Even a jointly owned account does not reveal the other owner's plan.
    account = _account(client, [alice, bob])
    _operation(client, _holding(client, account, "10"), "buy", "1", "10", _days_ago(10))
    base = "/api/savings-plan"
    items = [
        f"{base}/steps/{client.post(f'{base}/steps', json={'title': 'Privee'}).json()['id']}",
        base + "/decisions/" + str(
            client.post(
                f"{base}/decisions", json={"decided_on": TODAY.isoformat(), "title": "Privee"}
            ).json()["id"]
        ),
        base + "/accounts/" + str(
            client.post(
                f"{base}/accounts", json={"account_id": account, "started_on": TODAY.isoformat()}
            ).json()["id"]
        ),
    ]

    _activate(client, bob)
    assert client.get(f"{base}/steps").json() == []
    assert client.get(f"{base}/decisions").json() == []
    assert client.get(f"{base}/performance").json()["accounts"] == []
    for item in items:
        assert client.patch(item, json={}).status_code == 404
        assert client.delete(item).status_code == 404

    client.cookies.clear()
    for path in ("steps", "decisions", "performance"):
        assert client.get(f"{base}/{path}").status_code == 401


def test_migration_adds_plan_tables_and_backs_up_existing_data(tmp_path, monkeypatch):
    main, _ = load_app(tmp_path, monkeypatch)
    with TestClient(main.create_app()) as client:
        client.post("/api/profiles", json={"name": "Alice"})
    tables = ("savings_plan_steps", "savings_plan_decisions", "savings_plan_accounts")
    with sqlite3.connect(tmp_path / "moulaga.db") as connection:
        for table in tables:
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 33")

    main, _ = load_app(tmp_path, monkeypatch)
    with TestClient(main.create_app()) as client:
        assert [profile["name"] for profile in client.get("/api/profiles").json()] == ["Alice"]
    with sqlite3.connect(tmp_path / "moulaga.db") as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 34
        existing = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
    assert existing.issuperset(tables)
    assert len(list(tmp_path.glob("moulaga.backup-*-v33.db"))) == 1
