"""Developer-only command that seeds a temporary database with demo data.

This is a *visual QA* helper. It fills a configured, throwaway database with
rich but entirely synthetic, non-PII data across every domain of the app. The
same read models feed the PWA cache so every graph and summary can be checked
offline without relying on an operation ledger.

Safety rules:

* it refuses to run against the default production data directory (``/data``)
  unless an explicit ``MOULAGA_DATABASE_URL`` is configured or
  ``MOULAGA_DEMO_MODE`` explicitly enables destructive demo startup;
* it refuses to overwrite a database that already holds user data unless the
  ``--reset`` flag is supplied;
* it never prints or logs the concrete database path.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models
from ..attachments import remove_attachment, store_attachment
from ..common import add_month, money
from ..config import settings
from ..db import SessionLocal, engine, init_db
from ..debt_recurring import (
    build_debt_recurring_series_insurance,
    build_debt_recurring_series_repayment,
)
from ..models import (
    Account,
    BalanceSnapshot,
    BalanceSnapshotAttachment,
    Base,
    Category,
    Contribution,
    Debt,
    DebtAttachment,
    Goal,
    GoalContribution,
    Holding,
    HoldingOperation,
    Household,
    PaySlip,
    PaySlipAttachment,
    PensionProfile,
    PortfolioSnapshot,
    RealEstateAsset,
    RealEstateAttachment,
    RealEstateDebtLink,
    RecurringSeries,
    RecurringSeriesAttachment,
    RentalCharge,
    RentalChargeStatement,
    RentalChargeStatementAttachment,
    RentalExpense,
    RentalExpenseAttachment,
    RentalLease,
    RentalPayment,
    RentalPaymentAttachment,
    SavingsPlanAccount,
    SavingsPlanDecision,
    SavingsPlanStep,
    WorkContract,
    WorkContractAttachment,
)
from ..routers.profiles import hash_pin
from ..snapshot_import import parse_snapshot_tsv

DEFAULT_DATA_DIR = Path("/data")


class SeedError(RuntimeError):
    """Raised when seeding is refused for a safety reason."""


@dataclass(frozen=True)
class SeedResult:
    accounts: int
    snapshots: int
    categories: int
    recurring: int
    debts: int
    real_estate_assets: int
    holdings: int
    holding_operations: int
    contributions: int
    households: int
    profiles: int
    goals: int
    portfolio_snapshots: int
    snapshot_attachments: int
    recurring_attachments: int
    debt_attachments: int
    real_estate_attachments: int
    contracts: int
    contract_attachments: int
    payslips: int
    payslip_attachments: int
    rental_leases: int = 0
    rental_payments: int = 0
    rental_charges: int = 0
    rental_statements: int = 0
    rental_expenses: int = 0
    rental_attachments: int = 0
    savings_plan_steps: int = 0
    savings_plan_decisions: int = 0
    savings_plan_accounts: int = 0


def _guard_data_dir() -> None:
    if (
        settings.database_url is None
        and settings.data_dir == DEFAULT_DATA_DIR
        and not settings.demo_mode
    ):
        raise SeedError(
            "Refuse d'ecrire dans le repertoire de donnees par defaut. "
            "Definis MOULAGA_DATA_DIR vers un dossier de QA dedie ou active "
            "explicitement MOULAGA_DEMO_MODE."
        )


async def _has_user_data(session: AsyncSession) -> bool:
    """True if the database holds more than the freshly-seeded baseline."""
    accounts = await session.scalar(select(func.count()).select_from(Account))
    snapshots = await session.scalar(select(func.count()).select_from(BalanceSnapshot))
    recurring = await session.scalar(select(func.count()).select_from(RecurringSeries))
    debts = await session.scalar(select(func.count()).select_from(Debt))
    households = await session.scalar(select(func.count()).select_from(Household))
    holdings = await session.scalar(select(func.count()).select_from(Holding))
    real_estate_assets = await session.scalar(
        select(func.count()).select_from(RealEstateAsset)
    )
    return bool(
        (accounts or 0) > 1
        or snapshots
        or recurring
        or debts
        or households
        or holdings
        or real_estate_assets
    )


async def _remove_attachment_files(session: AsyncSession) -> None:
    for model in (
        BalanceSnapshotAttachment,
        RecurringSeriesAttachment,
        DebtAttachment,
        RealEstateAttachment,
        WorkContractAttachment,
        PaySlipAttachment,
        RentalPaymentAttachment,
        RentalChargeStatementAttachment,
        RentalExpenseAttachment,
    ):
        stored_paths = (await session.scalars(select(model.stored_path))).all()
        for stored_path in stored_paths:
            remove_attachment(stored_path)
    icon_paths = (
        await session.scalars(
            select(RealEstateAsset.icon_path).where(
                RealEstateAsset.icon_path.is_not(None)
            )
        )
    ).all()
    for icon_path in icon_paths:
        remove_attachment(icon_path)


async def _store_demo_file(filename: str, payload: bytes) -> tuple[str, str, int]:
    return await store_attachment(UploadFile(BytesIO(payload), filename=filename))


def _mapped_fields(model: type[object]) -> set[str]:
    """Return mapped attribute names without coupling the seed to WIP models."""
    mapper = getattr(model, "__mapper__", None)
    return {attribute.key for attribute in mapper.attrs} if mapper is not None else set()


def _model_instance(model: type[object], **values: object) -> object:
    fields = _mapped_fields(model)
    return model(**{key: value for key, value in values.items() if key in fields})


def _profile_model() -> type[object]:
    """Use HouseholdMember, the stable model name for local profiles."""
    profile_model = getattr(models, "HouseholdMember", None) or getattr(
        models, "Profile", None
    )
    if profile_model is None:
        raise SeedError("Le modele de profil multi-utilisateur est introuvable.")
    return profile_model


async def _link_resource_owners(
    session: AsyncSession,
    resource: object,
    profiles: Sequence[object],
    link_model_names: Sequence[str],
) -> None:
    """Seed equal ownership when the multi-profile ownership links are available.

    The parallel foundation work owns these models.  The explicit aliases retain
    a runnable legacy seed while accepting the anticipated AccountOwner,
    DebtOwner and RealEstateAssetOwner names without persisting duplicate data.
    """
    link_model = next(
        (
            getattr(models, name)
            for name in link_model_names
            if getattr(models, name, None) is not None
        ),
        None,
    )
    if link_model is None:
        return
    resource_fields = _mapped_fields(type(resource))
    link_fields = _mapped_fields(link_model)
    resource_id_name = next(
        (
            field
            for field in ("account_id", "debt_id", "asset_id", "real_estate_asset_id")
            if field in link_fields and "id" in resource_fields
        ),
        None,
    )
    profile_id_name = next(
        (field for field in ("member_id", "profile_id") if field in link_fields),
        None,
    )
    if resource_id_name is None or profile_id_name is None:
        raise SeedError(
            f"Le lien de propriete {link_model.__name__} ne respecte pas le contrat multi-utilisateur."
        )
    # The migration's compatibility trigger grants a newly-created resource to
    # the first profile. Replace that temporary owner so the demo remains
    # deterministic and can model private as well as shared resources.
    await session.execute(
        delete(link_model).where(
            getattr(link_model, resource_id_name) == resource.id
        )
    )
    for profile in profiles:
        values: dict[str, object] = {
            resource_id_name: resource.id,
            profile_id_name: profile.id,
        }
        if "weight" in link_fields:
            values["weight"] = Decimal("1")
        session.add(_model_instance(link_model, **values))
    await session.flush()


def _assign_profile(resource: object, profile: object) -> None:
    """Associate person-only records when the parallel profile field exists."""
    for field in ("profile_id", "member_id"):
        if field in _mapped_fields(type(resource)):
            setattr(resource, field, profile.id)
            return


async def seed_demo(reset: bool = False) -> SeedResult:
    """Seed the configured temporary database with synthetic demo data."""
    _guard_data_dir()
    settings.ensure_dirs()
    await init_db()

    async with SessionLocal() as session:
        if await _has_user_data(session) and not reset:
            raise SeedError(
                "La base contient deja des donnees. Relance avec --reset pour la reinitialiser."
            )
        if reset:
            await _remove_attachment_files(session)

    if reset:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await init_db()

    created_attachment_paths: list[str] = []
    async with SessionLocal() as session:
        try:
            result = await _seed(session, created_attachment_paths)
            await session.commit()
        except (OSError, SQLAlchemyError):
            for stored_path in created_attachment_paths:
                remove_attachment(stored_path)
            raise
    return result


async def _seed(
    session: AsyncSession,
    created_attachment_paths: list[str],
) -> SeedResult:
    categories = {
        (category.name, category.kind): category
        for category in (await session.execute(select(Category))).scalars().all()
    }

    # --- Category hierarchy for recurring expense views ------------------ #
    logement = categories[("Logement", "expense")]
    courses = categories[("Courses", "expense")]
    courses.monthly_budget = money("450.00")
    charges_logement = Category(
        name="Charges du logement",
        kind="expense",
        color="#7c3aed",
        parent_id=logement.id,
        monthly_budget=money("160.00"),
    )
    session.add(charges_logement)
    await session.flush()
    electricite = Category(
        name="Electricite",
        kind="expense",
        color="#f59e0b",
        parent_id=charges_logement.id,
        monthly_budget=money("120.00"),
    )
    internet = Category(
        name="Internet",
        kind="expense",
        color="#38bdf8",
        parent_id=charges_logement.id,
        monthly_budget=money("40.00"),
    )
    logement_remainder = money("740.00")
    logement.monthly_budget = money(
        charges_logement.monthly_budget + logement_remainder
    )
    archived_category = Category(
        name="Ancienne categorie demo",
        kind="expense",
        color="#94a3b8",
        archived=True,
    )
    session.add_all([electricite, internet, archived_category])
    await session.flush()

    salaire = categories[("Salaire", "income")]
    loisirs = categories[("Loisirs", "expense")]
    transport = categories[("Transport", "expense")]
    transport.monthly_budget = None

    # The technical household remains a singleton while profiles replace its
    # former sharing role.  Names, employers and balances below are invented.
    household = Household(name="Foyer de demonstration")
    session.add(household)
    await session.flush()
    profile_model = _profile_model()
    profile_values = (
        ("Alice demo", "#4f46e5", "admin", None),
        ("Bob demo", "#16a34a", "member", None),
        ("Chloe demo", "#f59e0b", "member", hash_pin("1234")),
    )
    profiles = []
    for name, color, role, pin_hash in profile_values:
        profile = _model_instance(
            profile_model,
            household_id=household.id,
            name=name,
            color=color,
            avatar_color=color,
            role=role,
            pin_hash=pin_hash,
            archived=False,
            active=True,
        )
        session.add(profile)
        profiles.append(profile)
    await session.flush()
    alice, bob, chloe = profiles

    # Keep enough active accounts with varied balances to exercise dashboard
    # scrolling and descending balance sorting.
    # --- Accounts --------------------------------------------------------- #
    checking = await session.scalar(select(Account).where(Account.name == "Compte courant"))
    if checking is None:
        raise SeedError("Le compte local initial est introuvable.")
    checking.name = "Compte personnel Alice demo"
    checking.type = "checking"
    checking.currency = "EUR"
    checking.initial_balance = money("1200.00")
    checking.institution = "Caisse d’Épargne"
    checking.regional_entity = "Loire Drôme Ardèche"
    checking.account_number = "DEMO-COURANT-001"
    checking.color = "#4f46e5"
    savings = Account(
        name="Livret epargne demo", type="savings", currency="EUR",
        initial_balance=money("5000.00"), institution="Caisse d’Épargne",
        regional_entity="Rhône Alpes", color="#16a34a",
        account_number="DEMO-LIVRET-001",
        savings_product="Livret A", annual_interest_rate=Decimal("1.700"),
        legal_cap=money("22950.00"),
    )
    invest = Account(
        name="PEA demo", type="pea", currency="EUR",
        initial_balance=money("2634.00"), institution="Boursobank", color="#7c3aed",
        account_number="DEMO-PEA-001",
    )
    peg = Account(
        name="PEG Amundi demo", type="peg", currency="EUR",
        initial_balance=money("0.00"), institution="Amundi", color="#d71920",
        account_number="DEMO-PEG-001",
    )
    percol = Account(
        name="PER/PERCOL Amundi demo", type="percol", currency="EUR",
        initial_balance=money("11200.00"), institution="Amundi", color="#9f1239",
        account_number="DEMO-PERCOL-001",
    )
    boursobank_checking = Account(
        name="Compte personnel Bob demo", type="checking", currency="EUR",
        initial_balance=money("2150.00"), institution="Boursobank", color="#d9f99d",
        account_number="DEMO-BOURSO-COURANT-001",
    )
    joint_checking = Account(
        name="Compte joint Alice Bob demo", type="checking", currency="EUR",
        initial_balance=money("3400.00"), institution="Banque commune démo",
        account_number="DEMO-JOINT-001", color="#0f766e",
    )
    life_insurance = Account(
        name="Assurance vie Boursobank demo", type="life_insurance", currency="EUR",
        initial_balance=money("18500.00"), institution="Boursobank", color="#a855f7",
        account_number="DEMO-BOURSO-AV-001",
    )
    crypto_wallet = Account(
        name="Wallet crypto demo", type="wallet", currency="EUR",
        initial_balance=money("4200.00"), institution="Revolut", color="#06b6d4",
        account_number="DEMO-CRYPTO-001",
    )
    archived = Account(
        name="Compte cloture demo", type="checking", currency="EUR",
        initial_balance=money("0.00"), institution="Credit Agricole", color="#94a3b8",
        account_number="DEMO-ARCHIVE-001", archived=True,
    )
    sandbox = Account(
        name="Compte partage arrondi demo", type="cash", currency="EUR",
        initial_balance=money("100.00"), color="#0ea5e9",
        account_number="DEMO-ARRONDI-001",
    )
    session.add_all(
        [
            savings,
            invest,
            peg,
            percol,
            boursobank_checking,
            joint_checking,
            life_insurance,
            crypto_wallet,
            archived,
            sandbox,
        ]
    )
    await session.flush()
    await _link_resource_owners(
        session,
        checking,
        (alice,),
        ("AccountOwner", "AccountHolder", "AccountProfile"),
    )
    await _link_resource_owners(
        session,
        boursobank_checking,
        (bob,),
        ("AccountOwner", "AccountHolder", "AccountProfile"),
    )
    await _link_resource_owners(
        session,
        joint_checking,
        (alice, bob),
        ("AccountOwner", "AccountHolder", "AccountProfile"),
    )
    await _link_resource_owners(
        session,
        sandbox,
        (alice, bob, chloe),
        ("AccountOwner", "AccountHolder", "AccountProfile"),
    )
    for account, owners in (
        (savings, (alice,)),
        (invest, (alice,)),
        (peg, (alice,)),
        (percol, (alice,)),
        (life_insurance, (alice,)),
        (crypto_wallet, (alice,)),
        (archived, (alice,)),
    ):
        await _link_resource_owners(
            session,
            account,
            owners,
            ("AccountOwner", "AccountHolder", "AccountProfile"),
        )

    # --- Monthly balance statements --------------------------------------- #
    anchor = date.today().replace(day=1)
    stale_six_months = datetime.now(UTC) - timedelta(days=200)
    stale_quarter = datetime.now(UTC) - timedelta(days=100)
    stale_year = datetime.now(UTC) - timedelta(days=400)
    months = [add_month(anchor, -offset) for offset in range(3, -1, -1)]
    checking_snapshot_values = ("4700.00", "5000.00", "5300.00", "5562.44")
    savings_snapshot_values = ("5250.00", "5500.00", "5750.00", "6000.00")
    boursobank_snapshot_values = ("2240.00", "2390.00", "2580.00", "2750.00")
    joint_snapshot_values = ("2900.00", "3100.00", "3250.00", "3400.00")
    life_insurance_snapshot_values = ("16700.00", "17450.00", "18100.00", "18500.00")
    additional_snapshot_series = [
        (life_insurance, life_insurance_snapshot_values),
        (invest, ("2100.00", "2300.00", "2450.00", "2634.00")),
        (crypto_wallet, ("3600.00", "4100.00", "3850.00", "4200.00")),
    ]
    archived_snapshot_values = ("900.00", "600.00", "250.00", "0.00")
    quick_import_snapshot_series = [
        (peg, ("6 500,00 €", "6 900,00 €", "7 350,00 €", "7 800,00 €")),
        (percol, ("9 200,00 €", "9 800,00 €", "10 400,00 €", "11 200,00 €")),
    ]
    snapshot_count = 0
    historical_months = [
        add_month(anchor, -offset) for offset in range(72, 3, -1)
    ]
    historical_snapshot_series = [
        (checking, Decimal("1400.00"), Decimal("12.00")),
        (boursobank_checking, Decimal("1100.00"), Decimal("17.00")),
        (peg, Decimal("2500.00"), Decimal("58.00")),
        (crypto_wallet, Decimal("900.00"), Decimal("38.00")),
    ]
    for account, opening_balance, monthly_growth in historical_snapshot_series:
        session.add_all(
            BalanceSnapshot(
                account_id=account.id,
                period=month.strftime("%Y-%m"),
                balance=money(opening_balance + monthly_growth * index),
            )
            for index, month in enumerate(historical_months)
        )
        snapshot_count += len(historical_months)

    latest_savings_snapshot: BalanceSnapshot | None = None
    latest_archived_snapshot: BalanceSnapshot | None = None
    for index, month in enumerate(months):
        checking_snapshot = BalanceSnapshot(
            account_id=checking.id,
            period=month.strftime("%Y-%m"),
            balance=money(checking_snapshot_values[index]),
        )
        boursobank_snapshot = BalanceSnapshot(
            account_id=boursobank_checking.id,
            period=month.strftime("%Y-%m"),
            balance=money(boursobank_snapshot_values[index]),
        )
        joint_snapshot = BalanceSnapshot(
            account_id=joint_checking.id,
            period=month.strftime("%Y-%m"),
            balance=money(joint_snapshot_values[index]),
        )
        archived_snapshot = BalanceSnapshot(
            account_id=archived.id,
            period=month.strftime("%Y-%m"),
            balance=money(archived_snapshot_values[index]),
        )
        additional_snapshots = [
            BalanceSnapshot(
                account_id=account.id,
                period=month.strftime("%Y-%m"),
                balance=money(balances[index]),
            )
            for account, balances in additional_snapshot_series
            if account is not crypto_wallet or index < 2
        ]
        month_snapshots = [
            checking_snapshot,
            boursobank_snapshot,
            joint_snapshot,
            archived_snapshot,
            *additional_snapshots,
        ]
        if index != 1:
            savings_snapshot = BalanceSnapshot(
                account_id=savings.id,
                period=month.strftime("%Y-%m"),
                balance=money(savings_snapshot_values[index]),
            )
            month_snapshots.append(savings_snapshot)
            latest_savings_snapshot = savings_snapshot
        session.add_all(month_snapshots)
        latest_archived_snapshot = archived_snapshot
        snapshot_count += len(month_snapshots)

    for account, balances in quick_import_snapshot_series:
        content = "Date\tMontant\n" + "\n".join(
            f"{month.replace(day=28).strftime('%d/%m/%Y')}\t{balances[index]}"
            for index, month in enumerate(months)
        )
        imported_rows = parse_snapshot_tsv(content)
        session.add_all(
            BalanceSnapshot(
                account_id=account.id,
                period=row.period,
                balance=row.balance,
            )
            for row in imported_rows
        )
        snapshot_count += len(imported_rows)

    # --- Recurring budget series ------------------------------------------ #
    salary_series = RecurringSeries(
        label="Salaire mensuel",
        account_id=checking.id,
        category_id=salaire.id,
        frequency="monthly",
        next_due=add_month(anchor, 1).replace(day=1),
        amount=money("3126.50"),
        amount_type="fixed",
        status="active",
        recurring_type="salary",
    )
    rent_series = RecurringSeries(
        label="Loyer", account_id=checking.id, category_id=logement.id, frequency="monthly",
        next_due=add_month(months[-1], 1).replace(day=3), amount=money("-750.00"),
        amount_type="fixed", status="active", recurring_type="rent",
        amount_updated_at=stale_six_months,
    )
    session.add_all([salary_series, rent_series])
    await session.flush()
    session.add(
        RecurringSeries(
            label="Abonnement internet",
            account_id=checking.id,
            category_id=internet.id,
            frequency="monthly",
            next_due=anchor.replace(day=25),
            amount=money("-14.90"),
            amount_type="fixed",
            status="active",
            recurring_type="subscription",
        )
    )
    session.add(
        RecurringSeries(
            label="Fournisseur electricite",
            account_id=checking.id,
            category_id=electricite.id,
            frequency="monthly",
            next_due=anchor.replace(day=20),
            amount=money("-95.00"),
            amount_type="variable",
            status="active",
            recurring_type="energy",
        )
    )
    loan_series = RecurringSeries(
        label="Remboursement · Pret immobilier demo",
        account_id=joint_checking.id,
        category_id=logement.id,
        frequency="monthly",
        next_due=add_month(anchor, 1).replace(day=15),
        amount=money("-920.00"),
        amount_type="fixed",
        status="active",
        recurring_type="loan_payment",
    )
    credit_insurance_series = RecurringSeries(
        label="Assurance · Pret immobilier demo",
        account_id=joint_checking.id,
        category_id=logement.id,
        frequency="monthly",
        next_due=add_month(anchor, 1).replace(day=5),
        amount=money("-34.80"),
        amount_type="variable",
        status="active",
        recurring_type="credit_insurance",
        credit_insurance_rate=Decimal("0.320"),
    )
    custom_series = RecurringSeries(
        label="Cotisation associative",
        account_id=checking.id,
        category_id=loisirs.id,
        frequency="yearly",
        next_due=add_month(anchor, 2).replace(day=12),
        amount=money("-45.00"),
        amount_type="fixed",
        status="active",
        recurring_type="other",
        custom_type="Cotisation associative",
    )
    fuel_series = RecurringSeries(
        label="Budget carburant",
        account_id=checking.id,
        category_id=transport.id,
        frequency="monthly",
        next_due=anchor.replace(day=20),
        amount=money("-58.40"),
        amount_type="variable",
        status="active",
        recurring_type="other",
        custom_type="Carburant",
    )
    extra_income_series = RecurringSeries(
        label="Revenu complémentaire démo",
        account_id=boursobank_checking.id,
        category_id=salaire.id,
        frequency="monthly",
        next_due=anchor.replace(day=5),
        amount=money("500.00"),
        amount_type="fixed",
        status="active",
        recurring_type="other",
        custom_type="Revenu complémentaire",
    )
    boursobank_expense_series = RecurringSeries(
        label="Courses compte joint demo",
        account_id=joint_checking.id,
        category_id=courses.id,
        frequency="monthly",
        next_due=anchor.replace(day=17),
        amount=money("-330.00"),
        amount_type="variable",
        status="active",
        recurring_type="other",
        custom_type="Courses",
    )
    weekly_expense_series = RecurringSeries(
        label="Courses hebdomadaires demo",
        account_id=checking.id,
        category_id=courses.id,
        frequency="weekly",
        next_due=anchor,
        amount=money("-80.00"),
        amount_type="variable",
        status="active",
        recurring_type="other",
        custom_type="Courses hebdomadaires",
    )
    quarterly_income_series = RecurringSeries(
        label="Prime trimestrielle demo",
        account_id=checking.id,
        category_id=salaire.id,
        frequency="quarterly",
        next_due=add_month(anchor, 1),
        amount=money("300.00"),
        amount_type="variable",
        status="active",
        recurring_type="other",
        custom_type="Prime",
    )
    bob_salary_series = RecurringSeries(
        label="Salaire mensuel Bob demo",
        account_id=boursobank_checking.id,
        category_id=salaire.id,
        frequency="monthly",
        next_due=add_month(anchor, 1).replace(day=1),
        amount=money("2680.00"),
        amount_type="fixed",
        status="active",
        recurring_type="salary",
    )
    uncategorized_series = RecurringSeries(
        label="Dépense à catégoriser demo",
        account_id=checking.id,
        category_id=None,
        frequency="monthly",
        next_due=add_month(anchor, 1).replace(day=10),
        amount=money("-12.34"),
        amount_type="fixed",
        status="paused",
        recurring_type="uncategorized",
    )
    session.add_all(
        [
            loan_series,
            credit_insurance_series,
            custom_series,
            fuel_series,
            extra_income_series,
            boursobank_expense_series,
            weekly_expense_series,
            quarterly_income_series,
            bob_salary_series,
            uncategorized_series,
        ]
    )
    await session.flush()

    # --- Debts ------------------------------------------------------------- #
    mortgage = Debt(
        name="Pret immobilier demo",
        debt_type="mortgage",
        principal=money("210000.00"),
        balance=money("178000.00"),
        interest_rate=Decimal("2.10"),
        minimum_payment=money("920.00"),
        recurring_series_repayment_id=loan_series.id,
        recurring_series_insurance_id=credit_insurance_series.id,
        due_date=date(2042, 5, 15),
        color="#7c3aed",
        archived=False,
        balance_updated_at=stale_quarter,
    )
    auto_loan = Debt(
        name="Pret travaux demo",
        debt_type="consumer_credit",
        principal=money("15000.00"),
        balance=money("8200.00"),
        interest_rate=Decimal("2.90"),
        minimum_payment=money("250.00"),
        account_id=checking.id,
        due_date=add_month(anchor, 1).replace(day=5),
        color="#ef4444",
        archived=False,
    )
    student_loan = Debt(
        name="Pret etudiant",
        debt_type="other",
        principal=money("6000.00"),
        balance=money("1500.00"),
        interest_rate=Decimal("1.20"),
        minimum_payment=money("80.00"),
        account_id=boursobank_checking.id,
        due_date=add_month(anchor, 2).replace(day=15),
        color="#f97316",
        archived=False,
    )
    retired_debt = Debt(
        name="Ancien pret solde",
        debt_type="other",
        principal=money("2000.00"),
        balance=money("0.00"),
        interest_rate=Decimal("0.00"),
        minimum_payment=money("0.00"),
        color="#94a3b8",
        archived=True,
    )
    session.add_all(
        [
            mortgage,
            auto_loan,
            student_loan,
            retired_debt,
        ]
    )
    await session.flush()
    await _link_resource_owners(
        session,
        mortgage,
        (alice, bob),
        ("DebtOwner", "DebtProfile", "DebtHolder"),
    )
    await _link_resource_owners(
        session,
        auto_loan,
        (alice,),
        ("DebtOwner", "DebtProfile", "DebtHolder"),
    )
    await _link_resource_owners(
        session,
        student_loan,
        (bob,),
        ("DebtOwner", "DebtProfile", "DebtHolder"),
    )
    await _link_resource_owners(
        session,
        retired_debt,
        (alice,),
        ("DebtOwner", "DebtProfile", "DebtHolder"),
    )
    automatic_debt_series = []
    for debt in (auto_loan, student_loan):
        repayment_series = build_debt_recurring_series_repayment(debt)
        insurance_series = build_debt_recurring_series_insurance(debt)
        automatic_debt_series.extend([repayment_series, insurance_series])
    session.add_all(automatic_debt_series)
    await session.flush()
    for debt, repayment_series, insurance_series in zip(
        (auto_loan, student_loan),
        automatic_debt_series[::2],
        automatic_debt_series[1::2],
        strict=True,
    ):
        debt.recurring_series_repayment_id = repayment_series.id
        debt.recurring_series_insurance_id = insurance_series.id

    # --- Real estate ------------------------------------------------------- #
    apartment = RealEstateAsset(
        name="Maison commune demo",
        property_type="primary_residence",
        address="Adresse entièrement fictive, 75000 Paris",
        acquired_on=date(2021, 5, 15),
        purchase_price=money("280000.00"),
        current_value=money("310000.00"),
        ownership_share=Decimal("100.00"),
        value_updated_at=stale_year,
    )
    land = RealEstateAsset(
        name="Terrain demo",
        property_type="land",
        acquired_on=date(2024, 3, 10),
        purchase_price=money("45000.00"),
        current_value=None,
        ownership_share=Decimal("50.00"),
    )
    session.add_all([apartment, land])
    await session.flush()
    await _link_resource_owners(
        session,
        apartment,
        (alice, bob),
        ("RealEstateAssetOwner", "RealEstateOwner", "RealEstateProfile"),
    )
    await _link_resource_owners(
        session,
        land,
        (alice,),
        ("RealEstateAssetOwner", "RealEstateOwner", "RealEstateProfile"),
    )
    session.add_all(
        [
            RealEstateDebtLink(asset_id=apartment.id, debt_id=mortgage.id),
            RealEstateDebtLink(asset_id=apartment.id, debt_id=auto_loan.id),
        ]
    )

    # --- Holdings + multi-month operation history ------------------------- #
    # Multiple accounts and deliberately varied gains make the account filter
    # and the net value / performance sorting options directly testable.
    etf = Holding(
        account_id=invest.id, name="ETF Monde", symbol="EWLD", asset_class="equity",
        quantity=Decimal("12"), average_price=Decimal("85"), current_price=Decimal("102"),
    )
    bond = Holding(
        account_id=invest.id, name="Fonds Obligations", symbol="BND", asset_class="bond",
        quantity=Decimal("30"), average_price=Decimal("48"), current_price=Decimal("47"),
        price_updated_at=stale_quarter,
    )
    life_fund = Holding(
        account_id=life_insurance.id,
        name="Fonds euros",
        symbol="FONDS-EUR",
        asset_class="fund",
        quantity=Decimal("100"),
        average_price=Decimal("175"),
        current_price=Decimal("185"),
    )
    life_etf = Holding(
        account_id=life_insurance.id,
        name="ETF Monde",
        symbol="EWLD",
        asset_class="equity",
        quantity=Decimal("2"),
        average_price=Decimal("90"),
        current_price=Decimal("102"),
    )
    bitcoin = Holding(
        account_id=crypto_wallet.id,
        name="Bitcoin demo",
        symbol="BTC",
        asset_class="crypto",
        quantity=Decimal("0.1250000001"),
        average_price=Decimal("42000"),
        current_price=Decimal("45000"),
    )
    # Sub-cent unit price plus a free reward: five-decimal prices, diluted average.
    token = Holding(
        account_id=crypto_wallet.id,
        name="Jeton demo",
        symbol="JETON",
        asset_class="crypto",
        quantity=Decimal("12500"),
        average_price=Decimal("0.009872"),
        current_price=Decimal("0.01567"),
    )
    winner = Holding(
        account_id=invest.id,
        name="Action revendue en gain",
        symbol="GAIN",
        asset_class="equity",
        quantity=Decimal("0"),
        average_price=Decimal("0"),
        current_price=Decimal("75"),
    )
    loser = Holding(
        account_id=invest.id,
        name="Action revendue en perte",
        symbol="LOSS",
        asset_class="equity",
        quantity=Decimal("0"),
        average_price=Decimal("0"),
        current_price=Decimal("18"),
    )
    session.add_all([etf, bond, life_fund, life_etf, bitcoin, token, winner, loser])
    await session.flush()
    session.add_all(
        [
            HoldingOperation(
                holding_id=etf.id,
                operation_type="buy",
                quantity=Decimal("10"),
                unit_price=money("80.00"),
                occurred_on=months[0].replace(day=8),
            ),
            HoldingOperation(
                holding_id=etf.id,
                operation_type="buy",
                quantity=Decimal("2"),
                unit_price=money("95.00"),
                occurred_on=months[1].replace(day=12),
            ),
            HoldingOperation(
                holding_id=etf.id,
                operation_type="buy",
                quantity=Decimal("2"),
                unit_price=money("100.00"),
                occurred_on=months[2].replace(day=12),
            ),
            HoldingOperation(
                holding_id=etf.id,
                operation_type="sell",
                quantity=Decimal("2"),
                unit_price=money("110.00"),
                occurred_on=months[3].replace(day=6),
            ),
            HoldingOperation(
                holding_id=bond.id,
                operation_type="buy",
                quantity=Decimal("30"),
                unit_price=money("48.00"),
                occurred_on=months[0].replace(day=15),
            ),
            HoldingOperation(
                holding_id=life_fund.id,
                operation_type="buy",
                quantity=Decimal("100"),
                unit_price=money("175.00"),
                occurred_on=months[0].replace(day=10),
            ),
            HoldingOperation(
                holding_id=life_etf.id,
                operation_type="buy",
                quantity=Decimal("2"),
                unit_price=money("90.00"),
                occurred_on=months[1].replace(day=18),
            ),
            HoldingOperation(
                holding_id=bitcoin.id,
                operation_type="buy",
                quantity=Decimal("0.1250000001"),
                unit_price=money("42000.00"),
                occurred_on=months[1].replace(day=21),
            ),
            HoldingOperation(
                holding_id=token.id,
                operation_type="buy",
                quantity=Decimal("10000"),
                unit_price=Decimal("0.01234"),
                occurred_on=months[1].replace(day=22),
            ),
            HoldingOperation(
                holding_id=token.id,
                operation_type="buy",
                quantity=Decimal("2500"),
                unit_price=Decimal("0"),
                occurred_on=months[2].replace(day=22),
            ),
            HoldingOperation(
                holding_id=winner.id,
                operation_type="buy",
                quantity=Decimal("3"),
                unit_price=money("40.00"),
                occurred_on=months[1].replace(day=7),
            ),
            HoldingOperation(
                holding_id=winner.id,
                operation_type="sell",
                quantity=Decimal("3"),
                unit_price=money("55.00"),
                occurred_on=months[2].replace(day=14),
            ),
            HoldingOperation(
                holding_id=loser.id,
                operation_type="buy",
                quantity=Decimal("4"),
                unit_price=money("25.00"),
                occurred_on=months[2].replace(day=9),
            ),
            HoldingOperation(
                holding_id=loser.id,
                operation_type="sell",
                quantity=Decimal("4"),
                unit_price=money("18.00"),
                occurred_on=months[3].replace(day=11),
            ),
        ]
    )
    contribution_count = 0
    for month in months:
        session.add(
            Contribution(holding_id=etf.id, amount=money("200.00"),
                         occurred_on=month.replace(day=5), note="Versement programme")
        )
        contribution_count += 1

    # --- Monthly portfolio valuation snapshots ---------------------------- #
    # Rising cost basis and market value so /portfolio/performance can render a
    # real gain/value history rather than a contributions-only series.
    portfolio_snapshot_count = 0
    base_cost = Decimal("304300.00")
    base_value = Decimal("334350.00")
    life_insurance_cost_values = ("16000.00", "16500.00", "17000.00", "17500.00")
    for index, month in enumerate(months):
        cost_basis = money(
            base_cost
            + Decimal(index) * Decimal("200.00")
            + Decimal(life_insurance_cost_values[index])
        )
        market_value = money(
            base_value
            + Decimal(index) * Decimal("260.00")
            + Decimal(life_insurance_snapshot_values[index])
        )
        session.add(
            PortfolioSnapshot(
                period=month.strftime("%Y-%m"),
                market_value=market_value,
                cost_basis=cost_basis,
            )
        )
        portfolio_snapshot_count += 1

    # --- Singleton technical household + profile-attributed goal ------------ #
    goal = Goal(
        household_id=household.id, name="Fonds d'urgence", target_amount=money("3000.00"),
        current_amount=money("0.00"), due_date=add_month(anchor, 12), account_id=joint_checking.id,
    )
    session.add(goal)
    await session.flush()
    session.add(
        _model_instance(
            GoalContribution,
            goal_id=goal.id,
            amount=money("750.00"),
            occurred_on=anchor.replace(day=10),
            member_id=alice.id,
            profile_id=alice.id,
            note="Mise de depart",
        )
    )
    goal.current_amount = money("750.00")

    await session.flush()
    if latest_savings_snapshot is None or latest_archived_snapshot is None:
        raise SeedError("Les donnees de demonstration des comptes sont incompletes.")

    snapshot_attachments = [
        (
            latest_savings_snapshot,
            "releve-livret-demo.txt",
            b"Moulaga QA - releve mensuel d'epargne entierement synthetique.\n",
        ),
        (
            latest_archived_snapshot,
            "releve-compte-archive-demo.txt",
            b"Moulaga QA - releve synthetique d'un compte archive.\n",
        ),
    ]
    for snapshot, filename, payload in snapshot_attachments:
        original_name, stored_path, size = await _store_demo_file(filename, payload)
        created_attachment_paths.append(stored_path)
        session.add(
            BalanceSnapshotAttachment(
                snapshot_id=snapshot.id,
                original_name=original_name,
                stored_path=stored_path,
                content_type="text/plain",
                size=size,
            )
        )

    recurring_attachments = [
        (
            salary_series,
            "bulletin-salaire-demo.txt",
            b"Moulaga QA - bulletin de salaire entierement synthetique.\n",
        ),
        (
            credit_insurance_series,
            "contrat-assurance-emprunteur-demo.txt",
            b"Moulaga QA - contrat recurrent entierement synthetique.\n",
        ),
    ]
    for series, filename, payload in recurring_attachments:
        original_name, stored_path, size = await _store_demo_file(filename, payload)
        created_attachment_paths.append(stored_path)
        session.add(
            RecurringSeriesAttachment(
                series_id=series.id,
                original_name=original_name,
                stored_path=stored_path,
                content_type="text/plain",
                size=size,
            )
        )
    fuel_series.document_ignored = True

    debt_attachments = [
        (
            mortgage,
            "offre-pret-immobilier-demo.txt",
            b"Moulaga QA - offre de pret entierement synthetique.\n",
        ),
    ]
    for debt, filename, payload in debt_attachments:
        original_name, stored_path, size = await _store_demo_file(filename, payload)
        created_attachment_paths.append(stored_path)
        session.add(
            DebtAttachment(
                debt_id=debt.id,
                original_name=original_name,
                stored_path=stored_path,
                content_type="text/plain",
                size=size,
            )
        )

    # Synthetic icon for the apartment (minimal PNG header)
    icon_filename = "appartement-icone-demo.png"
    icon_payload = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
        b"\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
        b"\x00\x00\x00\nIDATx\x9cc\xfc\xcf\xc0\x00\x00\x00"
        b"\x00\x04\x00\x01\xaa\x8a\x82\x8b\x00\x00\x00\x00"
        b"IEND\xaeB`\x82"
    )
    original_name, stored_path, size = await _store_demo_file(icon_filename, icon_payload)
    created_attachment_paths.append(stored_path)
    apartment.icon_path = stored_path

    real_estate_attachments = [
        (
            apartment,
            "acte-propriete-demo.txt",
            b"Moulaga QA - acte de propriete entierement synthetique.\n",
        ),
    ]
    for asset, filename, payload in real_estate_attachments:
        original_name, stored_path, size = await _store_demo_file(filename, payload)
        created_attachment_paths.append(stored_path)
        session.add(
            RealEstateAttachment(
                asset_id=asset.id,
                original_name=original_name,
                stored_path=stored_path,
                content_type="text/plain",
                size=size,
            )
        )

    rental_counts = await _seed_rental(
        session,
        created_attachment_paths,
        owner=alice,
        account=checking,
        anchor=anchor,
    )

    total_categories = await session.scalar(select(func.count()).select_from(Category))
    total_recurring = await session.scalar(select(func.count()).select_from(RecurringSeries))

    # --- Work module seeding ------------------------------------------------ #
    current_contract = WorkContract(
        employer="Tech Corp Solutions",
        position="Lead Développeur Fullstack",
        contract_type="CDI",
        start_date=date(2021, 9, 1),
        gross_annual_salary=money("52000.00"),
        work_percentage=100,
        payment_period_months=12,
        recurring_series_id=salary_series.id,
        status="active",
        notes="CDI cadre avec forfait jours, participation & PEE",
        updated_at=stale_year,
    )
    _assign_profile(current_contract, alice)
    previous_contract = WorkContract(
        employer="Studio Numérique Démo",
        position="Développeur fullstack",
        contract_type="CDD",
        start_date=date(2019, 9, 1),
        end_date=date(2021, 8, 31),
        gross_annual_salary=money("42000.00"),
        work_percentage=100,
        payment_period_months=12,
        status="ended",
        notes="Expérience professionnelle entièrement synthétique",
    )
    _assign_profile(previous_contract, alice)
    apprenticeship_contract = WorkContract(
        employer="Atelier Logiciel Démo",
        position="Développeur en alternance",
        contract_type="Alternance",
        start_date=date(2010, 9, 1),
        end_date=date(2012, 8, 31),
        gross_annual_salary=money("18000.00"),
        work_percentage=100,
        payment_period_months=12,
        status="ended",
        notes="Contrat d'alternance entièrement synthétique",
    )
    _assign_profile(apprenticeship_contract, alice)
    internship_contract = WorkContract(
        employer="Laboratoire Numérique Démo",
        position="Stagiaire développement web",
        contract_type="Stage",
        start_date=date(2017, 3, 1),
        end_date=date(2017, 8, 31),
        gross_annual_salary=money("7200.00"),
        work_percentage=100,
        payment_period_months=12,
        status="ended",
        notes="Stage entièrement synthétique",
    )
    _assign_profile(internship_contract, alice)
    bob_contract = WorkContract(
        employer="Atelier Horizon Démo",
        position="Responsable produit",
        contract_type="CDI",
        start_date=date(2022, 2, 1),
        gross_annual_salary=money("44500.00"),
        work_percentage=90,
        payment_period_months=12,
        recurring_series_id=bob_salary_series.id,
        status="active",
        notes="Carrière de Bob entièrement synthétique",
    )
    _assign_profile(bob_contract, bob)
    session.add_all(
        [
            current_contract,
            previous_contract,
            apprenticeship_contract,
            internship_contract,
            bob_contract,
        ]
    )
    await session.flush()

    contract_attachment_payload = (
        b"Moulaga QA - contrat de travail entierement synthetique.\n"
        b"Aucune donnee bancaire ou personnelle reelle.\n"
    )
    original_name, stored_path, size = await _store_demo_file(
        "contrat-travail-demo.txt",
        contract_attachment_payload,
    )
    created_attachment_paths.append(stored_path)
    session.add(
        WorkContractAttachment(
            contract_id=current_contract.id,
            original_name=original_name,
            stored_path=stored_path,
            content_type="text/plain",
            size=size,
        )
    )

    payslip_periods = [
        (
            "2026-09", money("4333.33"), money("3550.00"), money("3380.00"),
            Decimal("7.50"), money("253.50"), money("3126.50"), money("0.00"),
            money("1200.00"), money("0.00")
        ),
        (
            "2026-07", money("4333.33"), money("3550.00"), money("3380.00"),
            Decimal("7.50"), money("253.50"), money("3126.50"), money("0.00"),
            money("1200.00"), money("0.00")
        ),
        (
            "2026-06", money("4333.33"), money("5550.00"), money("5380.00"),
            Decimal("7.50"), money("403.50"), money("4976.50"), money("2000.00"),
            money("1200.00"), money("1500.00")
        ),
        (
            "2026-05", money("4333.33"), money("3550.00"), money("3380.00"),
            Decimal("7.50"), money("253.50"), money("3126.50"), money("0.00"),
            money("1200.00"), money("0.00")
        ),
        (
            "2026-04", money("4333.33"), money("3550.00"), money("3380.00"),
            Decimal("7.50"), money("253.50"), money("3126.50"), money("0.00"),
            money("1200.00"), money("0.00")
        ),
    ]
    payslips = []
    for item in payslip_periods:
        (
            period, gross, taxable_net, net_before, pas_rate,
            pas_amt, net_after, bonus, emp_contrib, profit_sharing
        ) = item
        sl = PaySlip(
            contract_id=current_contract.id,
            period=period,
            gross_salary=gross,
            taxable_net=taxable_net,
            net_before_tax=net_before,
            pas_rate=pas_rate,
            pas_amount=pas_amt,
            net_after_tax=net_after,
            bonuses=bonus,
            employer_contributions=emp_contrib,
            employer_profit_sharing=profit_sharing,
            hours_worked=Decimal("151.67"),
            notes=None,
        )
        payslips.append(sl)
    payslips.append(
        PaySlip(
            contract_id=previous_contract.id,
            period="2021-08",
            gross_salary=money("3500.00"),
            taxable_net=money("2860.00"),
            net_before_tax=money("2740.00"),
            pas_rate=Decimal("6.00"),
            pas_amount=money("164.40"),
            net_after_tax=money("2575.60"),
            bonuses=money("0.00"),
            employer_contributions=money("960.00"),
            employer_profit_sharing=money("0.00"),
            hours_worked=Decimal("151.67"),
            notes="Dernier bulletin du CDD de démonstration",
        )
    )
    # Second slip of a month already covered by the current contract, without any salary:
    # the remuneration chart must add both up instead of dropping to zero.
    payslips.append(
        PaySlip(
            contract_id=previous_contract.id,
            period="2026-05",
            employer_contributions=money("90.00"),
            employer_profit_sharing=money("450.00"),
            notes="Participation versée après la fin du CDD de démonstration",
        )
    )
    payslips.extend(
        [
            PaySlip(
                contract_id=apprenticeship_contract.id,
                period="2010-12",
                gross_salary=money("7088.00"),
                taxable_net=money("5600.00"),
                net_before_tax=money("5500.00"),
                net_after_tax=money("5500.00"),
                notes="Cumul annuel synthétique pour le parcours carrière longue",
            ),
            PaySlip(
                contract_id=apprenticeship_contract.id,
                period="2011-01",
                gross_salary=money("1800.00"),
                taxable_net=money("1420.00"),
                net_before_tax=money("1400.00"),
                net_after_tax=money("1400.00"),
                notes="Bulletin synthétique validant le 5e trimestre avant 21 ans",
            ),
        ]
    )
    payslips.extend(
        [
            PaySlip(
                contract_id=bob_contract.id,
                period="2026-08",
                gross_salary=money("3708.33"),
                taxable_net=money("3000.00"),
                net_before_tax=money("2860.00"),
                pas_rate=Decimal("6.00"),
                pas_amount=money("180.00"),
                net_after_tax=money("2680.00"),
                employer_contributions=money("980.00"),
                hours_worked=Decimal("136.50"),
                notes="Bulletin de paie synthétique de Bob",
            ),
            PaySlip(
                contract_id=bob_contract.id,
                period="2026-04",
                gross_salary=money("3708.33"),
                taxable_net=money("3000.00"),
                net_before_tax=money("2860.00"),
                pas_rate=Decimal("6.00"),
                pas_amount=money("180.00"),
                net_after_tax=money("2680.00"),
                employer_contributions=money("980.00"),
                hours_worked=Decimal("136.50"),
                notes="Bulletin de paie synthétique de Bob",
            ),
        ]
    )
    for payslip in payslips:
        _assign_profile(
            payslip,
            alice if payslip.contract_id != bob_contract.id else bob,
        )
    session.add_all(payslips)
    await session.flush()

    payslip_attachment_payload = (
        b"Moulaga QA - bulletin de paie entierement synthetique.\n"
        b"Aucune donnee bancaire ou personnelle reelle.\n"
    )
    original_name, stored_path, size = await _store_demo_file(
        "bulletin-paie-2026-09-demo.txt",
        payslip_attachment_payload,
    )
    created_attachment_paths.append(stored_path)
    session.add(
        PaySlipAttachment(
            payslip_id=payslips[0].id,
            original_name=original_name,
            stored_path=stored_path,
            content_type="text/plain",
            size=size,
        )
    )

    pension = PensionProfile(
        birth_year=1990,
        birth_month=8,
        target_retirement_age=64,
        validated_quarters=59,
        required_quarters=172,
        estimated_monthly_pension=money("0.00"),
        target_monthly_income=money("3000.00"),
        income_growth_scenario="regular",
        future_work_percentage=100,
        planned_unemployment_months=0,
        notes="59 trimestres hors bulletins saisis ; carrière commencée avant 21 ans",
        updated_at=stale_year,
    )
    _assign_profile(pension, alice)
    bob_pension = PensionProfile(
        birth_year=1988,
        birth_month=3,
        target_retirement_age=64,
        validated_quarters=66,
        required_quarters=172,
        estimated_monthly_pension=money("0.00"),
        target_monthly_income=money("2600.00"),
        income_growth_scenario="regular",
        future_work_percentage=90,
        planned_unemployment_months=3,
        notes="Projection retraite de Bob entièrement synthétique",
    )
    _assign_profile(bob_pension, bob)
    session.add_all([pension, bob_pension])
    await session.flush()

    return SeedResult(
        accounts=11,
        snapshots=snapshot_count,
        categories=int(total_categories or 0),
        recurring=int(total_recurring or 0),
        debts=4,
        real_estate_assets=4,
        holdings=8,
        holding_operations=14,
        contributions=contribution_count,
        households=1,
        profiles=len(profiles),
        goals=1,
        portfolio_snapshots=portfolio_snapshot_count,
        snapshot_attachments=len(snapshot_attachments),
        recurring_attachments=len(recurring_attachments),
        debt_attachments=len(debt_attachments),
        real_estate_attachments=len(real_estate_attachments),
        contracts=5,
        contract_attachments=1,
        payslips=len(payslips),
        payslip_attachments=1,
        **rental_counts,
        **await _seed_savings_plan(session, alice=alice, bob=bob, months=months, pea=invest,
                                   life_insurance=life_insurance),
    )


async def _seed_savings_plan(
    session: AsyncSession,
    *,
    alice: object,
    bob: object,
    months: Sequence[date],
    pea: Account,
    life_insurance: Account,
) -> dict[str, int]:
    """Cover each step state, both journal shapes and a gain next to a loss."""
    today = date.today()
    steps = [
        SavingsPlanStep(
            profile_id=alice.id,
            title="Renforcer le PEA demo",
            status="in_progress",
            target_amount=money("6000.00"),
            done_amount=money("1500.00"),
            due_date=add_month(today, 3),
            notes="Trois versements espacés d'un mois",
        ),
        SavingsPlanStep(
            profile_id=alice.id,
            title="Comparer les frais bancaires",
            status="todo",
            due_date=add_month(today, -1),
        ),
        SavingsPlanStep(
            profile_id=alice.id,
            title="Programmer un versement mensuel",
            status="todo",
        ),
        SavingsPlanStep(
            profile_id=alice.id,
            title="Constituer la réserve de précaution",
            status="done",
            target_amount=money("5000.00"),
            done_amount=money("5000.00"),
            completed_on=add_month(today, -2),
        ),
        SavingsPlanStep(
            profile_id=bob.id,
            title="Ouvrir un livret pour Bob",
            status="todo",
            target_amount=money("800.00"),
        ),
    ]
    decisions = [
        SavingsPlanDecision(
            profile_id=alice.id,
            decided_on=add_month(today, -1),
            title="Privilégier un seul ETF Monde",
            reason="Moins de lignes à suivre et une répartition plus large",
            review_condition="Les frais de l'ETF augmentent nettement",
        ),
        SavingsPlanDecision(
            profile_id=alice.id,
            decided_on=add_month(today, -3),
            title="Conserver les obligations",
        ),
    ]
    # The PEA start value makes the bond loss and later purchases visible, while
    # the life insurance outperforms its reference savings rate.
    accounts = [
        SavingsPlanAccount(
            profile_id=alice.id,
            account_id=pea.id,
            started_on=months[0].replace(day=28),
            start_value=money("2600.00"),
            reference_rate=Decimal("1.700"),
        ),
        SavingsPlanAccount(
            profile_id=alice.id,
            account_id=life_insurance.id,
            started_on=months[0].replace(day=28),
            start_value=money("17500.00"),
            reference_rate=Decimal("1.700"),
        ),
    ]
    session.add_all([*steps, *decisions, *accounts])
    await session.flush()
    return {
        "savings_plan_steps": len(steps),
        "savings_plan_decisions": len(decisions),
        "savings_plan_accounts": len(accounts),
    }


async def _seed_rental(
    session: AsyncSession,
    created_attachment_paths: list[str],
    *,
    owner: object,
    account: Account,
    anchor: date,
) -> dict[str, int]:
    """Synthetic rental property covering every state of the rental module."""
    studio = RealEstateAsset(
        name="Studio locatif demo",
        property_type="rental",
        address="Adresse entièrement fictive, 69000 Lyon",
        acquired_on=add_month(anchor, -36),
        purchase_price=money("150000.00"),
        current_value=money("162000.00"),
        ownership_share=Decimal("100.00"),
    )
    session.add(studio)
    await session.flush()
    await _link_resource_owners(
        session,
        studio,
        (owner,),
        ("RealEstateAssetOwner", "RealEstateOwner", "RealEstateProfile"),
    )

    rent_income = RecurringSeries(
        label="Loyer · Studio locatif demo · Locataire actuel demo",
        account_id=account.id,
        category_id=None,
        frequency="monthly",
        next_due=add_month(anchor, 1).replace(day=5),
        amount=money("650.00"),
        amount_type="fixed",
        status="active",
        recurring_type="rental_income",
    )
    previous_rent_income = RecurringSeries(
        label="Loyer · Studio locatif demo · Ancien locataire demo",
        account_id=account.id,
        category_id=None,
        frequency="monthly",
        next_due=add_month(anchor, -14).replace(day=5),
        amount=money("600.00"),
        amount_type="fixed",
        status="ended",
        recurring_type="rental_income",
    )
    quarter_anchor = anchor.replace(month=((anchor.month - 1) // 3) * 3 + 1)
    condo_start = add_month(quarter_anchor, -24)
    condo_series = RecurringSeries(
        label="Charges de copropriété · Studio locatif demo",
        account_id=account.id,
        category_id=None,
        frequency="quarterly",
        next_due=add_month(quarter_anchor, 3),
        amount=money("-360.00"),
        amount_type="fixed",
        status="active",
        recurring_type="rental_charge",
    )
    insurance_series = RecurringSeries(
        label="Assurance PNO · Studio locatif demo",
        account_id=account.id,
        category_id=None,
        frequency="yearly",
        next_due=add_month(anchor, 4),
        amount=money("-150.00"),
        amount_type="fixed",
        status="active",
        recurring_type="home_insurance",
    )
    management_series = RecurringSeries(
        label="Honoraires de gestion · Studio locatif demo",
        account_id=account.id,
        category_id=None,
        frequency="monthly",
        next_due=add_month(anchor, 1),
        amount=money("-46.80"),
        amount_type="fixed",
        status="active",
        recurring_type="rental_charge",
    )
    session.add_all(
        [rent_income, previous_rent_income, condo_series, insurance_series, management_series]
    )
    await session.flush()

    previous_lease = RentalLease(
        asset_id=studio.id,
        tenant_name="Ancien locataire demo",
        start_date=add_month(anchor, -30),
        end_date=add_month(anchor, -14) - timedelta(days=1),
        rent_amount=money("560.00"),
        charges_amount=money("40.00"),
        deposit_amount=money("560.00"),
        payment_day=5,
        furnished=False,
        recurring_series_id=previous_rent_income.id,
        notes="Bail terminé : consultable pour l'historique",
    )
    current_lease = RentalLease(
        asset_id=studio.id,
        tenant_name="Locataire actuel demo",
        start_date=add_month(anchor, -12),
        rent_amount=money("600.00"),
        charges_amount=money("50.00"),
        deposit_amount=money("600.00"),
        payment_day=5,
        furnished=True,
        recurring_series_id=rent_income.id,
        notes="Bail meublé synthétique",
    )
    session.add_all([previous_lease, current_lease])
    await session.flush()

    payments: list[RentalPayment] = []
    for offset in range(30, 14, -1):
        month = add_month(anchor, -offset)
        payments.append(
            RentalPayment(
                lease_id=previous_lease.id,
                period=f"{month.year:04d}-{month.month:02d}",
                amount_received=money("600.00"),
                received_on=month.replace(day=5),
            )
        )
    # The latest due month is left to fill in.
    for offset in range(12, 0, -1):
        if offset == 1:
            continue
        month = add_month(anchor, -offset)
        payments.append(
            RentalPayment(
                lease_id=current_lease.id,
                period=f"{month.year:04d}-{month.month:02d}",
                amount_received=money("650.00"),
                received_on=month.replace(day=5),
            )
        )
    session.add_all(payments)
    await session.flush()

    condo = RentalCharge(
        asset_id=studio.id,
        kind="condo_fees",
        label="Charges de copropriété",
        provider="Syndic fictif demo",
        amount=money("360.00"),
        frequency="quarterly",
        start_date=condo_start,
        statement_expected=True,
        recurring_series_id=condo_series.id,
    )
    insurance = RentalCharge(
        asset_id=studio.id,
        kind="insurance",
        label="Assurance PNO",
        provider="Assureur fictif demo",
        amount=money("150.00"),
        frequency="yearly",
        start_date=add_month(anchor, -32),
        statement_expected=False,
        recurring_series_id=insurance_series.id,
    )
    property_tax = RentalCharge(
        asset_id=studio.id,
        kind="property_tax",
        label="Taxe foncière",
        amount=money("820.00"),
        frequency="yearly",
        start_date=add_month(anchor, -27).replace(day=15),
        statement_expected=False,
        notes="Non liée au budget pour illustrer une charge hors récurrent",
    )
    management = RentalCharge(
        asset_id=studio.id,
        kind="management",
        label="Honoraires de gestion",
        provider="Agence de gestion fictive demo",
        # 6 % before tax of 650.00, plus 20 % VAT.
        amount=money("46.80"),
        fee_rate=Decimal("6.00"),
        fee_vat_rate=Decimal("20.00"),
        frequency="monthly",
        start_date=add_month(anchor, -12),
        statement_expected=False,
        recurring_series_id=management_series.id,
    )
    session.add_all([condo, insurance, property_tax, management])
    await session.flush()

    # Every completed quarter has a statement except the most recent one.
    statements: list[RentalChargeStatement] = []
    for index in range(8, 1, -1):
        quarter = add_month(quarter_anchor, -3 * index)
        statements.append(
            RentalChargeStatement(
                asset_id=studio.id,
                charge_id=condo.id,
                period=f"{quarter.year:04d}-{quarter.month:02d}",
                amount=money("342.00" if index % 2 else "371.50"),
                recoverable_amount=money("210.00"),
                notes="Décompte trimestriel synthétique",
            )
        )
    session.add_all(statements)

    expenses = [
        RentalExpense(
            asset_id=studio.id,
            spent_on=add_month(anchor, -3).replace(day=12),
            kind="repair",
            label="Remplacement du chauffe-eau",
            amount=money("480.00"),
        ),
        RentalExpense(
            asset_id=studio.id,
            spent_on=add_month(anchor, -14).replace(day=20),
            kind="works",
            label="Rafraîchissement entre deux locataires",
            amount=money("2350.00"),
            notes="Peinture et sols",
        ),
    ]
    session.add_all(expenses)
    await session.flush()

    # Documents live on received rents, charge statements and expenses.
    attachments = [
        (RentalPaymentAttachment, "payment_id", payments[-2].id, "quittance-loyer-demo.txt"),
        (
            RentalChargeStatementAttachment,
            "statement_id",
            statements[-1].id,
            "decompte-charges-demo.txt",
        ),
        (RentalExpenseAttachment, "expense_id", expenses[0].id, "facture-chauffe-eau-demo.txt"),
    ]
    for model, owner_field, owner_id, filename in attachments:
        original_name, stored_path, size = await _store_demo_file(
            filename,
            b"Moulaga QA - document locatif entierement synthetique.\n",
        )
        created_attachment_paths.append(stored_path)
        session.add(
            model(
                original_name=original_name,
                stored_path=stored_path,
                content_type="text/plain",
                size=size,
                **{owner_field: owner_id},
            )
        )
    await session.flush()

    # A second rented property shows how every rental view is split per property.
    parking = RealEstateAsset(
        name="Parking locatif demo",
        property_type="rental",
        address="Adresse entièrement fictive, 69000 Lyon",
        acquired_on=add_month(anchor, -10),
        purchase_price=money("18000.00"),
        current_value=money("19000.00"),
        ownership_share=Decimal("100.00"),
    )
    session.add(parking)
    await session.flush()
    await _link_resource_owners(
        session,
        parking,
        (owner,),
        ("RealEstateAssetOwner", "RealEstateOwner", "RealEstateProfile"),
    )
    parking_lease = RentalLease(
        asset_id=parking.id,
        tenant_name="Locataire parking demo",
        start_date=add_month(anchor, -6),
        rent_amount=money("85.00"),
        charges_amount=money("0.00"),
        deposit_amount=money("85.00"),
        payment_day=1,
    )
    session.add(parking_lease)
    await session.flush()
    parking_payments = [
        RentalPayment(
            lease_id=parking_lease.id,
            period=f"{month.year:04d}-{month.month:02d}",
            amount_received=money("85.00"),
            received_on=month,
        )
        for month in (add_month(anchor, -offset) for offset in range(6, 0, -1))
    ]
    session.add_all(parking_payments)
    session.add(
        RentalCharge(
            asset_id=parking.id,
            kind="property_tax",
            label="Taxe foncière",
            amount=money("95.00"),
            frequency="yearly",
            start_date=add_month(anchor, -2).replace(day=15),
            statement_expected=False,
        )
    )
    session.add(
        RentalCharge(
            asset_id=parking.id,
            kind="management",
            label="Honoraires de gestion",
            provider="Agence de gestion fictive demo",
            amount=money("6.50"),
            frequency="monthly",
            start_date=add_month(anchor, -6),
            statement_expected=False,
            notes="Montant fixe, à comparer aux honoraires en pourcentage du studio",
        )
    )
    await session.flush()
    return {
        "rental_leases": 3,
        "rental_payments": len(payments) + len(parking_payments),
        "rental_charges": 6,
        "rental_statements": len(statements),
        "rental_expenses": len(expenses),
        "rental_attachments": len(attachments),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Remplit une base de QA temporaire avec des donnees synthetiques. "
            "Reserve au developpement: definir MOULAGA_DATA_DIR vers un dossier dedie."
        )
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reinitialise la base avant de semer (efface les donnees existantes).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = asyncio.run(seed_demo(reset=args.reset))
    except SeedError as exc:
        print(f"Seed annule: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print("Seed annule: impossible d'ouvrir la base de QA locale.", file=sys.stderr)
        return 1

    # Only counts are printed; the database path is intentionally never shown.
    print(
        "Donnees de demo generees: "
        f"{result.accounts} comptes, {result.snapshots} releves, "
        f"{result.categories} categories, {result.recurring} recurrence(s), "
        f"{result.debts} dette(s), "
        f"{result.real_estate_assets} bien(s) immobilier(s), "
        f"{result.holdings} actif(s), {result.holding_operations} operation(s), "
        f"{result.contributions} versement(s), "
        f"{result.portfolio_snapshots} valorisation(s), "
        f"{result.households} foyer, {result.profiles} profil(s), {result.goals} objectif, "
        f"{result.snapshot_attachments} releve(s) joint(s), "
        f"{result.recurring_attachments} piece(s) jointe(s) recurrente(s), "
        f"{result.debt_attachments} piece(s) jointe(s) de dette, "
        f"{result.real_estate_attachments} piece(s) jointe(s) immobiliere(s)."
        f" {result.contracts} contrat(s), "
        f"{result.contract_attachments} contrat(s) joint(s), "
        f"{result.payslips} fiche(s) de paie, "
        f"{result.payslip_attachments} bulletin(s) joint(s). "
        f"{result.rental_leases} bail(baux), {result.rental_payments} loyer(s) encaisse(s), "
        f"{result.rental_charges} charge(s) locative(s), "
        f"{result.rental_statements} decompte(s), "
        f"{result.rental_expenses} frais exceptionnel(s), "
        f"{result.rental_attachments} piece(s) jointe(s) locative(s). "
        f"{result.savings_plan_steps} etape(s) de plan d'epargne, "
        f"{result.savings_plan_decisions} decision(s), "
        f"{result.savings_plan_accounts} compte(s) suivi(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
