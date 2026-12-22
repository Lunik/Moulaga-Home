"""Rental module: leases, rents, charges, statements, expenses and summary."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from conftest import load_app
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MOULAGA_SESSION_COOKIE_SECURE", "false")
    app_module, _ = load_app(tmp_path, monkeypatch)
    import app.routers.rental as rental

    monkeypatch.setattr(rental, "local_today", lambda: date(2026, 6, 15))
    with TestClient(app_module.create_app()) as test_client:
        created = test_client.post(
            "/api/profiles", json={"name": "Bailleur", "color": "#4f46e5"}
        )
        assert created.status_code == 201
        selected = test_client.post(f"/api/profiles/{created.json()['id']}/select", json={})
        assert selected.status_code == 200
        yield test_client


def _asset(client: TestClient, name: str = "Studio test") -> int:
    response = client.post(
        "/api/real-estate",
        json={
            "name": name,
            "property_type": "rental",
            "purchase_price": "120000.00",
            "ownership_share": "100.00",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _account(client: TestClient) -> int:
    response = client.post(
        "/api/accounts",
        json={"name": "Compte loyers", "type": "checking", "initial_balance": "0.00"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_lease_creates_recurring_income_and_tracks_rents(client):
    asset_id = _asset(client)
    account_id = _account(client)

    lease = client.post(
        "/api/rental/leases",
        json={
            "asset_id": asset_id,
            "tenant_name": "Locataire A",
            "start_date": "2026-02-10",
            "rent_amount": "600.00",
            "charges_amount": "50.00",
            "deposit_amount": "600.00",
            "payment_day": 5,
            "recurring_account_id": account_id,
        },
    )
    assert lease.status_code == 201, lease.text
    body = lease.json()
    assert body["monthly_total"] == "650.00"
    assert body["active"] is True
    series_id = body["recurring_series_id"]
    assert series_id is not None

    series = next(item for item in client.get("/api/recurring").json() if item["id"] == series_id)
    assert series["amount"] == "650.00"
    assert series["recurring_type"] == "rental_income"
    assert series["frequency"] == "monthly"

    # February (lease start) to December are expected; nothing before.
    rents = client.get(f"/api/rental/leases/{body['id']}/rents?year=2026").json()
    assert [rent["period"] for rent in rents][0] == "2026-02"
    assert len(rents) == 11

    recorded = client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-02", "amount_received": "650.00", "received_on": "2026-02-05"},
    )
    assert recorded.status_code == 200
    corrected = client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-03", "amount_received": "300.00"},
    )
    assert corrected.status_code == 200
    # Upserting the same month replaces the amount instead of adding a row.
    client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-03", "amount_received": "350.00"},
    )
    client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-04", "amount_received": "0.00"},
    )
    out_of_lease = client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-01", "amount_received": "650.00"},
    )
    assert out_of_lease.status_code == 422

    rents = {
        rent["period"]: rent
        for rent in client.get(f"/api/rental/leases/{body['id']}/rents?year=2026").json()
    }
    assert rents["2026-02"]["amount_received"] == "650.00"
    assert rents["2026-03"]["amount_received"] == "350.00"
    # A recorded zero is a value; a month without record is left to fill in.
    assert rents["2026-04"]["amount_received"] == "0.00"
    assert rents["2026-04"]["payment_id"] is not None
    assert rents["2026-05"]["payment_id"] is None
    # Rents carry no payment status.
    assert all("status" not in rent for rent in rents.values())

    # Changing the rent keeps the linked budget series aligned.
    updated = client.patch(f"/api/rental/leases/{body['id']}", json={"rent_amount": "620.00"})
    assert updated.status_code == 200
    series = next(item for item in client.get("/api/recurring").json() if item["id"] == series_id)
    assert series["amount"] == "670.00"

    # Ending the lease in the past ends the budget income too.
    client.patch(f"/api/rental/leases/{body['id']}", json={"end_date": "2026-05-31"})
    series = next(item for item in client.get("/api/recurring").json() if item["id"] == series_id)
    assert series["status"] == "ended"


def test_charges_default_quarterly_statements_and_summary(client):
    asset_id = _asset(client)
    account_id = _account(client)
    client.post(
        "/api/rental/leases",
        json={
            "asset_id": asset_id,
            "tenant_name": "Locataire B",
            "start_date": "2026-01-01",
            "rent_amount": "500.00",
            "charges_amount": "50.00",
        },
    )
    lease_id = client.get("/api/rental/leases").json()[0]["id"]
    for period in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05"):
        client.put(
            f"/api/rental/leases/{lease_id}/payments",
            json={"period": period, "amount_received": "550.00"},
        )

    condo = client.post(
        "/api/rental/charges",
        json={
            "asset_id": asset_id,
            "label": "Charges de copropriété",
            "amount": "300.00",
            "start_date": "2026-01-01",
            "recurring_account_id": account_id,
        },
    )
    assert condo.status_code == 201, condo.text
    condo_body = condo.json()
    assert condo_body["frequency"] == "quarterly"
    assert condo_body["annual_amount"] == "1200.00"
    # Q1 is complete on 2026-06-15; Q2 is still running.
    assert condo_body["missing_statement_periods"] == ["2026-01"]
    condo_series = next(
        item
        for item in client.get("/api/recurring").json()
        if item["id"] == condo_body["recurring_series_id"]
    )
    assert condo_series["amount"] == "-300.00"
    assert condo_series["frequency"] == "quarterly"
    assert condo_series["recurring_type"] == "rental_charge"

    insurance = client.post(
        "/api/rental/charges",
        json={
            "asset_id": asset_id,
            "kind": "insurance",
            "label": "Assurance PNO",
            "provider": "Assureur test",
            "amount": "120.00",
            "frequency": "yearly",
            "start_date": "2026-01-01",
            "statement_expected": False,
            "recurring_account_id": account_id,
        },
    ).json()
    assert insurance["missing_statement_periods"] == []
    insurance_series = next(
        item
        for item in client.get("/api/recurring").json()
        if item["id"] == insurance["recurring_series_id"]
    )
    assert insurance_series["recurring_type"] == "home_insurance"

    statement = client.post(
        "/api/rental/statements",
        json={
            "asset_id": asset_id,
            "charge_id": condo_body["id"],
            "period": "2026-01",
            "amount": "280.00",
            "recoverable_amount": "150.00",
        },
    )
    assert statement.status_code == 201
    upload = client.post(
        f"/api/rental/statements/{statement.json()['id']}/attachments",
        files={"file": ("decompte-t1.pdf", b"%PDF-1.4 synthetic", "application/pdf")},
    )
    assert upload.status_code == 201
    attachment_id = upload.json()["id"]
    download = client.get(
        f"/api/rental/statements/{statement.json()['id']}/attachments/{attachment_id}/download"
    )
    assert download.status_code == 200
    assert download.content == b"%PDF-1.4 synthetic"
    assert client.get("/api/rental/statements").json()[0]["attachment_count"] == 1
    charges = client.get("/api/rental/charges").json()
    assert next(c for c in charges if c["id"] == condo_body["id"])["missing_statement_periods"] == []

    expense = client.post(
        "/api/rental/expenses",
        json={
            "asset_id": asset_id,
            "spent_on": "2026-03-20",
            "kind": "repair",
            "label": "Remplacement chauffe-eau",
            "amount": "900.00",
        },
    )
    assert expense.status_code == 201
    invoice = client.post(
        f"/api/rental/expenses/{expense.json()['id']}/attachments",
        files={"file": ("facture.pdf", b"facture synthetique", "application/pdf")},
    )
    assert invoice.status_code == 201
    assert client.get("/api/rental/expenses?year=2026").json()[0]["attachment_count"] == 1
    assert client.get("/api/rental/expenses?year=2025").json() == []

    summary = client.get("/api/rental/summary?year=2026").json()
    assert len(summary["properties"]) == 1
    prop = summary["properties"][0]
    assert prop["rent_received"] == "2750.00"
    # January to June are due by 2026-06-15 (payment day 1); June is not recorded.
    assert prop["rent_due_to_date"] == "3300.00"
    assert "outstanding_rent" not in prop
    assert "outstanding_rent" not in summary
    # Q1 uses the statement (280), Q2 the configured amount (300), plus yearly insurance.
    assert prop["charges"] == "700.00"
    assert prop["exceptional_expenses"] == "900.00"
    assert prop["net_income"] == "1150.00"
    assert prop["gross_yield"] == "5.00"
    assert prop["occupancy_rate"] == "100.00"
    assert prop["missing_statement_count"] == 0
    march = next(point for point in summary["months"] if point["period"] == "2026-03")
    assert march["exceptional_expenses"] == "900.00"


def test_management_fees_keep_company_and_reduce_net_income_once(client):
    asset_id = _asset(client)
    account_id = _account(client)
    lease = client.post(
        "/api/rental/leases",
        json={
            "asset_id": asset_id,
            "tenant_name": "Locataire géré",
            "start_date": "2026-01-01",
            "rent_amount": "500.00",
        },
    ).json()
    client.put(
        f"/api/rental/leases/{lease['id']}/payments",
        json={"period": "2026-01", "amount_received": "500.00"},
    )
    response = client.post(
        "/api/rental/charges",
        json={
            "asset_id": asset_id,
            "kind": "management",
            "label": "Honoraires de gestion",
            "provider": "Agence test",
            "amount": "40.00",
            "frequency": "monthly",
            "start_date": "2026-01-01",
            "statement_expected": False,
            "recurring_account_id": account_id,
        },
    )
    assert response.status_code == 201, response.text
    fee = response.json()
    assert (fee["provider"], fee["annual_amount"]) == ("Agence test", "480.00")

    def linked_series() -> dict:
        return next(
            item
            for item in client.get("/api/recurring").json()
            if item["id"] == fee["recurring_series_id"]
        )

    series = linked_series()
    assert series["amount"] == "-40.00"
    assert series["frequency"] == "monthly"
    assert series["recurring_type"] == "rental_charge"

    # January to June are started on 2026-06-15: six monthly fees, counted once.
    prop = client.get("/api/rental/summary?year=2026").json()["properties"][0]
    assert prop["charges"] == "240.00"
    assert prop["net_income"] == "260.00"
    assert prop["net_yield"] == "4.60"

    updated = client.patch(
        f"/api/rental/charges/{fee['id']}",
        json={"provider": "Autre agence", "amount": "42.00"},
    ).json()
    assert (updated["provider"], updated["amount"]) == ("Autre agence", "42.00")
    assert linked_series()["amount"] == "-42.00"


def test_rate_based_management_fees_follow_rents(client):
    asset_id = _asset(client)
    account_id = _account(client)
    lease = client.post(
        "/api/rental/leases",
        json={
            "asset_id": asset_id,
            "tenant_name": "Locataire au taux",
            "start_date": "2026-01-01",
            "rent_amount": "500.00",
            "charges_amount": "43.21",
        },
    ).json()
    base = {
        "asset_id": asset_id,
        "kind": "management",
        "label": "Honoraires de gestion",
        "provider": "Agence test",
        "frequency": "monthly",
        "start_date": "2026-01-01",
        "statement_expected": False,
    }
    # Neither amount nor rate, wrong kind and wrong frequency are refused.
    assert client.post("/api/rental/charges", json=base).status_code == 422
    for invalid in ({"kind": "insurance"}, {"frequency": "quarterly"}):
        response = client.post(
            "/api/rental/charges", json={**base, "fee_rate": "6.00", **invalid}
        )
        assert response.status_code == 422

    created = client.post(
        "/api/rental/charges",
        json={**base, "fee_rate": "6.00", "recurring_account_id": account_id},
    )
    assert created.status_code == 201, created.text
    fee = created.json()
    # 543.21 x 6 % = 32.59 before tax, + 20 % VAT = 6.52.
    assert (fee["amount"], fee["fee_vat_rate"]) == ("39.11", "20.00")
    assert fee["annual_amount"] == "469.32"

    def series_amount() -> str:
        return next(
            item["amount"]
            for item in client.get("/api/recurring").json()
            if item["id"] == fee["recurring_series_id"]
        )

    def summary() -> dict:
        return client.get("/api/rental/summary?year=2026").json()["properties"][0]

    assert series_amount() == "-39.11"

    # Only received rents bear fees: a full month, a partial one, nothing afterwards.
    assert summary()["charges"] == "0.00"
    for period, amount in (("2026-01", "543.21"), ("2026-02", "200.00")):
        client.put(
            f"/api/rental/leases/{lease['id']}/payments",
            json={"period": period, "amount_received": amount},
        )
    assert summary()["charges"] == "53.51"
    assert summary()["net_income"] == "689.70"

    def rents() -> dict:
        response = client.get(f"/api/rental/leases/{lease['id']}/rents?year=2026")
        return {
            rent["period"]: (rent["management_fees"], rent["net_amount"])
            for rent in response.json()
        }

    # Recorded months are net of their fees, the others net of the expected ones.
    assert rents()["2026-01"] == ("39.11", "504.10")
    assert rents()["2026-02"] == ("14.40", "185.60")
    assert rents()["2026-12"] == ("39.11", "504.10")
    # (543.21 - 39.11) x 12 / 120000
    assert summary()["net_yield"] == "5.04"

    # The agency statement replaces the computed fee of its month.
    client.post(
        "/api/rental/statements",
        json={
            "asset_id": asset_id,
            "charge_id": fee["id"],
            "period": "2026-01",
            "amount": "40.00",
        },
    )
    assert summary()["charges"] == "54.40"
    assert rents()["2026-01"] == ("40.00", "503.21")

    # A rent change updates the planned fee and its budget series, not past months.
    client.patch(f"/api/rental/leases/{lease['id']}", json={"rent_amount": "556.79"})
    assert client.get("/api/rental/charges").json()[0]["amount"] == "43.20"
    assert series_amount() == "-43.20"
    assert summary()["charges"] == "54.40"

    # Fixed amount and back to a rate.
    fixed = client.patch(
        f"/api/rental/charges/{fee['id']}",
        json={"fee_rate": None, "fee_vat_rate": None, "amount": "50.00"},
    ).json()
    assert (fixed["amount"], fixed["fee_rate"], fixed["fee_vat_rate"]) == ("50.00", None, None)
    assert series_amount() == "-50.00"
    rated = client.patch(
        f"/api/rental/charges/{fee['id']}", json={"fee_rate": "5.00", "fee_vat_rate": "0"}
    ).json()
    assert rated["amount"] == "30.00"
    assert series_amount() == "-30.00"

    # Without any lease left nothing is planned.
    assert client.delete(f"/api/rental/leases/{lease['id']}").status_code == 204
    assert client.get("/api/rental/charges").json()[0]["amount"] == "0.00"
    assert series_amount() == "0.00"


def test_fixed_management_fee_is_shared_between_simultaneous_leases(client):
    asset_id = _asset(client)
    leases = [
        client.post(
            "/api/rental/leases",
            json={
                "asset_id": asset_id,
                "tenant_name": f"Colocataire {index}",
                "start_date": start,
                "rent_amount": "300.00",
            },
        ).json()["id"]
        for index, start in enumerate(("2026-01-01", "2026-02-01", "2026-02-01"))
    ]

    def month(lease_id: int, period: str) -> tuple[str, str]:
        rents = client.get(f"/api/rental/leases/{lease_id}/rents?year=2026").json()
        rent = next(item for item in rents if item["period"] == period)
        return rent["management_fees"], rent["net_amount"]

    assert month(leases[0], "2026-01") == ("0.00", "300.00")
    client.post(
        "/api/rental/charges",
        json={
            "asset_id": asset_id,
            "kind": "management",
            "label": "Honoraires de gestion",
            "amount": "50.00",
            "frequency": "monthly",
            "start_date": "2026-01-01",
        },
    )
    assert month(leases[0], "2026-01") == ("50.00", "250.00")
    # Shares are rounded without losing a cent: 50.00 in total.
    assert [month(lease_id, "2026-02")[0] for lease_id in leases] == ["16.67", "16.66", "16.67"]

    # A fixed fee stays due when nothing was received.
    client.put(
        f"/api/rental/leases/{leases[0]}/payments",
        json={"period": "2026-01", "amount_received": "0.00"},
    )
    assert month(leases[0], "2026-01") == ("50.00", "-50.00")


def test_v32_rental_charges_gain_optional_fee_rate(tmp_path, monkeypatch):
    monkeypatch.setenv("MOULAGA_SESSION_COOKIE_SECURE", "false")
    app_module, _ = load_app(tmp_path, monkeypatch)
    with TestClient(app_module.create_app()):
        pass
    db_path = tmp_path / "moulaga.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("ALTER TABLE rental_charges DROP COLUMN fee_rate")
        connection.execute("ALTER TABLE rental_charges DROP COLUMN fee_vat_rate")
        connection.execute(
            "INSERT INTO real_estate_assets "
            "(id, name, property_type, purchase_price, ownership_share, created_at) "
            "VALUES (1, 'Bien v32', 'rental', 1000, 100, CURRENT_TIMESTAMP)"
        )
        connection.execute(
            "INSERT INTO rental_charges "
            "(id, asset_id, kind, label, amount, frequency, start_date, created_at) "
            "VALUES (1, 1, 'management', 'Gestion v32', 45.5, 'monthly', '2026-01-01', "
            "CURRENT_TIMESTAMP)"
        )
        connection.execute("PRAGMA user_version = 32")

    for _ in range(2):
        app_module, _ = load_app(tmp_path, monkeypatch)
        with TestClient(app_module.create_app()):
            pass
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT label, amount, fee_rate, fee_vat_rate FROM rental_charges"
        ).fetchall() == [("Gestion v32", 45.5, None, None)]
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 33
    # The second start is a no-op: a single backup was taken.
    assert len(list(tmp_path.glob("moulaga.backup-*-v32.db"))) == 1


def test_rental_resources_follow_asset_ownership(client):
    asset_id = _asset(client)
    lease = client.post(
        "/api/rental/leases",
        json={
            "asset_id": asset_id,
            "tenant_name": "Locataire C",
            "start_date": "2026-01-01",
            "rent_amount": "400.00",
        },
    ).json()
    payment = client.put(
        f"/api/rental/leases/{lease['id']}/payments",
        json={"period": "2026-01", "amount_received": "400.00"},
    ).json()
    upload = client.post(
        f"/api/rental/payments/{payment['id']}/attachments",
        files={"file": ("quittance.pdf", b"quittance synthetique", "application/pdf")},
    )
    assert upload.status_code == 201

    other = client.post("/api/profiles", json={"name": "Autre", "color": "#16c79a"})
    client.post(f"/api/profiles/{other.json()['id']}/select", json={})
    assert client.get("/api/rental/leases").json() == []
    assert client.get(f"/api/rental/leases/{lease['id']}/rents").status_code == 404
    assert client.get(f"/api/rental/payments/{payment['id']}/attachments").status_code == 404
    assert client.patch(
        f"/api/rental/leases/{lease['id']}", json={"tenant_name": "Intrus"}
    ).status_code == 404
    assert client.post(
        "/api/rental/expenses",
        json={
            "asset_id": asset_id,
            "spent_on": "2026-01-01",
            "label": "Intrusion",
            "amount": "1.00",
        },
    ).status_code == 404
    assert client.get("/api/rental/summary").json()["properties"] == []


def test_deleting_asset_removes_rental_rows_and_files(client, tmp_path):
    asset_id = _asset(client)
    lease = client.post(
        "/api/rental/leases",
        json={
            "asset_id": asset_id,
            "tenant_name": "Locataire D",
            "start_date": "2026-01-01",
            "rent_amount": "400.00",
        },
    ).json()
    payment = client.put(
        f"/api/rental/leases/{lease['id']}/payments",
        json={"period": "2026-01", "amount_received": "400.00"},
    ).json()
    upload = client.post(
        f"/api/rental/payments/{payment['id']}/attachments",
        files={"file": ("quittance.pdf", b"quittance a supprimer", "application/pdf")},
    )
    assert upload.status_code == 201
    rents = client.get(f"/api/rental/leases/{lease['id']}/rents?year=2026").json()
    assert rents[0]["attachment_count"] == 1
    stored = [path for path in (tmp_path / "attached").rglob("quittance.pdf")]
    assert len(stored) == 1

    assert client.delete(f"/api/real-estate/{asset_id}").status_code == 204
    assert client.get("/api/rental/leases").json() == []
    assert not stored[0].exists()


def test_summary_and_lists_are_separated_per_property(client):
    first = _asset(client, "Appartement A")
    second = _asset(client, "Appartement B")
    for asset_id, rent in ((first, "500.00"), (second, "800.00")):
        lease = client.post(
            "/api/rental/leases",
            json={
                "asset_id": asset_id,
                "tenant_name": f"Locataire {asset_id}",
                "start_date": "2026-01-01",
                "rent_amount": rent,
            },
        ).json()
        client.put(
            f"/api/rental/leases/{lease['id']}/payments",
            json={"period": "2026-01", "amount_received": rent},
        )

    combined = client.get("/api/rental/summary?year=2026").json()
    assert [item["asset_name"] for item in combined["properties"]] == [
        "Appartement A",
        "Appartement B",
    ]
    assert combined["rent_received"] == "1300.00"

    only_second = client.get(f"/api/rental/summary?year=2026&asset_id={second}").json()
    assert [item["asset_id"] for item in only_second["properties"]] == [second]
    assert only_second["rent_received"] == "800.00"
    january = next(point for point in only_second["months"] if point["period"] == "2026-01")
    assert january["rent_received"] == "800.00"

    leases = client.get(f"/api/rental/leases?asset_id={first}").json()
    assert [lease["asset_id"] for lease in leases] == [first]
    assert client.get("/api/rental/summary?asset_id=999").status_code == 404


def test_rental_documents_appear_in_document_center(client):
    asset_id = _asset(client)
    lease = client.post(
        "/api/rental/leases",
        json={
            "asset_id": asset_id,
            "tenant_name": "Locataire E",
            "start_date": "2026-01-01",
            "rent_amount": "400.00",
        },
    ).json()
    paid = client.put(
        f"/api/rental/leases/{lease['id']}/payments",
        json={"period": "2026-01", "amount_received": "400.00"},
    ).json()
    unreceipted = client.put(
        f"/api/rental/leases/{lease['id']}/payments",
        json={"period": "2026-02", "amount_received": "400.00"},
    ).json()
    client.post(
        f"/api/rental/payments/{paid['id']}/attachments",
        files={"file": ("quittance.pdf", b"quittance", "application/pdf")},
    )
    statement = client.post(
        "/api/rental/statements",
        json={"asset_id": asset_id, "period": "2026-04", "amount": "300.00"},
    ).json()
    expense = client.post(
        "/api/rental/expenses",
        json={
            "asset_id": asset_id,
            "spent_on": "2026-05-02",
            "label": "Serrurier",
            "amount": "150.00",
            "kind": "repair",
        },
    ).json()
    client.post(
        f"/api/rental/expenses/{expense['id']}/attachments",
        files={"file": ("facture.pdf", b"facture", "application/pdf")},
    )

    center = client.get("/api/documents").json()
    documents = {item["kind"]: item for item in center["documents"]}
    assert documents["rental_payment"]["resource_label"] == "Loyer 2026-01"
    assert documents["rental_payment"]["resource_context"] == "Studio test · Locataire E"
    assert documents["rental_expense"]["resource_context"] == "Studio test · Réparation"
    assert client.get(documents["rental_expense"]["download_url"]).content == b"facture"
    missing = {
        (item["kind"], item["resource_id"])
        for item in center["resources_without_documents"]
        if item["kind"].startswith("rental_")
    }
    # The unreceipted February rent and the bare statement are both missing.
    assert missing == {
        ("rental_payment", unreceipted["id"]),
        ("rental_statement", statement["id"]),
    }

    for kind, resource_id in missing:
        ignored = client.post(f"/api/documents/resources/{kind}/{resource_id}/ignored")
        assert ignored.status_code == 204
    center = client.get("/api/documents").json()
    assert all(
        not item["kind"].startswith("rental_") for item in center["resources_without_documents"]
    )
    assert {item["kind"] for item in center["ignored_resources"]} == {
        "rental_payment",
        "rental_statement",
    }
