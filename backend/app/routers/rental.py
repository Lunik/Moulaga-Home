"""Rental module: leases, received rents, property charges, statements and expenses.

Documents are attached to received rents, charge statements and exceptional expenses.

Access always follows the ownership of the parent real-estate asset. Received
rents and charges are linked to recurring series, which stay the only source of
the budget: this module never feeds budget totals by itself.
"""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..account_access import require_account, require_active_profile
from ..attachments import attachment_path, remove_attachment, store_attachment
from ..common import add_month, local_today, money
from ..db import get_session
from ..models import (
    HouseholdMember,
    RealEstateAsset,
    RealEstateAssetOwner,
    RecurringSeries,
    RentalCharge,
    RentalChargeStatement,
    RentalChargeStatementAttachment,
    RentalExpense,
    RentalExpenseAttachment,
    RentalLease,
    RentalPayment,
    RentalPaymentAttachment,
    utc_now,
)
from ..schemas import (
    RentalAttachmentRead,
    RentalChargeCreate,
    RentalChargeRead,
    RentalChargeStatementCreate,
    RentalChargeStatementRead,
    RentalChargeStatementUpdate,
    RentalChargeUpdate,
    RentalExpenseCreate,
    RentalExpenseRead,
    RentalExpenseUpdate,
    RentalLeaseCreate,
    RentalLeaseRead,
    RentalLeaseUpdate,
    RentalMonthPoint,
    RentalPaymentRead,
    RentalPaymentUpsert,
    RentalPropertySummary,
    RentalRentPeriod,
    RentalSummary,
)

router = APIRouter(prefix="/rental", tags=["rental"])

ZERO = Decimal("0.00")
HUNDRED = Decimal("100")
DEFAULT_VAT_RATE = Decimal("20.00")
FREQUENCY_MONTHS = {"monthly": 1, "quarterly": 3, "yearly": 12}
RENTAL_PROPERTY_TYPES = frozenset({"rental", "commercial"})
MAX_MISSING_STATEMENTS = 24
CHARGE_RECURRING_TYPES = {
    "insurance": "home_insurance",
    "property_tax": "tax",
}


# --------------------------------------------------------------------------- #
# Period helpers
# --------------------------------------------------------------------------- #
def period_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def period_start(period: str) -> date:
    year, month = period.split("-")
    return date(int(year), int(month), 1)


def period_end(period: str) -> date:
    start = period_start(period)
    return start.replace(day=monthrange(start.year, start.month)[1])


def _clamped_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, monthrange(year, month)[1]))


def lease_is_active(lease: RentalLease, day: date) -> bool:
    return lease.start_date <= day and (lease.end_date is None or lease.end_date >= day)


def lease_periods(lease: RentalLease, first: date, last: date) -> list[str]:
    """Months of ``[first, last]`` in which the lease runs at least one day."""
    start = max(first, lease.start_date).replace(day=1)
    end = last if lease.end_date is None else min(last, lease.end_date)
    periods: list[str] = []
    cursor = start
    while cursor <= end:
        periods.append(period_of(cursor))
        cursor = add_month(cursor, 1)
    return periods


def lease_due_date(lease: RentalLease, period: str) -> date:
    start = period_start(period)
    return _clamped_day(start.year, start.month, lease.payment_day)


def lease_monthly_total(lease: RentalLease) -> Decimal:
    return money(Decimal(lease.rent_amount) + Decimal(lease.charges_amount))


def charge_is_active(charge: RentalCharge, day: date) -> bool:
    return charge.start_date <= day and (charge.end_date is None or charge.end_date >= day)


def charge_periods(charge: RentalCharge, first: date, last: date) -> list[str]:
    """First months of the charge periods starting within ``[first, last]``."""
    step = FREQUENCY_MONTHS[charge.frequency]
    cursor = charge.start_date.replace(day=1)
    end = last if charge.end_date is None else min(last, charge.end_date)
    periods: list[str] = []
    while cursor <= end:
        if cursor >= first.replace(day=1):
            periods.append(period_of(cursor))
        cursor = add_month(cursor, step)
    return periods


def management_fee(charge: RentalCharge, rents: Decimal) -> Decimal:
    """Fee including VAT on ``rents``; both parts are rounded like agency statements."""
    before_tax = money(rents * Decimal(charge.fee_rate or 0) / HUNDRED)
    return money(before_tax + money(before_tax * Decimal(charge.fee_vat_rate or 0) / HUNDRED))


def expected_monthly_rents(leases: Iterable[RentalLease], today: date) -> Decimal:
    """Rents and charges of the running leases, else of the ones about to start."""
    remaining = [lease for lease in leases if lease.end_date is None or lease.end_date >= today]
    running = [lease for lease in remaining if lease.start_date <= today]
    return money(sum((lease_monthly_total(lease) for lease in running or remaining), ZERO))


def charge_expected_amount(charge: RentalCharge, monthly_rents: Decimal) -> Decimal:
    """Planned amount of one period: fixed, or a share of the expected rents."""
    if charge.fee_rate is None:
        return money(charge.amount)
    return management_fee(charge, monthly_rents)


