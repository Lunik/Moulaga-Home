"""Contracts for the transaction-free synthetic demonstration seed."""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import load_app
from fastapi.testclient import TestClient


def _load_seed(tmp_path, monkeypatch):
    monkeypatch.setenv("MOULAGA_SESSION_COOKIE_SECURE", "false")
    main, _ = load_app(tmp_path, monkeypatch)
    # The profile/session router is introduced alongside this seed contract.
    # Reload its dependency chain because the shared legacy test loader predates
    # that router and does not reload it after changing MOULAGA_DATA_DIR.
    import app.account_access
    import app.account_balances
    import app.recurring_budget
    import app.routers.accounts
    import app.routers.budget
    import app.routers.profiles
    import app.routers.recurring
    import app.routers.update_prompts
    import app.routers.wealth
    import app.routers.work

    for module in (
        app.routers.profiles,
        app.account_access,
        app.account_balances,
        app.recurring_budget,
        app.routers.budget,
        app.routers.accounts,
        app.routers.recurring,
        app.routers.update_prompts,
        app.routers.wealth,
        app.routers.work,
    ):
        importlib.reload(module)
    importlib.reload(main)
    import app.commands.seed_demo as seed

    importlib.reload(seed)
    return main, seed


def _month_period(offset: int) -> str:
    today = date.today()
    month_index = today.year * 12 + today.month - 1 + offset
    return f"{month_index // 12:04d}-{month_index % 12 + 1:02d}"


