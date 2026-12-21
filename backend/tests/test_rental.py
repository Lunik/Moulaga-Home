"""Rental module: leases, rents, charges, statements, expenses and summary."""

from __future__ import annotations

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

    paid = client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-02", "amount_received": "650.00", "received_on": "2026-02-05"},
    )
    assert paid.status_code == 200
    partial = client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-03", "amount_received": "300.00"},
    )
    assert partial.status_code == 200
    # Upserting the same month replaces the amount instead of adding a row.
    client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-03", "amount_received": "350.00"},
    )
    out_of_lease = client.put(
        f"/api/rental/leases/{body['id']}/payments",
        json={"period": "2026-01", "amount_received": "650.00"},
    )
    assert out_of_lease.status_code == 422

    statuses = {
        rent["period"]: rent["status"]
        for rent in client.get(f"/api/rental/leases/{body['id']}/rents?year=2026").json()
    }
    assert statuses["2026-02"] == "paid"
    assert statuses["2026-03"] == "partial"
    assert statuses["2026-04"] == "unpaid"
    assert statuses["2026-07"] == "upcoming"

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
    # January to June are due by 2026-06-15 (payment day 1); June is unpaid.
    assert prop["rent_due_to_date"] == "3300.00"
    assert prop["outstanding_rent"] == "550.00"
    # Q1 uses the statement (280), Q2 the configured amount (300), plus yearly insurance.
    assert prop["charges"] == "700.00"
    assert prop["exceptional_expenses"] == "900.00"
    assert prop["net_income"] == "1150.00"
    assert prop["gross_yield"] == "5.00"
    assert prop["occupancy_rate"] == "100.00"
    assert prop["missing_statement_count"] == 0
    march = next(point for point in summary["months"] if point["period"] == "2026-03")
    assert march["exceptional_expenses"] == "900.00"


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