def charge_annual_amount(charge: RentalCharge, monthly_rents: Decimal) -> Decimal:
    return money(
        charge_expected_amount(charge, monthly_rents)
        * (12 // FREQUENCY_MONTHS[charge.frequency])
    )


def missing_statement_periods(
    charge: RentalCharge,
    covered_periods: set[str],
    today: date,
) -> list[str]:
    """Completed charge periods without any statement, most recent first."""
    if not charge.statement_expected:
        return []
    step = FREQUENCY_MONTHS[charge.frequency]
    missing = [
        period
        for period in charge_periods(charge, charge.start_date, today)
        if add_month(period_start(period), step) <= today and period not in covered_periods
    ]
    return list(reversed(missing))[:MAX_MISSING_STATEMENTS]


def _next_occurrence(anchor: date, step_months: int, not_before: date) -> date:
    index = 0
    cursor = anchor
    while cursor < not_before:
        index += 1
        cursor = add_month(anchor, step_months * index)
    return cursor


# --------------------------------------------------------------------------- #
# Access helpers
# --------------------------------------------------------------------------- #
async def _visible_asset_ids(session: AsyncSession, profile_id: int) -> set[int]:
    return set(
        (
            await session.scalars(
                select(RealEstateAssetOwner.asset_id).where(
                    RealEstateAssetOwner.member_id == profile_id
                )
            )
        ).all()
    )


async def _require_asset(
    session: AsyncSession, asset_id: int, profile_id: int
) -> RealEstateAsset:
    if asset_id not in await _visible_asset_ids(session, profile_id):
        raise HTTPException(status_code=404, detail="Bien immobilier introuvable")
    asset = await session.get(RealEstateAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Bien immobilier introuvable")
    return asset


async def _require_owned(
    session: AsyncSession,
    model: Any,
    resource_id: int,
    profile_id: int,
    detail: str,
) -> Any:
    resource = await session.get(model, resource_id)
    if resource is None or resource.asset_id not in await _visible_asset_ids(
        session, profile_id
    ):
        raise HTTPException(status_code=404, detail=detail)
    return resource


async def _require_lease(session: AsyncSession, lease_id: int, profile_id: int) -> RentalLease:
    return await _require_owned(session, RentalLease, lease_id, profile_id, "Bail introuvable")


async def _require_payment(
    session: AsyncSession, payment_id: int, profile_id: int
) -> RentalPayment:
    payment = await session.get(RentalPayment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Encaissement introuvable")
    await _require_lease(session, payment.lease_id, profile_id)
    return payment


async def _require_charge(
    session: AsyncSession, charge_id: int, profile_id: int
) -> RentalCharge:
    return await _require_owned(session, RentalCharge, charge_id, profile_id, "Charge introuvable")


async def _require_statement(
    session: AsyncSession, statement_id: int, profile_id: int
) -> RentalChargeStatement:
    return await _require_owned(
        session, RentalChargeStatement, statement_id, profile_id, "Decompte introuvable"
    )


async def _require_expense(
    session: AsyncSession, expense_id: int, profile_id: int
) -> RentalExpense:
    return await _require_owned(session, RentalExpense, expense_id, profile_id, "Frais introuvable")


async def _require_visible_series(
    session: AsyncSession, series_id: int, profile_id: int
) -> RecurringSeries:
    series = await session.get(RecurringSeries, series_id)
    if series is None:
        raise HTTPException(status_code=404, detail="Recurrence budgetaire introuvable")
    await require_account(session, series.account_id, profile_id=profile_id)
    return series


async def _new_series(
    session: AsyncSession,
    *,
    account_id: int,
    profile_id: int,
    label: str,
    amount: Decimal,
    frequency: str,
    next_due: date,
    recurring_type: str,
    ended: bool,
) -> RecurringSeries:
    await require_account(session, account_id, writable=True, profile_id=profile_id)
    series = RecurringSeries(
        label=label[:200],
        account_id=account_id,
        category_id=None,
        frequency=frequency,
        next_due=next_due,
        amount=money(amount),
        amount_type="fixed",
        status="ended" if ended else "active",
        recurring_type=recurring_type,
    )
    session.add(series)
    await session.flush()
    return series


# --------------------------------------------------------------------------- #
# Leases
# --------------------------------------------------------------------------- #
async def _attachment_counts(
    session: AsyncSession, column: Any, ids: list[int]
) -> dict[int, int]:
    if not ids:
        return {}
    rows = await session.execute(
        select(column, func.count()).where(column.in_(ids)).group_by(column)
    )
    return {int(owner_id): int(count) for owner_id, count in rows.all()}


def _lease_read(lease: RentalLease, asset_name: str) -> RentalLeaseRead:
    return RentalLeaseRead(
        id=lease.id,
        asset_id=lease.asset_id,
        asset_name=asset_name,
        tenant_name=lease.tenant_name,
        start_date=lease.start_date,
        end_date=lease.end_date,
        rent_amount=money(lease.rent_amount),
        charges_amount=money(lease.charges_amount),
        deposit_amount=money(lease.deposit_amount),
        payment_day=lease.payment_day,
        furnished=lease.furnished,
        recurring_series_id=lease.recurring_series_id,
        notes=lease.notes,
        active=lease_is_active(lease, local_today()),
        monthly_total=lease_monthly_total(lease),
    )


async def _lease_response(session: AsyncSession, lease: RentalLease) -> RentalLeaseRead:
    asset = await session.get(RealEstateAsset, lease.asset_id)
    return _lease_read(lease, asset.name if asset else "")


def _lease_series_next_due(lease: RentalLease) -> date:
    today = local_today()
    reference = max(today, lease.start_date)
    candidate = _clamped_day(reference.year, reference.month, lease.payment_day)
    if candidate < reference:
        following = add_month(reference.replace(day=1), 1)
        candidate = _clamped_day(following.year, following.month, lease.payment_day)
    return candidate


async def _create_lease_series(
    session: AsyncSession, lease: RentalLease, account_id: int, profile_id: int
) -> RecurringSeries:
    asset = await session.get(RealEstateAsset, lease.asset_id)
    return await _new_series(
        session,
        account_id=account_id,
        profile_id=profile_id,
        label=f"Loyer · {asset.name if asset else 'Bien'} · {lease.tenant_name}",
        amount=lease_monthly_total(lease),
        frequency="monthly",
        next_due=_lease_series_next_due(lease),
        recurring_type="rental_income",
        ended=lease.end_date is not None and lease.end_date < local_today(),
    )


@router.get("/leases", response_model=list[RentalLeaseRead])
async def list_leases(
    asset_id: int | None = None,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> list[RentalLeaseRead]:
    visible = await _visible_asset_ids(session, profile.id)
    if asset_id is not None:
        visible &= {asset_id}
    rows = (
        await session.execute(
            select(RentalLease, RealEstateAsset.name)
            .join(RealEstateAsset, RealEstateAsset.id == RentalLease.asset_id)
            .where(RentalLease.asset_id.in_(visible))
            .order_by(RentalLease.start_date.desc(), RentalLease.id.desc())
        )
    ).all()
    return [_lease_read(lease, name) for lease, name in rows]


@router.post("/leases", response_model=RentalLeaseRead, status_code=201)
async def create_lease(
    payload: RentalLeaseCreate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalLeaseRead:
    await _require_asset(session, payload.asset_id, profile.id)
    if payload.recurring_series_id is not None:
        await _require_visible_series(session, payload.recurring_series_id, profile.id)
    lease = RentalLease(**payload.model_dump(exclude={"recurring_account_id"}))
    session.add(lease)
    await session.flush()
    if payload.recurring_account_id is not None:
        series = await _create_lease_series(
            session, lease, payload.recurring_account_id, profile.id
        )
        lease.recurring_series_id = series.id
    await _sync_management_fees(session, lease.asset_id)
    await session.commit()
    await session.refresh(lease)
    return await _lease_response(session, lease)


@router.patch("/leases/{lease_id}", response_model=RentalLeaseRead)
async def update_lease(
    lease_id: int,
    payload: RentalLeaseUpdate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalLeaseRead:
    lease = await _require_lease(session, lease_id, profile.id)
    data = payload.model_dump(exclude_unset=True)
    account_id = data.pop("recurring_account_id", None)
    if data.get("recurring_series_id") is not None:
        await _require_visible_series(session, data["recurring_series_id"], profile.id)
    previous_total = lease_monthly_total(lease)
    for field, value in data.items():
        if field in {"tenant_name", "start_date", "rent_amount", "charges_amount",
                     "deposit_amount", "payment_day", "furnished"} and value is None:
            raise HTTPException(status_code=422, detail=f"Le champ {field} est requis")
        setattr(lease, field, value)
    if lease.end_date is not None and lease.end_date < lease.start_date:
        raise HTTPException(status_code=422, detail="La fin du bail doit suivre son debut")
    lease.updated_at = utc_now()

    if account_id is not None and lease.recurring_series_id is None:
        series = await _create_lease_series(session, lease, account_id, profile.id)
        lease.recurring_series_id = series.id
    elif lease.recurring_series_id is not None:
        series = await session.get(RecurringSeries, lease.recurring_series_id)
        if series is not None:
            # Keep the budget source aligned with the lease it represents.
            if lease_monthly_total(lease) != previous_total:
                series.amount = lease_monthly_total(lease)
                series.amount_updated_at = utc_now()
            if (
                lease.end_date is not None
                and lease.end_date < local_today()
                and series.status == "active"
            ):
                series.status = "ended"
    await _sync_management_fees(session, lease.asset_id)
    await session.commit()
    await session.refresh(lease)
    return await _lease_response(session, lease)


@router.delete("/leases/{lease_id}", status_code=204)
async def delete_lease(
    lease_id: int,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    lease = await _require_lease(session, lease_id, profile.id)
    paths = (
        await session.scalars(
            select(RentalPaymentAttachment.stored_path)
            .join(RentalPayment, RentalPayment.id == RentalPaymentAttachment.payment_id)
            .where(RentalPayment.lease_id == lease.id)
        )
    ).all()
    asset_id = lease.asset_id
    await session.delete(lease)
    await _sync_management_fees(session, asset_id)
    await session.commit()
    for path in paths:
        remove_attachment(path)


# --------------------------------------------------------------------------- #
# Rent periods & payments
# --------------------------------------------------------------------------- #
async def _lease_management_fees(
    session: AsyncSession, lease: RentalLease, periods: list[str]
) -> dict[str, Decimal]:
    """Management fees borne by ``lease`` each month, including VAT.

    Fees belong to the property: leases running the same month share them in
    proportion to their rents, received or else expected. A statement replaces
    the computed fee, as in the net income.
    """
    if not periods:
        return {}
    charges = (
        await session.scalars(
            select(RentalCharge).where(
                RentalCharge.asset_id == lease.asset_id,
                RentalCharge.kind == "management",
            )
        )
    ).all()
    if not charges:
        return {}
    leases = (
        await session.scalars(
            select(RentalLease)
            .where(RentalLease.asset_id == lease.asset_id)
            .order_by(RentalLease.id)
        )
    ).all()
    received = {
        (payment.lease_id, payment.period): money(payment.amount_received)
        for payment in (
            await session.scalars(
                select(RentalPayment).where(
                    RentalPayment.lease_id.in_([item.id for item in leases]),
                    RentalPayment.period.in_(periods),
                )
            )
        ).all()
    }
    statements = {
        (statement.charge_id, statement.period): money(statement.amount)
        for statement in (
            await session.scalars(
                select(RentalChargeStatement).where(
                    RentalChargeStatement.charge_id.in_([charge.id for charge in charges]),
                    RentalChargeStatement.period.in_(periods),
                )
            )
        ).all()
    }
    first, last = period_start(periods[0]), period_end(periods[-1])
    charged = {charge.id: set(charge_periods(charge, first, last)) for charge in charges}

    fees: dict[str, Decimal] = {}
    for period in periods:
        running = [
            item for item in leases if lease_periods(item, period_start(period), period_end(period))
        ]
        rents = [
            received.get((item.id, period), lease_monthly_total(item)) for item in running
        ]
        total_rents = sum(rents, ZERO)
        total_fees = ZERO
        for charge in charges:
            if period in charged[charge.id]:
                statement = statements.get((charge.id, period))
                total_fees += (
                    statement
                    if statement is not None
                    else charge_expected_amount(charge, total_rents)
                )
        # Nothing received at all: a fixed fee is still due, share it on expected rents.
        weights = rents if total_rents else [lease_monthly_total(item) for item in running]
        if not sum(weights, ZERO):
            weights = [Decimal(1)] * len(running)
        total_weight = sum(weights, ZERO)
        index = next(i for i, item in enumerate(running) if item.id == lease.id)
        before = sum(weights[:index], ZERO)
        # Rounding cumulated shares keeps their sum equal to the fees of the month.
        fees[period] = money(total_fees * (before + weights[index]) / total_weight) - money(
            total_fees * before / total_weight
        )
    return fees


def _rent_period(
    lease: RentalLease,
    period: str,
    payment: RentalPayment | None,
    management_fees: Decimal,
    attachment_count: int = 0,
) -> RentalRentPeriod:
    amount_due = lease_monthly_total(lease)
    amount_received = money(payment.amount_received) if payment else ZERO
    return RentalRentPeriod(
        lease_id=lease.id,
        period=period,
        due_date=lease_due_date(lease, period),
        amount_due=amount_due,
        amount_received=amount_received,
        management_fees=management_fees,
        net_amount=money((amount_received if payment else amount_due) - management_fees),
        received_on=payment.received_on if payment else None,
        payment_id=payment.id if payment else None,
        notes=payment.notes if payment else None,
        attachment_count=attachment_count,
    )


@router.get("/leases/{lease_id}/rents", response_model=list[RentalRentPeriod])
async def list_lease_rents(
    lease_id: int,
    year: int | None = Query(default=None, ge=1900, le=2200),
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> list[RentalRentPeriod]:
    lease = await _require_lease(session, lease_id, profile.id)
    target_year = year or local_today().year
    periods = lease_periods(lease, date(target_year, 1, 1), date(target_year, 12, 31))
    payments = {
        payment.period: payment
        for payment in (
            await session.scalars(
                select(RentalPayment).where(
                    RentalPayment.lease_id == lease.id,
                    RentalPayment.period.in_(periods),
                )
            )
        ).all()
    }
    counts = await _attachment_counts(
        session,
        RentalPaymentAttachment.payment_id,
        [payment.id for payment in payments.values()],
    )
    fees = await _lease_management_fees(session, lease, periods)
    return [
        _rent_period(
            lease,
            period,
            payments.get(period),
            fees.get(period, ZERO),
            counts.get(payments[period].id, 0) if period in payments else 0,
        )
        for period in periods
    ]


@router.put("/leases/{lease_id}/payments", response_model=RentalPaymentRead)
async def upsert_payment(
    lease_id: int,
    payload: RentalPaymentUpsert,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalPayment:
    lease = await _require_lease(session, lease_id, profile.id)
    if not lease_periods(lease, period_start(payload.period), period_end(payload.period)):
        raise HTTPException(status_code=422, detail="Ce mois est hors de la duree du bail")
    payment = await session.scalar(
        select(RentalPayment).where(
            RentalPayment.lease_id == lease.id,
            RentalPayment.period == payload.period,
        )
    )
    if payment is None:
        payment = RentalPayment(lease_id=lease.id, period=payload.period)
        session.add(payment)
    payment.amount_received = money(payload.amount_received)
    payment.received_on = payload.received_on
    payment.notes = payload.notes
    await session.commit()
    await session.refresh(payment)
    return payment


@router.delete("/leases/{lease_id}/payments/{period}", status_code=204)
async def delete_payment(
    lease_id: int,
    period: str,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    lease = await _require_lease(session, lease_id, profile.id)
    payment = await session.scalar(
        select(RentalPayment).where(
            RentalPayment.lease_id == lease.id,
            RentalPayment.period == period,
        )
    )
    if payment is None:
        raise HTTPException(status_code=404, detail="Encaissement introuvable")
    paths = (
        await session.scalars(
            select(RentalPaymentAttachment.stored_path).where(
                RentalPaymentAttachment.payment_id == payment.id
            )
        )
    ).all()
    await session.delete(payment)
    await session.commit()
    for path in paths:
        remove_attachment(path)


# --------------------------------------------------------------------------- #
# Property charges
# --------------------------------------------------------------------------- #
async def _statement_periods_by_charge(
    session: AsyncSession, charge_ids: list[int]
) -> dict[int, set[str]]:
    covered: dict[int, set[str]] = defaultdict(set)
    if not charge_ids:
        return covered
    rows = await session.execute(
        select(RentalChargeStatement.charge_id, RentalChargeStatement.period).where(
            RentalChargeStatement.charge_id.in_(charge_ids)
        )
    )
    for charge_id, period in rows.all():
        covered[int(charge_id)].add(period)
    return covered


async def _expected_rents_by_asset(
    session: AsyncSession, asset_ids: Iterable[int]
) -> dict[int, Decimal]:
    by_asset: dict[int, list[RentalLease]] = defaultdict(list)
    for lease in (
        await session.scalars(select(RentalLease).where(RentalLease.asset_id.in_(asset_ids)))
    ).all():
        by_asset[lease.asset_id].append(lease)
    today = local_today()
    return {
        asset_id: expected_monthly_rents(leases, today) for asset_id, leases in by_asset.items()
    }


async def _sync_management_fees(session: AsyncSession, asset_id: int) -> None:
    """Realign rate-based fees and their budget series with the leases of a property."""
    await session.flush()
    charges = (
        await session.scalars(
            select(RentalCharge).where(
                RentalCharge.asset_id == asset_id, RentalCharge.fee_rate.is_not(None)
            )
        )
    ).all()
    if not charges:
        return
    rents = (await _expected_rents_by_asset(session, [asset_id])).get(asset_id, ZERO)
    for charge in charges:
        charge.amount = charge_expected_amount(charge, rents)
        if charge.recurring_series_id is None:
            continue
        series = await session.get(RecurringSeries, charge.recurring_series_id)
        if (
            series is not None
            and series.status == "active"
            and money(series.amount) != ZERO - charge.amount
        ):
            series.amount = ZERO - charge.amount
            series.amount_updated_at = utc_now()


async def _normalize_fee(session: AsyncSession, charge: RentalCharge) -> None:
    """Validate the fixed or rate-based mode and compute the amount of the latter."""
    if charge.fee_rate is None:
        charge.fee_vat_rate = None
        return
    if charge.kind != "management":
        raise HTTPException(
            status_code=422, detail="Seuls les honoraires de gestion acceptent un taux"
        )
    if charge.frequency != "monthly":
        raise HTTPException(
            status_code=422, detail="Des honoraires en pourcentage sont mensuels"
        )
    if charge.fee_vat_rate is None:
        charge.fee_vat_rate = DEFAULT_VAT_RATE
    rents = await _expected_rents_by_asset(session, [charge.asset_id])
    charge.amount = charge_expected_amount(charge, rents.get(charge.asset_id, ZERO))


def _charge_read(
    charge: RentalCharge,
    asset_name: str,
    covered: set[str],
    today: date,
    monthly_rents: Decimal,
) -> RentalChargeRead:
    return RentalChargeRead(
        id=charge.id,
        asset_id=charge.asset_id,
        asset_name=asset_name,
        kind=charge.kind,
        label=charge.label,
        provider=charge.provider,
        amount=charge_expected_amount(charge, monthly_rents),
        fee_rate=charge.fee_rate,
        fee_vat_rate=charge.fee_vat_rate,
        frequency=charge.frequency,
        start_date=charge.start_date,
        end_date=charge.end_date,
        statement_expected=charge.statement_expected,
        recurring_series_id=charge.recurring_series_id,
        notes=charge.notes,
        active=charge_is_active(charge, today),
        annual_amount=charge_annual_amount(charge, monthly_rents),
        missing_statement_periods=missing_statement_periods(charge, covered, today),
    )


async def _charge_response(session: AsyncSession, charge: RentalCharge) -> RentalChargeRead:
    asset = await session.get(RealEstateAsset, charge.asset_id)
    covered = await _statement_periods_by_charge(session, [charge.id])
    rents = await _expected_rents_by_asset(session, [charge.asset_id])
    return _charge_read(
        charge,
        asset.name if asset else "",
        covered.get(charge.id, set()),
        local_today(),
        rents.get(charge.asset_id, ZERO),
    )


async def _create_charge_series(
    session: AsyncSession, charge: RentalCharge, account_id: int, profile_id: int
) -> RecurringSeries:
    asset = await session.get(RealEstateAsset, charge.asset_id)
    today = local_today()
    step = FREQUENCY_MONTHS[charge.frequency]
    return await _new_series(
        session,
        account_id=account_id,
        profile_id=profile_id,
        label=f"{charge.label} · {asset.name if asset else 'Bien'}",
        amount=ZERO - Decimal(charge.amount),
        frequency=charge.frequency,
        next_due=_next_occurrence(charge.start_date, step, today),
        recurring_type=CHARGE_RECURRING_TYPES.get(charge.kind, "rental_charge"),
        ended=charge.end_date is not None and charge.end_date < today,
    )


@router.get("/charges", response_model=list[RentalChargeRead])
async def list_charges(
    asset_id: int | None = None,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> list[RentalChargeRead]:
    visible = await _visible_asset_ids(session, profile.id)
    if asset_id is not None:
        visible &= {asset_id}
    rows = (
        await session.execute(
            select(RentalCharge, RealEstateAsset.name)
            .join(RealEstateAsset, RealEstateAsset.id == RentalCharge.asset_id)
            .where(RentalCharge.asset_id.in_(visible))
            .order_by(RealEstateAsset.name, RentalCharge.label, RentalCharge.id)
        )
    ).all()
    covered = await _statement_periods_by_charge(session, [charge.id for charge, _ in rows])
    rents = await _expected_rents_by_asset(session, {charge.asset_id for charge, _ in rows})
    today = local_today()
    return [
        _charge_read(
            charge, name, covered.get(charge.id, set()), today, rents.get(charge.asset_id, ZERO)
        )
        for charge, name in rows
    ]


@router.post("/charges", response_model=RentalChargeRead, status_code=201)
async def create_charge(
    payload: RentalChargeCreate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalChargeRead:
    await _require_asset(session, payload.asset_id, profile.id)
    if payload.recurring_series_id is not None:
        await _require_visible_series(session, payload.recurring_series_id, profile.id)
    charge = RentalCharge(**payload.model_dump(exclude={"recurring_account_id"}))
    await _normalize_fee(session, charge)
    session.add(charge)
    await session.flush()
    if payload.recurring_account_id is not None:
        series = await _create_charge_series(
            session, charge, payload.recurring_account_id, profile.id
        )
        charge.recurring_series_id = series.id
    await session.commit()
    await session.refresh(charge)
    return await _charge_response(session, charge)


@router.patch("/charges/{charge_id}", response_model=RentalChargeRead)
async def update_charge(
    charge_id: int,
    payload: RentalChargeUpdate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalChargeRead:
    charge = await _require_charge(session, charge_id, profile.id)
    data = payload.model_dump(exclude_unset=True)
    account_id = data.pop("recurring_account_id", None)
    if data.get("recurring_series_id") is not None:
        await _require_visible_series(session, data["recurring_series_id"], profile.id)
    previous = (Decimal(charge.amount), charge.frequency)
    for field, value in data.items():
        if field in {"kind", "label", "amount", "frequency", "start_date",
                     "statement_expected"} and value is None:
            raise HTTPException(status_code=422, detail=f"Le champ {field} est requis")
        setattr(charge, field, value)
    if charge.end_date is not None and charge.end_date < charge.start_date:
        raise HTTPException(status_code=422, detail="La fin de la charge doit suivre son debut")
    await _normalize_fee(session, charge)

    if account_id is not None and charge.recurring_series_id is None:
        series = await _create_charge_series(session, charge, account_id, profile.id)
        charge.recurring_series_id = series.id
    elif charge.recurring_series_id is not None:
        series = await session.get(RecurringSeries, charge.recurring_series_id)
        if series is not None:
            if (Decimal(charge.amount), charge.frequency) != previous:
                series.amount = ZERO - money(charge.amount)
                series.frequency = charge.frequency
                series.amount_updated_at = utc_now()
            if (
                charge.end_date is not None
                and charge.end_date < local_today()
                and series.status == "active"
            ):
                series.status = "ended"
    await session.commit()
    await session.refresh(charge)
    return await _charge_response(session, charge)


@router.delete("/charges/{charge_id}", status_code=204)
async def delete_charge(
    charge_id: int,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    charge = await _require_charge(session, charge_id, profile.id)
    await session.delete(charge)
    await session.commit()


# --------------------------------------------------------------------------- #
# Charge statements (decomptes)
# --------------------------------------------------------------------------- #
def _statement_read(statement: RentalChargeStatement, count: int) -> RentalChargeStatementRead:
    return RentalChargeStatementRead(
        id=statement.id,
        asset_id=statement.asset_id,
        charge_id=statement.charge_id,
        period=statement.period,
        amount=money(statement.amount),
        recoverable_amount=money(statement.recoverable_amount),
        notes=statement.notes,
        attachment_count=count,
    )


async def _validate_statement_charge(
    session: AsyncSession, charge_id: int | None, asset_id: int, profile_id: int
) -> None:
    if charge_id is None:
        return
    charge = await _require_charge(session, charge_id, profile_id)
    if charge.asset_id != asset_id:
        raise HTTPException(status_code=422, detail="La charge appartient a un autre bien")


@router.get("/statements", response_model=list[RentalChargeStatementRead])
async def list_statements(
    asset_id: int | None = None,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> list[RentalChargeStatementRead]:
    visible = await _visible_asset_ids(session, profile.id)
    if asset_id is not None:
        visible &= {asset_id}
    statements = (
        await session.scalars(
            select(RentalChargeStatement)
            .where(RentalChargeStatement.asset_id.in_(visible))
            .order_by(RentalChargeStatement.period.desc(), RentalChargeStatement.id.desc())
        )
    ).all()
    counts = await _attachment_counts(
        session,
        RentalChargeStatementAttachment.statement_id,
        [statement.id for statement in statements],
    )
    return [_statement_read(statement, counts.get(statement.id, 0)) for statement in statements]


@router.post("/statements", response_model=RentalChargeStatementRead, status_code=201)
async def create_statement(
    payload: RentalChargeStatementCreate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalChargeStatementRead:
    await _require_asset(session, payload.asset_id, profile.id)
    await _validate_statement_charge(session, payload.charge_id, payload.asset_id, profile.id)
    statement = RentalChargeStatement(**payload.model_dump())
    session.add(statement)
    await session.commit()
    await session.refresh(statement)
    return _statement_read(statement, 0)


@router.patch("/statements/{statement_id}", response_model=RentalChargeStatementRead)
async def update_statement(
    statement_id: int,
    payload: RentalChargeStatementUpdate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalChargeStatementRead:
    statement = await _require_statement(session, statement_id, profile.id)
    data = payload.model_dump(exclude_unset=True)
    if "charge_id" in data:
        await _validate_statement_charge(
            session, data["charge_id"], statement.asset_id, profile.id
        )
    for field, value in data.items():
        if field in {"period", "amount", "recoverable_amount"} and value is None:
            raise HTTPException(status_code=422, detail=f"Le champ {field} est requis")
        setattr(statement, field, value)
    await session.commit()
    await session.refresh(statement)
    counts = await _attachment_counts(
        session, RentalChargeStatementAttachment.statement_id, [statement.id]
    )
    return _statement_read(statement, counts.get(statement.id, 0))


@router.delete("/statements/{statement_id}", status_code=204)
async def delete_statement(
    statement_id: int,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    statement = await _require_statement(session, statement_id, profile.id)
    paths = (
        await session.scalars(
            select(RentalChargeStatementAttachment.stored_path).where(
                RentalChargeStatementAttachment.statement_id == statement.id
            )
        )
    ).all()
    await session.delete(statement)
    await session.commit()
    for path in paths:
        remove_attachment(path)


# --------------------------------------------------------------------------- #
# Exceptional expenses
# --------------------------------------------------------------------------- #
def _expense_read(expense: RentalExpense, count: int = 0) -> RentalExpenseRead:
    return RentalExpenseRead(
        id=expense.id,
        asset_id=expense.asset_id,
        spent_on=expense.spent_on,
        kind=expense.kind,
        label=expense.label,
        amount=money(expense.amount),
        notes=expense.notes,
        attachment_count=count,
    )


@router.get("/expenses", response_model=list[RentalExpenseRead])
async def list_expenses(
    asset_id: int | None = None,
    year: int | None = Query(default=None, ge=1900, le=2200),
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> list[RentalExpenseRead]:
    visible = await _visible_asset_ids(session, profile.id)
    if asset_id is not None:
        visible &= {asset_id}
    statement = select(RentalExpense).where(RentalExpense.asset_id.in_(visible))
    if year is not None:
        statement = statement.where(
            RentalExpense.spent_on >= date(year, 1, 1),
            RentalExpense.spent_on <= date(year, 12, 31),
        )
    expenses = (
        await session.scalars(
            statement.order_by(RentalExpense.spent_on.desc(), RentalExpense.id.desc())
        )
    ).all()
    counts = await _attachment_counts(
        session, RentalExpenseAttachment.expense_id, [expense.id for expense in expenses]
    )
    return [_expense_read(expense, counts.get(expense.id, 0)) for expense in expenses]


@router.post("/expenses", response_model=RentalExpenseRead, status_code=201)
async def create_expense(
    payload: RentalExpenseCreate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalExpenseRead:
    await _require_asset(session, payload.asset_id, profile.id)
    expense = RentalExpense(**payload.model_dump())
    session.add(expense)
    await session.commit()
    await session.refresh(expense)
    return _expense_read(expense)


@router.patch("/expenses/{expense_id}", response_model=RentalExpenseRead)
async def update_expense(
    expense_id: int,
    payload: RentalExpenseUpdate,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalExpenseRead:
    expense = await _require_expense(session, expense_id, profile.id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        if field != "notes" and value is None:
            raise HTTPException(status_code=422, detail=f"Le champ {field} est requis")
        setattr(expense, field, value)
    await session.commit()
    await session.refresh(expense)
    counts = await _attachment_counts(session, RentalExpenseAttachment.expense_id, [expense.id])
    return _expense_read(expense, counts.get(expense.id, 0))


@router.delete("/expenses/{expense_id}", status_code=204)
async def delete_expense(
    expense_id: int,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    expense = await _require_expense(session, expense_id, profile.id)
    paths = (
        await session.scalars(
            select(RentalExpenseAttachment.stored_path).where(
                RentalExpenseAttachment.expense_id == expense.id
            )
        )
    ).all()
    await session.delete(expense)
    await session.commit()
    for path in paths:
        remove_attachment(path)


# --------------------------------------------------------------------------- #
# Attachments (bail, decomptes, factures)
# --------------------------------------------------------------------------- #
def _register_attachment_routes(
    path: str,
    attachment_model: Any,
    owner_field: str,
    require_owner: Callable[[AsyncSession, int, int], Awaitable[Any]],
) -> None:
    owner_column = getattr(attachment_model, owner_field)

    async def _require_attachment(
        session: AsyncSession, owner_id: int, attachment_id: int, profile_id: int
    ) -> Any:
        await require_owner(session, owner_id, profile_id)
        attachment = await session.get(attachment_model, attachment_id)
        if attachment is None or getattr(attachment, owner_field) != owner_id:
            raise HTTPException(status_code=404, detail="Piece jointe introuvable")
        return attachment

    @router.get(
        f"/{path}/{{owner_id}}/attachments",
        response_model=list[RentalAttachmentRead],
        name=f"list_{path}_attachments",
    )
    async def list_attachments(
        owner_id: int,
        profile: HouseholdMember = Depends(require_active_profile),
        session: AsyncSession = Depends(get_session),
    ) -> list[Any]:
        await require_owner(session, owner_id, profile.id)
        return list(
            (
                await session.scalars(
                    select(attachment_model)
                    .where(owner_column == owner_id)
                    .order_by(attachment_model.created_at.desc(), attachment_model.id.desc())
                )
            ).all()
        )

    @router.post(
        f"/{path}/{{owner_id}}/attachments",
        response_model=RentalAttachmentRead,
        status_code=201,
        name=f"upload_{path}_attachment",
    )
    async def upload_attachment(
        owner_id: int,
        file: UploadFile = File(...),
        profile: HouseholdMember = Depends(require_active_profile),
        session: AsyncSession = Depends(get_session),
    ) -> Any:
        await require_owner(session, owner_id, profile.id)
        original_name, stored_path, size = await store_attachment(file)
        attachment = attachment_model(
            original_name=original_name,
            stored_path=stored_path,
            content_type=file.content_type,
            size=size,
            **{owner_field: owner_id},
        )
        session.add(attachment)
        await session.commit()
        await session.refresh(attachment)
        return attachment

    @router.get(
        f"/{path}/{{owner_id}}/attachments/{{attachment_id}}/download",
        name=f"download_{path}_attachment",
    )
    async def download_attachment(
        owner_id: int,
        attachment_id: int,
        profile: HouseholdMember = Depends(require_active_profile),
        session: AsyncSession = Depends(get_session),
    ) -> FileResponse:
        attachment = await _require_attachment(session, owner_id, attachment_id, profile.id)
        file_path = attachment_path(attachment.stored_path)
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Fichier introuvable")
        return FileResponse(
            path=file_path,
            filename=attachment.original_name,
            media_type=attachment.content_type or "application/octet-stream",
        )

    @router.delete(
        f"/{path}/{{owner_id}}/attachments/{{attachment_id}}",
        status_code=204,
        name=f"delete_{path}_attachment",
    )
    async def delete_attachment(
        owner_id: int,
        attachment_id: int,
        profile: HouseholdMember = Depends(require_active_profile),
        session: AsyncSession = Depends(get_session),
    ) -> None:
        attachment = await _require_attachment(session, owner_id, attachment_id, profile.id)
        stored_path = attachment.stored_path
        await session.delete(attachment)
        await session.commit()
        remove_attachment(stored_path)


# Documents live on received rents (quittances), charge statements and expenses (factures).
_register_attachment_routes("payments", RentalPaymentAttachment, "payment_id", _require_payment)
_register_attachment_routes(
    "statements", RentalChargeStatementAttachment, "statement_id", _require_statement
)
_register_attachment_routes("expenses", RentalExpenseAttachment, "expense_id", _require_expense)


async def rental_attachment_paths_for_asset(session: AsyncSession, asset_id: int) -> list[str]:
    """Stored files the database cascade will orphan when an asset is deleted."""
    paths: list[str] = []
    paths.extend(
        (
            await session.scalars(
                select(RentalPaymentAttachment.stored_path)
                .join(RentalPayment, RentalPayment.id == RentalPaymentAttachment.payment_id)
                .join(RentalLease, RentalLease.id == RentalPayment.lease_id)
                .where(RentalLease.asset_id == asset_id)
            )
        ).all()
    )
    paths.extend(
        (
            await session.scalars(
                select(RentalChargeStatementAttachment.stored_path)
                .join(
                    RentalChargeStatement,
                    RentalChargeStatement.id == RentalChargeStatementAttachment.statement_id,
                )
                .where(RentalChargeStatement.asset_id == asset_id)
            )
        ).all()
    )
    paths.extend(
        (
            await session.scalars(
                select(RentalExpenseAttachment.stored_path)
                .join(RentalExpense, RentalExpense.id == RentalExpenseAttachment.expense_id)
                .where(RentalExpense.asset_id == asset_id)
            )
        ).all()
    )
    return paths


# --------------------------------------------------------------------------- #
# Summary
# --------------------------------------------------------------------------- #
def _percent(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= ZERO:
        return None
    return money(numerator / denominator * HUNDRED)


@router.get("/summary", response_model=RentalSummary)
async def get_summary(
    year: int | None = Query(default=None, ge=1900, le=2200),
    asset_id: int | None = None,
    profile: HouseholdMember = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> RentalSummary:
    today = local_today()
    target_year = year or today.year
    year_start, year_end = date(target_year, 1, 1), date(target_year, 12, 31)
    year_periods = [f"{target_year:04d}-{month:02d}" for month in range(1, 13)]
    elapsed_end = min(year_end, today)

    visible = await _visible_asset_ids(session, profile.id)
    if asset_id is not None:
        # Totals, months and yields then describe this property alone.
        await _require_asset(session, asset_id, profile.id)
        visible = {asset_id}
    assets = (
        await session.scalars(
            select(RealEstateAsset)
            .where(RealEstateAsset.id.in_(visible))
            .order_by(RealEstateAsset.name)
        )
    ).all()
    leases = (
        await session.scalars(select(RentalLease).where(RentalLease.asset_id.in_(visible)))
    ).all()
    charges = (
        await session.scalars(select(RentalCharge).where(RentalCharge.asset_id.in_(visible)))
    ).all()
    statements = (
        await session.scalars(
            select(RentalChargeStatement).where(RentalChargeStatement.asset_id.in_(visible))
        )
    ).all()
    expenses = (
        await session.scalars(
            select(RentalExpense).where(
                RentalExpense.asset_id.in_(visible),
                RentalExpense.spent_on >= year_start,
                RentalExpense.spent_on <= year_end,
            )
        )
    ).all()
    lease_ids = [lease.id for lease in leases]
    payments = (
        (
            await session.scalars(
                select(RentalPayment).where(
                    RentalPayment.lease_id.in_(lease_ids),
                    RentalPayment.period.in_(year_periods),
                )
            )
        ).all()
        if lease_ids
        else []
    )
    payment_by_key = {(payment.lease_id, payment.period): payment for payment in payments}
    statement_by_key = {
        (statement.charge_id, statement.period): statement
        for statement in statements
        if statement.charge_id is not None
    }
    covered_by_charge: dict[int, set[str]] = defaultdict(set)
    for statement in statements:
        if statement.charge_id is not None:
            covered_by_charge[statement.charge_id].add(statement.period)

    def empty_month() -> dict[str, Decimal]:
        return {"rent_due": ZERO, "rent_received": ZERO, "charges": ZERO, "exceptional": ZERO}

    months: dict[str, dict[str, Decimal]] = {period: empty_month() for period in year_periods}
    properties: list[RentalPropertySummary] = []
    for asset in assets:
        asset_leases = [lease for lease in leases if lease.asset_id == asset.id]
        asset_charges = [charge for charge in charges if charge.asset_id == asset.id]
        asset_expenses = [expense for expense in expenses if expense.asset_id == asset.id]
        asset_loose_statements = [
            statement
            for statement in statements
            if statement.asset_id == asset.id
            and statement.charge_id is None
            and statement.period in months
        ]
        if (
            asset.property_type not in RENTAL_PROPERTY_TYPES
            and not asset_leases
            and not asset_charges
            and not asset_expenses
        ):
            continue

        due_to_date = received = ZERO
        occupied: set[str] = set()
        received_by_period: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for lease in asset_leases:
            for period in lease_periods(lease, year_start, year_end):
                payment = payment_by_key.get((lease.id, period))
                amount_due = lease_monthly_total(lease)
                amount_received = money(payment.amount_received) if payment else ZERO
                months[period]["rent_due"] += amount_due
                months[period]["rent_received"] += amount_received
                received += amount_received
                received_by_period[period] += amount_received
                if lease_due_date(lease, period) <= today:
                    due_to_date += amount_due
                if period_start(period) <= elapsed_end:
                    occupied.add(period)

        charges_total = ZERO
        missing_count = 0
        for charge in asset_charges:
            # A rate applies to the rents of the month, even when received in advance.
            last_day = elapsed_end if charge.fee_rate is None else year_end
            for period in charge_periods(charge, year_start, last_day):
                statement = statement_by_key.get((charge.id, period))
                if statement is not None:
                    cost = money(statement.amount)
                elif charge.fee_rate is not None:
                    cost = management_fee(charge, received_by_period[period])
                else:
                    cost = money(charge.amount)
                months[period]["charges"] += cost
                charges_total += cost
            missing_count += len(
                missing_statement_periods(charge, covered_by_charge.get(charge.id, set()), today)
            )
        for statement in asset_loose_statements:
            months[statement.period]["charges"] += money(statement.amount)
            charges_total += money(statement.amount)

        exceptional = ZERO
        for expense in asset_expenses:
            months[period_of(expense.spent_on)]["exceptional"] += money(expense.amount)
            exceptional += money(expense.amount)

        active_leases = [lease for lease in asset_leases if lease_is_active(lease, today)]
        monthly_rent = money(sum((Decimal(lease.rent_amount) for lease in active_leases), ZERO))
        monthly_total = money(sum((lease_monthly_total(lease) for lease in active_leases), ZERO))
        expected_rents = expected_monthly_rents(asset_leases, today)
        annual_charges = money(
            sum(
                (
                    charge_annual_amount(c, expected_rents)
                    for c in asset_charges
                    if charge_is_active(c, today)
                ),
                ZERO,
            )
        )
        purchase_price = money(asset.purchase_price)
        elapsed_months = (
            0 if year_start > today else (elapsed_end.month if elapsed_end.year == target_year else 12)
        )
        properties.append(
            RentalPropertySummary(
                asset_id=asset.id,
                asset_name=asset.name,
                property_type=asset.property_type,
                purchase_price=purchase_price,
                active_lease_count=len(active_leases),
                monthly_rent=monthly_rent,
                rent_due_to_date=money(due_to_date),
                rent_received=money(received),
                charges=money(charges_total),
                exceptional_expenses=money(exceptional),
                net_income=money(received - charges_total - exceptional),
                gross_yield=_percent(monthly_rent * 12, purchase_price),
                net_yield=_percent(monthly_total * 12 - annual_charges, purchase_price),
                occupancy_rate=(
                    money(Decimal(len(occupied)) / Decimal(elapsed_months) * HUNDRED)
                    if elapsed_months
                    else ZERO
                ),
                missing_statement_count=missing_count,
            )
        )

    def total(field: str) -> Decimal:
        return money(sum((getattr(item, field) for item in properties), ZERO))

    return RentalSummary(
        year=target_year,
        properties=properties,
        rent_due_to_date=total("rent_due_to_date"),
        rent_received=total("rent_received"),
        charges=total("charges"),
        exceptional_expenses=total("exceptional_expenses"),
        net_income=total("net_income"),
        months=[
            RentalMonthPoint(
                period=period,
                rent_due=money(values["rent_due"]),
                rent_received=money(values["rent_received"]),
                charges=money(values["charges"]),
                exceptional_expenses=money(values["exceptional"]),
                net=money(values["rent_received"] - values["charges"] - values["exceptional"]),
            )
            for period, values in months.items()
        ],
    )