def test_seed_demo_populates_current_product_contract(tmp_path, monkeypatch):
    main, seed = _load_seed(tmp_path, monkeypatch)
    result = asyncio.run(seed.seed_demo())
    assert result.accounts == 11
    assert result.snapshots == 313
    assert result.categories == 12
    assert result.recurring == 23
    assert result.debts == 4
    assert result.real_estate_assets == 4
    assert result.holdings == 8
    assert result.holding_operations == 14
    assert result.households == 1
    assert result.snapshot_attachments == 2
    assert result.recurring_attachments == 2
    assert result.debt_attachments == 1
    assert result.real_estate_attachments == 1
    assert result.profiles == 3
    assert result.contracts == 5
    assert result.contract_attachments == 1
    assert result.payslips == 11
    assert result.payslip_attachments == 1
    assert result.rental_leases == 3
    assert result.rental_payments == 33
    assert result.rental_charges == 6
    assert result.rental_statements == 7
    assert result.rental_expenses == 2
    assert result.rental_attachments == 3
    assert result.savings_plan_steps == 5
    assert result.savings_plan_decisions == 2
    assert result.savings_plan_accounts == 2

    with TestClient(main.create_app()) as client:
        profiles = client.get("/api/profiles").json()
        assert {profile["name"] for profile in profiles} == {
            "Alice demo",
            "Bob demo",
            "Chloe demo",
        }
        assert profiles[0]["role"] == "admin"
        alice_profile = next(profile for profile in profiles if profile["name"] == "Alice demo")
        bob_profile = next(profile for profile in profiles if profile["name"] == "Bob demo")
        chloe_profile = next(profile for profile in profiles if profile["name"] == "Chloe demo")
        assert chloe_profile["has_pin"] is True
        assert client.post(f"/api/profiles/{alice_profile['id']}/select", json={}).status_code == 200

        accounts = client.get("/api/accounts").json()
        assert len(accounts) == 9
        assert len({account["balance"] for account in accounts}) > 6
        alice_account = next(
            account
            for account in accounts
            if account["name"] == "Compte personnel Alice demo"
        )
        joint_account = next(
            account
            for account in accounts
            if account["name"] == "Compte joint Alice Bob demo"
        )
        rounding_account = next(
            account
            for account in accounts
            if account["name"] == "Compte partage arrondi demo"
        )
        assert alice_account["balance"] == "5562.44"
        assert joint_account["balance"] == "1700.00"
        assert rounding_account["balance"] == "33.34"
        alice_ownership = client.get(
            f"/api/profiles/{alice_profile['id']}/ownership"
        ).json()
        assert set(alice_ownership["account_ids"]).issuperset(
            {alice_account["id"], joint_account["id"], rounding_account["id"]}
        )
        assert client.post(f"/api/profiles/{bob_profile['id']}/select", json={}).status_code == 200
        bob_accounts = client.get("/api/accounts").json()
        bob_account = next(
            account
            for account in bob_accounts
            if account["name"] == "Compte personnel Bob demo"
        )
        assert bob_account["balance"] == "2750.00"
        assert next(
            account
            for account in bob_accounts
            if account["name"] == "Compte joint Alice Bob demo"
        )["balance"] == "1700.00"
        assert next(
            account
            for account in bob_accounts
            if account["name"] == "Compte partage arrondi demo"
        )["balance"] == "33.33"
        assert client.post(f"/api/profiles/{chloe_profile['id']}/select", json={}).status_code == 401
        assert client.post(
            f"/api/profiles/{chloe_profile['id']}/select", json={"pin": "1234"}
        ).status_code == 200
        chloe_accounts = client.get("/api/accounts").json()
        assert len(chloe_accounts) == 1
        assert chloe_accounts[0]["name"] == "Compte partage arrondi demo"
        assert chloe_accounts[0]["balance"] == "33.33"
        assert client.post(f"/api/profiles/{alice_profile['id']}/select", json={}).status_code == 200
        assert next(account for account in accounts if account["name"] == "PEA demo")[
            "balance"
        ] == "2634.00"
        assert next(
            account for account in accounts if account["name"] == "Livret epargne demo"
        )["missing_snapshot_periods"] == [_month_period(-2)]
        assert next(
            account for account in accounts if account["name"] == "Wallet crypto demo"
        )["missing_snapshot_periods"] == [_month_period(-1)]
        archived_account = next(
            account
            for account in client.get("/api/accounts?include_archived=true").json()
            if account["name"] == "Compte cloture demo"
        )
        assert archived_account["missing_snapshot_periods"] == []
        institution_history = client.get("/api/accounts/institution-history").json()
        assert [
            point["balance"]
            for point in institution_history
            if point["institution"] == "Crédit Agricole"
        ] == ["900.00", "600.00", "250.00", "0.00"]
        paths = client.get("/api/openapi.json").json()["paths"]
        update_prompts = client.get("/api/update-prompts").json()["prompts"]
        update_prompt_kinds = {item["kind"] for item in update_prompts}
        assert {
            "missing_account_statement",
            "stale_recurring_amount",
            "stale_holding_value",
            "stale_holding_operations",
            "stale_real_estate_value",
            "stale_debt_balance",
            "missing_documents",
            "stale_work_contract",
            "missing_payslip",
            "stale_pension_profile",
            "review_recurring_catalog",
            "review_new_assets",
        }.issubset(update_prompt_kinds)
        assert all(
            item["recurrence_days"] is None or item["recurrence_days"] >= 30
            for item in update_prompts
        )
        assert all(
            item["ignore_mode"] == "document"
            for item in update_prompts
            if item["kind"] == "missing_documents"
        )
        assert "/api/update-prompts" in paths

        recurring = client.get("/api/recurring").json()
        assert len(recurring) == 19
        assert any(item["amount_type"] == "variable" for item in recurring)
        assert sum(item["recurring_type"] == "salary" for item in recurring) == 1
        assert len({item["account_id"] for item in recurring}) > 1
        assert len({item["recurring_type"] for item in recurring}) > 1
        assert len({item["category_id"] for item in recurring}) > 1
        assert any(
            item["recurring_type"] == "uncategorized"
            and item["category_id"] is None
            and item["status"] == "paused"
            for item in recurring
        )
        assert {item["frequency"] for item in recurring} == {
            "weekly",
            "monthly",
            "quarterly",
            "yearly",
        }
        salary = next(item for item in recurring if item["label"] == "Salaire mensuel")
        assert salary["amount"] == "3126.50"
        assert salary["account_id"] == alice_account["id"]
        assert {
            item["label"]
            for item in recurring
            if item["account_id"] == joint_account["id"]
        }.issuperset(
            {
                "Courses compte joint demo",
                "Remboursement · Pret immobilier demo",
                "Assurance · Pret immobilier demo",
            }
        )
        internet_series = next(
            item for item in recurring if item["label"] == "Abonnement internet"
        )
        categories = {
            item["name"]: item for item in client.get("/api/categories").json()
        }
        assert categories["Charges du logement"]["parent_id"] == categories["Logement"][
            "id"
        ]
        assert categories["Electricite"]["parent_id"] == categories[
            "Charges du logement"
        ]["id"]
        assert categories["Internet"]["parent_id"] == categories[
            "Charges du logement"
        ]["id"]
        assert internet_series["category_id"] == categories["Internet"]["id"]

        debts = client.get("/api/debts").json()
        mortgage = next(item for item in debts if item["name"] == "Pret immobilier demo")
        assert mortgage["recurring_series_repayment_id"] == next(
            item["id"]
            for item in recurring
            if item["label"] == "Remboursement · Pret immobilier demo"
        )
        assert mortgage["recurring_series_insurance_id"] == next(
            item["id"]
            for item in recurring
            if item["label"] == "Assurance · Pret immobilier demo"
        )
        real_estate = client.get("/api/real-estate").json()
        shared_home = next(
            item for item in real_estate if item["name"] == "Maison commune demo"
        )
        assert mortgage["id"] in shared_home["debt_ids"]

        contracts = client.get("/api/work/contracts").json()
        assert len(contracts) == 4
        assert {item["contract_type"] for item in contracts} == {
            "Alternance",
            "CDD",
            "CDI",
            "Stage",
        }
        current_contract = next(
            item for item in contracts if item["employer"] == "Tech Corp Solutions"
        )
        previous_contract = next(
            item for item in contracts if item["contract_type"] == "CDD"
        )
        apprenticeship_contract = next(
            item for item in contracts if item["contract_type"] == "Alternance"
        )
        internship_contract = next(
            item for item in contracts if item["contract_type"] == "Stage"
        )
        assert current_contract["recurring_series_id"] == salary["id"]
        assert current_contract["payment_period_months"] == 12
        assert current_contract["attachment_count"] == 1
        assert previous_contract["recurring_series_id"] is None
        assert previous_contract["attachment_count"] == 0
        assert previous_contract["end_date"] == "2021-08-31"
        assert apprenticeship_contract["position"] == "Développeur en alternance"
        assert apprenticeship_contract["status"] == "ended"
        assert internship_contract["position"] == "Stagiaire développement web"
        assert internship_contract["status"] == "ended"

        payslips = client.get("/api/work/payslips").json()
        assert len(payslips) == 9
        same_month = [item for item in payslips if item["period"] == "2026-05"]
        assert sorted(item["gross_salary"] for item in same_month) == ["0.00", "4333.33"]
        assert payslips[0]["period"] == "2026-09"
        assert payslips[0]["net_after_tax"] == salary["amount"]
        assert len(payslips[0]["attachments"]) == 1
        assert "2026-08" not in {
            item["period"]
            for item in payslips
            if item["contract_id"] == current_contract["id"]
        }
        assert {item["contract_id"] for item in payslips} == {
            current_contract["id"],
            previous_contract["id"],
            apprenticeship_contract["id"],
        }

        work_summary = client.get("/api/work/summary").json()
        assert work_summary["active_contracts_count"] == 1
        assert work_summary["latest_net_after_tax"] == salary["amount"]
        assert work_summary["declared_validated_quarters"] == 59
        assert work_summary["payslip_quarters"] == 11
        assert work_summary["validated_quarters"] == 70

        pension = client.get("/api/work/pension").json()
        assert pension["birth_month"] == 8
        assert pension["estimated_total_quarters"] == 70
        assert pension["quarter_calculation"] == [
            {
                "year": 2026,
                "gross_salary": "21666.65",
                "quarter_threshold": "1803.00",
                "validated_quarters": 4,
                "next_quarter_remaining": None,
            },
            {
                "year": 2021,
                "gross_salary": "3500.00",
                "quarter_threshold": "1537.50",
                "validated_quarters": 2,
                "next_quarter_remaining": "1112.50",
            },
            {
                "year": 2011,
                "gross_salary": "1800.00",
                "quarter_threshold": "1800.00",
                "validated_quarters": 1,
                "next_quarter_remaining": "1800.00",
            },
            {
                "year": 2010,
                "gross_salary": "7088.00",
                "quarter_threshold": "1772.00",
                "validated_quarters": 4,
                "next_quarter_remaining": None,
            },
        ]
        projection = pension["projection"]
        assert projection["reference_annual_gross"] == "51999.96"
        assert projection["simulated_end_annual_gross"] == "36000.00"
        assert projection["payslip_count"] == 9
        assert projection["covered_years"] == [2026, 2021, 2011, 2010]
        assert [scenario["kind"] for scenario in projection["scenarios"]] == [
            "long_career",
            "legal_age",
            "full_rate_automatic",
        ]
        assert projection["scenarios"][0]["projected_quarters"] == 177
        assert projection["long_career"] == {
            "status": "eligible",
            "cutoff_year": 2011,
            "required_early_quarters": 5,
            "entered_early_quarters": 5,
            "projected_quarters_at_63": 177,
            "required_total_quarters": 172,
        }

        documents = client.get("/api/documents").json()
        assert documents["stats"]["total_documents"] == 8
        assert documents["stats"]["missing_resources"] > 12
        assert {item["kind"] for item in documents["documents"]} == {
            "snapshot",
            "recurring",
            "debt",
            "real_estate",
            "work_contract",
            "payslip",
        }
        assert any(
            item["original_name"] == "bulletin-salaire-demo.txt"
            for item in documents["documents"]
        )
        assert any(
            item["kind"] == "work_contract"
            and item["original_name"] == "contrat-travail-demo.txt"
            and item["reference"] == "2021-09-01"
            for item in documents["documents"]
        )
        assert any(
            item["kind"] == "payslip"
            and item["original_name"] == "bulletin-paie-2026-09-demo.txt"
            and item["reference"] == "2026-09"
            for item in documents["documents"]
        )
        assert len(documents["kinds"]) == 9
        assert len(documents["ignored_resources"]) == 1
        assert documents["ignored_resources"][0]["label"] == "Budget carburant"
        assert all(
            item["label"] != "Budget carburant"
            for item in documents["resources_without_documents"]
        )

        overview = client.get("/api/overview").json()
        assert float(overview["income_current_month"]) > 0
        assert float(overview["expenses_current_month"]) > 0
        assert Decimal(overview["net_current_month"]) == (
            Decimal(overview["income_current_month"])
            - Decimal(overview["expenses_current_month"])
        )
        assert client.get("/api/budget/overview").status_code == 200
        assert len(client.get("/api/stats/monthly").json()) == 12

        source_flows = client.get(
            "/api/budget/cashflow",
            params={"by": "source"},
        ).json()
        category_flows = client.get(
            "/api/budget/cashflow",
            params={"by": "category"},
        ).json()
        assert any(float(flow["inflow"]) > 0 for flow in source_flows)
        assert any(float(flow["outflow"]) > 0 for flow in category_flows)
        monthly_source_flows = client.get(
            "/api/budget/cashflow",
            params={"by": "source", "months": 1},
        ).json()
        yearly_source_flows = client.get(
            "/api/budget/cashflow",
            params={"by": "source", "months": 12},
        ).json()
        assert sum(Decimal(flow["inflow"]) for flow in yearly_source_flows) == (
            12 * sum(Decimal(flow["inflow"]) for flow in monthly_source_flows)
        )
        spending = client.get("/api/budget/spending").json()
        logement_spending = next(
            item for item in spending if item["category_name"] == "Logement"
        )
        assert logement_spending["amount"] != "0.00"
        charges_spending = next(
            child
            for child in logement_spending["children"]
            if child["category_name"] == "Charges du logement"
        )
        assert {child["category_name"] for child in charges_spending["children"]} == {
            "Electricite",
            "Internet",
        }

        net_worth = client.get("/api/networth/overview").json()
        assert net_worth["net_worth"] != "0.00"
        assert client.get("/api/networth/history").json()
        holdings = client.get("/api/holdings").json()
        assert len({item["account_id"] for item in holdings}) == 3
        assert any(float(item["gain"]) > 0 for item in holdings)
        assert any(float(item["gain"]) < 0 for item in holdings)
        assert any(
            item["quantity"] == "0.0000000000" and float(item["realized_gain"]) > 0
            for item in holdings
        )
        assert any(
            item["quantity"] == "0.0000000000" and float(item["realized_gain"]) < 0
            for item in holdings
        )
        assert len({item["market_value"] for item in holdings}) > 1
        etfs = [item for item in holdings if item["name"] == "ETF Monde"]
        assert len(etfs) == 2
        assert len({item["account_id"] for item in etfs}) == 2
        etf = next(item for item in etfs if item["quantity"] == "12.0000000000")
        assert etf["quantity"] == "12.0000000000"
        assert etf["average_price"] == "85.000000"
        assert etf["operation_count"] == 4
        bitcoin = next(item for item in holdings if item["symbol"] == "BTC")
        assert bitcoin["asset_class"] == "crypto"
        assert bitcoin["quantity"] == "0.1250000001"
        assert bitcoin["operation_count"] == 1
        token = next(item for item in holdings if item["symbol"] == "JETON")
        assert token["average_price"] == "0.009872"
        token_operations = client.get(f"/api/holdings/{token['id']}/operations").json()
        assert [item["unit_price"] for item in token_operations] == ["0.00000", "0.01234"]
        operations = client.get(f"/api/holdings/{etf['id']}/operations").json()
        assert len(operations) == 4
        assert {item["operation_type"] for item in operations} == {"buy", "sell"}
        all_operations = client.get("/api/holding-operations").json()
        assert len(all_operations) == 14
        assert any(
            item["operation_type"] == "sell" and float(item["realized_gain"] or 0) > 0
            for item in all_operations
        )
        assert any(
            item["operation_type"] == "sell" and float(item["realized_gain"] or 0) < 0
            for item in all_operations
        )
        assert [item["occurred_on"] for item in all_operations] == sorted(
            [item["occurred_on"] for item in all_operations],
            reverse=True,
        )
        assert {item["holding_id"] for item in all_operations}.issuperset(
            {item["id"] for item in etfs}
        )
        asset_performance = client.get("/api/holdings/performance").json()
        assert len(asset_performance) == 4
        assert [item["period"] for item in asset_performance] == sorted(
            item["period"] for item in asset_performance
        )
        assert all(float(item["market_value"]) > 0 for item in asset_performance)
        assert any(float(item["gain"]) != 0 for item in asset_performance)
        portfolio_performance = client.get("/api/portfolio/performance").json()
        assert len(portfolio_performance) == 4
        assert all(float(item["market_value"]) > 0 for item in portfolio_performance)

        assert not any("transaction" in path for path in paths)
        assert "/api/recurring/detect" not in paths
        assert "/api/recurring/changes" not in paths

    with sqlite3.connect(tmp_path / "moulaga.db") as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert "transactions" not in tables
    assert "transaction_attachments" not in tables
    assert "categorization_rules" not in tables
    assert "merchant_identities" not in tables


def test_seed_demo_scopes_multi_user_resources_through_routes(tmp_path, monkeypatch):
    main, seed = _load_seed(tmp_path, monkeypatch)
    asyncio.run(seed.seed_demo())

    with TestClient(main.create_app()) as client:
        profiles = {
            profile["name"]: profile for profile in client.get("/api/profiles").json()
        }
        alice = profiles["Alice demo"]
        bob = profiles["Bob demo"]
        chloe = profiles["Chloe demo"]

        assert client.post(f"/api/profiles/{alice['id']}/select", json={}).status_code == 200
        alice_ownership = client.get(f"/api/profiles/{alice['id']}/ownership").json()
        assert len(alice_ownership["work_contract_ids"]) == 4
        assert len(alice_ownership["pension_profile_ids"]) == 1
        assert len(alice_ownership["real_estate_asset_ids"]) == 4
        assert len(alice_ownership["debt_ids"]) == 3

        assert client.post(f"/api/profiles/{bob['id']}/select", json={}).status_code == 200
        bob_accounts = client.get("/api/accounts").json()
        assert {account["name"] for account in bob_accounts} == {
            "Compte joint Alice Bob demo",
            "Compte personnel Bob demo",
            "Compte partage arrondi demo",
        }
        assert next(
            account
            for account in bob_accounts
            if account["name"] == "Compte partage arrondi demo"
        )["balance"] == "33.33"
        bob_recurring = client.get("/api/recurring").json()
        assert next(
            item for item in bob_recurring if item["label"] == "Salaire mensuel Bob demo"
        )["amount"] == "2680.00"
        assert {
            item["label"] for item in bob_recurring
        }.issuperset(
            {
                "Courses compte joint demo",
                "Remboursement · Pret immobilier demo",
                "Assurance · Pret immobilier demo",
            }
        )
        bob_contracts = client.get("/api/work/contracts").json()
        assert [contract["employer"] for contract in bob_contracts] == [
            "Atelier Horizon Démo"
        ]
        assert len(client.get("/api/work/payslips").json()) == 2
        assert client.get("/api/work/pension").json()["birth_month"] == 3
        assert {
            debt["name"] for debt in client.get("/api/debts").json()
        } == {"Pret immobilier demo", "Pret etudiant"}
        assert [asset["name"] for asset in client.get("/api/real-estate").json()] == [
            "Maison commune demo"
        ]

        assert client.post(
            f"/api/profiles/{chloe['id']}/select", json={"pin": "1234"}
        ).status_code == 200
        chloe_accounts = client.get("/api/accounts").json()
        assert len(chloe_accounts) == 1
        assert chloe_accounts[0]["name"] == "Compte partage arrondi demo"
        assert chloe_accounts[0]["balance"] == "33.33"
        assert client.get("/api/recurring").json() == []
        assert client.get("/api/work/contracts").json() == []
        assert client.get("/api/debts").json() == []
        assert client.get("/api/real-estate").json() == []


def test_seed_demo_attachments_are_downloadable(tmp_path, monkeypatch):
    main, seed = _load_seed(tmp_path, monkeypatch)
    asyncio.run(seed.seed_demo())
    with TestClient(main.create_app()) as client:
        alice = next(
            profile
            for profile in client.get("/api/profiles").json()
            if profile["name"] == "Alice demo"
        )
        assert client.post(f"/api/profiles/{alice['id']}/select", json={}).status_code == 200
        savings = next(
            account for account in client.get("/api/accounts").json()
            if account["name"] == "Livret epargne demo"
        )
        statement = next(
            item for item in client.get(f"/api/accounts/{savings['id']}/snapshots").json()
            if item["attachment_count"] == 1
        )
        attachments = client.get(
            f"/api/accounts/{savings['id']}/snapshots/{statement['id']}/attachments"
        ).json()
        assert attachments
        assert client.get(
            f"/api/accounts/{savings['id']}/snapshots/{statement['id']}/attachments/"
            f"{attachments[0]['id']}/download"
        ).status_code == 200

        payslip_document = next(
            document
            for document in client.get("/api/documents").json()["documents"]
            if document["kind"] == "payslip"
        )
        payslip_download = client.get(payslip_document["download_url"])
        assert payslip_download.status_code == 200
        assert b"entierement synthetique" in payslip_download.content

        contract_document = next(
            document
            for document in client.get("/api/documents").json()["documents"]
            if document["kind"] == "work_contract"
        )
        contract_download = client.get(contract_document["download_url"])
        assert contract_download.status_code == 200
        assert b"entierement synthetique" in contract_download.content


def test_seed_demo_refuses_overwrite_and_reset_reseeds(tmp_path, monkeypatch):
    _, seed = _load_seed(tmp_path, monkeypatch)
    asyncio.run(seed.seed_demo())
    old_files = {
        path for path in (tmp_path / "attached").rglob("*") if path.is_file()
    }
    assert len(old_files) == 12
    with pytest.raises(seed.SeedError):
        asyncio.run(seed.seed_demo())

    result = asyncio.run(seed.seed_demo(reset=True))
    assert result.households == 1
    assert result.profiles == 3
    asyncio.run(seed.init_db())
    with sqlite3.connect(tmp_path / "moulaga.db") as connection:
        profile_names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM household_members ORDER BY id"
            )
        }
    assert profile_names == {"Alice demo", "Bob demo", "Chloe demo"}
    new_files = {
        path for path in (tmp_path / "attached").rglob("*") if path.is_file()
    }
    assert len(new_files) == 12


def test_seed_demo_refuses_default_data_dir(tmp_path, monkeypatch):
    _, seed = _load_seed(tmp_path, monkeypatch)
    monkeypatch.setattr(seed.settings, "data_dir", Path("/data"))
    monkeypatch.setattr(seed.settings, "database_url", None)
    monkeypatch.setattr(seed.settings, "demo_mode", False)
    with pytest.raises(seed.SeedError):
        asyncio.run(seed.seed_demo())


def test_seed_demo_allows_default_data_dir_only_in_demo_mode(tmp_path, monkeypatch):
    _, seed = _load_seed(tmp_path, monkeypatch)
    monkeypatch.setattr(seed.settings, "data_dir", Path("/data"))
    monkeypatch.setattr(seed.settings, "database_url", None)
    monkeypatch.setattr(seed.settings, "demo_mode", True)
    seed._guard_data_dir()


def test_seed_demo_cli_output_hides_database_path(tmp_path, monkeypatch, capsys):
    _, seed = _load_seed(tmp_path, monkeypatch)
    assert seed.main([]) == 0
    captured = capsys.readouterr()
    assert "Donnees de demo generees" in captured.out
    assert str(tmp_path) not in captured.out
    assert "moulaga.db" not in captured.out


def test_seed_demo_covers_rental_module_states(tmp_path, monkeypatch):
    main, seed = _load_seed(tmp_path, monkeypatch)
    asyncio.run(seed.seed_demo())

    with TestClient(main.create_app()) as client:
        profiles = {
            profile["name"]: profile for profile in client.get("/api/profiles").json()
        }
        alice = profiles["Alice demo"]
        assert client.post(f"/api/profiles/{alice['id']}/select", json={}).status_code == 200

        leases = client.get("/api/rental/leases").json()
        assert {lease["tenant_name"]: lease["active"] for lease in leases} == {
            "Locataire actuel demo": True,
            "Ancien locataire demo": False,
            "Locataire parking demo": True,
        }
        current = next(lease for lease in leases if lease["tenant_name"] == "Locataire actuel demo")
        assert current["monthly_total"] == "650.00"
        recurring = {item["id"]: item for item in client.get("/api/recurring").json()}
        assert recurring[current["recurring_series_id"]]["recurring_type"] == "rental_income"
        assert recurring[current["recurring_series_id"]]["amount"] == "650.00"
        ended = next(lease for lease in leases if not lease["active"])
        assert recurring[ended["recurring_series_id"]]["status"] == "ended"

        today = date.today()
        due_rents = [
            rent
            for year in (today.year - 1, today.year)
            for rent in client.get(f"/api/rental/leases/{current['id']}/rents?year={year}").json()
            if rent["due_date"] <= today.isoformat()
        ]
        # Recorded months and at least one due month left to fill in.
        assert any(rent["payment_id"] is None for rent in due_rents)
        assert {
            rent["amount_received"] for rent in due_rents if rent["payment_id"] is not None
        } == {"650.00"}
        receipts = [
            rent
            for year in {today.year - 1, today.year}
            for rent in client.get(f"/api/rental/leases/{current['id']}/rents?year={year}").json()
            if rent["attachment_count"] == 1
        ]
        assert len(receipts) == 1
        receipt_files = client.get(
            f"/api/rental/payments/{receipts[0]['payment_id']}/attachments"
        ).json()
        assert receipt_files[0]["original_name"] == "quittance-loyer-demo.txt"

        all_charges = client.get("/api/rental/charges").json()
        charges = {
            charge["label"]: charge
            for charge in all_charges
            if charge["asset_name"] == "Studio locatif demo"
        }
        fixed_fee = next(
            charge
            for charge in all_charges
            if charge["kind"] == "management" and charge["asset_name"] == "Parking locatif demo"
        )
        assert (fixed_fee["amount"], fixed_fee["fee_rate"]) == ("6.50", None)
        condo = charges["Charges de copropriété"]
        assert condo["frequency"] == "quarterly"
        assert len(condo["missing_statement_periods"]) == 1
        assert recurring[condo["recurring_series_id"]]["frequency"] == "quarterly"
        insurance = charges["Assurance PNO"]
        assert recurring[insurance["recurring_series_id"]]["recurring_type"] == "home_insurance"
        assert charges["Taxe foncière"]["recurring_series_id"] is None
        management = charges["Honoraires de gestion"]
        assert management["kind"] == "management"
        assert management["provider"] == "Agence de gestion fictive demo"
        assert (management["amount"], management["fee_rate"]) == ("46.80", "6.00")
        assert recurring[management["recurring_series_id"]]["amount"] == "-46.80"

        statements = client.get("/api/rental/statements").json()
        assert len(statements) == 7
        with_file = next(item for item in statements if item["attachment_count"] == 1)
        files = client.get(f"/api/rental/statements/{with_file['id']}/attachments").json()
        download = client.get(
            f"/api/rental/statements/{with_file['id']}/attachments/{files[0]['id']}/download"
        )
        assert download.status_code == 200

        expenses = client.get("/api/rental/expenses").json()
        assert {expense["kind"] for expense in expenses} == {"repair", "works"}
        assert sum(expense["attachment_count"] for expense in expenses) == 1

        summary = client.get("/api/rental/summary").json()
        studio = next(
            item for item in summary["properties"] if item["asset_name"] == "Studio locatif demo"
        )
        assert studio["active_lease_count"] == 1
        assert studio["gross_yield"] == "4.80"
        assert studio["missing_statement_count"] == 1
        assert len(summary["months"]) == 12
        assert {item["asset_name"] for item in summary["properties"]} == {
            "Studio locatif demo",
            "Parking locatif demo",
        }
        parking = next(
            item for item in summary["properties"] if item["asset_name"] == "Parking locatif demo"
        )
        parking_only = client.get(
            f"/api/rental/summary?asset_id={parking['asset_id']}"
        ).json()
        assert [item["asset_name"] for item in parking_only["properties"]] == [
            "Parking locatif demo"
        ]
        assert parking_only["rent_received"] == parking["rent_received"]
        assert {
            lease["tenant_name"]
            for lease in client.get(
                f"/api/rental/leases?asset_id={parking['asset_id']}"
            ).json()
        } == {"Locataire parking demo"}

        documents = client.get("/api/documents").json()
        rental_documents = {
            item["kind"]: item for item in documents["documents"] if item["kind"].startswith("rental_")
        }
        assert set(rental_documents) == {"rental_payment", "rental_statement", "rental_expense"}
        assert rental_documents["rental_payment"]["original_name"] == "quittance-loyer-demo.txt"
        assert client.get(rental_documents["rental_statement"]["download_url"]).status_code == 200
        rental_kinds = {item["kind"]: item for item in documents["kinds"]}
        # Every received rent expects a receipt; only one demo receipt is attached.
        assert rental_kinds["rental_payment"]["missing_resources"] == 32
        assert rental_kinds["rental_payment"]["covered_resources"] == 1
        assert rental_kinds["rental_statement"]["missing_resources"] == 6
        assert rental_kinds["rental_expense"]["missing_resources"] == 1
        bob = profiles["Bob demo"]
        assert client.post(f"/api/profiles/{bob['id']}/select", json={}).status_code == 200
        assert client.get("/api/rental/leases").json() == []
        assert client.get("/api/rental/summary").json()["properties"] == []


def test_seed_demo_covers_savings_plan_states(tmp_path, monkeypatch):
    main, seed = _load_seed(tmp_path, monkeypatch)
    asyncio.run(seed.seed_demo())

    with TestClient(main.create_app()) as client:
        profiles = {item["name"]: item["id"] for item in client.get("/api/profiles").json()}
        assert client.post(
            f"/api/profiles/{profiles['Alice demo']}/select", json={}
        ).status_code == 200
        steps = client.get("/api/savings-plan/steps").json()
        assert {item["status"] for item in steps} == {"todo", "in_progress", "done"}
        assert steps[0]["due_date"] < date.today().isoformat()
        assert steps[-1]["completed_on"] is not None
        assert any(item["target_amount"] is None for item in steps)

        decisions = client.get("/api/savings-plan/decisions").json()
        assert {bool(item["review_condition"]) for item in decisions} == {True, False}

        performance = client.get("/api/savings-plan/performance").json()
        rows = {item["account_name"]: item for item in performance["accounts"]}
        assert len(rows) == 2
        assert float(rows["PEA demo"]["gain"]) < 0
        assert float(rows["PEA demo"]["net_invested"]) > 0
        life_insurance = next(row for name, row in rows.items() if name != "PEA demo")
        assert float(life_insurance["gain"]) > float(life_insurance["reference_gain"])

        assert client.post(
            f"/api/profiles/{profiles['Bob demo']}/select", json={}
        ).status_code == 200
        bob_steps = client.get("/api/savings-plan/steps").json()
        assert [item["title"] for item in bob_steps] == ["Ouvrir un livret pour Bob"]
        assert client.get("/api/savings-plan/performance").json()["accounts"] == []
