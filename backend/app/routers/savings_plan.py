"""Private savings plan: steps, decision journal and return of followed accounts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..account_access import (
    account_share,
    require_holding_account,
    visible_account_ids,
)
from ..common import local_today, money
from ..db import get_session
from ..models import (
    Account,
    Holding,
    HoldingOperation,
    Profile,
    SavingsPlanAccount,
    SavingsPlanDecision,
    SavingsPlanStep,
)
from ..profile_session import require_active_profile
from ..schemas import (
    SavingsPlanAccountCreate,
    SavingsPlanAccountRead,
    SavingsPlanAccountUpdate,
    SavingsPlanDecisionCreate,
    SavingsPlanDecisionRead,
    SavingsPlanDecisionUpdate,
    SavingsPlanPerformance,
    SavingsPlanStepCreate,
    SavingsPlanStepRead,
    SavingsPlanStepUpdate,
)

router = APIRouter(prefix="/savings-plan", tags=["savings-plan"])

ZERO = Decimal("0")
HUNDRED = Decimal("100")
DAYS_PER_YEAR = Decimal("365")


async def _require_owned[Owned: (SavingsPlanStep, SavingsPlanDecision, SavingsPlanAccount)](
    session: AsyncSession, model: type[Owned], item_id: int, profile_id: int, detail: str
) -> Owned:
    item = await session.get(model, item_id)
    if item is None or item.profile_id != profile_id:
        raise HTTPException(status_code=404, detail=detail)
    return item


# --------------------------------------------------------------------------- #
# Steps
# --------------------------------------------------------------------------- #
def _sync_completion(step: SavingsPlanStep) -> None:
    """Date a step when it is first completed and clear it when reopened."""
    if step.status != "done":
        step.completed_on = None
    elif step.completed_on is None:
        step.completed_on = local_today()


@router.get("/steps", response_model=list[SavingsPlanStepRead])
async def list_steps(
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> Sequence[SavingsPlanStep]:
    return (
        await session.scalars(
            select(SavingsPlanStep)
            .where(SavingsPlanStep.profile_id == profile.id)
            .order_by(
                SavingsPlanStep.status == "done",
                SavingsPlanStep.due_date.is_(None),
                SavingsPlanStep.due_date,
                SavingsPlanStep.id,
            )
        )
    ).all()


@router.post("/steps", response_model=SavingsPlanStepRead, status_code=201)
async def create_step(
    payload: SavingsPlanStepCreate,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> SavingsPlanStep:
    step = SavingsPlanStep(profile_id=profile.id, **payload.model_dump())
    _sync_completion(step)
    session.add(step)
    await session.commit()
    await session.refresh(step)
    return step


@router.patch("/steps/{step_id}", response_model=SavingsPlanStepRead)
async def update_step(
    step_id: int,
    payload: SavingsPlanStepUpdate,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> SavingsPlanStep:
    step = await _require_owned(session, SavingsPlanStep, step_id, profile.id, "Etape introuvable")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(step, field, value)
    _sync_completion(step)
    await session.commit()
    await session.refresh(step)
    return step


@router.delete("/steps/{step_id}", status_code=204)
async def delete_step(
    step_id: int,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    step = await _require_owned(session, SavingsPlanStep, step_id, profile.id, "Etape introuvable")
    await session.delete(step)
    await session.commit()


# --------------------------------------------------------------------------- #
# Decision journal
# --------------------------------------------------------------------------- #
@router.get("/decisions", response_model=list[SavingsPlanDecisionRead])
async def list_decisions(
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> Sequence[SavingsPlanDecision]:
    return (
        await session.scalars(
            select(SavingsPlanDecision)
            .where(SavingsPlanDecision.profile_id == profile.id)
            .order_by(SavingsPlanDecision.decided_on.desc(), SavingsPlanDecision.id.desc())
        )
    ).all()


@router.post("/decisions", response_model=SavingsPlanDecisionRead, status_code=201)
async def create_decision(
    payload: SavingsPlanDecisionCreate,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> SavingsPlanDecision:
    decision = SavingsPlanDecision(profile_id=profile.id, **payload.model_dump())
    session.add(decision)
    await session.commit()
    await session.refresh(decision)
    return decision


@router.patch("/decisions/{decision_id}", response_model=SavingsPlanDecisionRead)
async def update_decision(
    decision_id: int,
    payload: SavingsPlanDecisionUpdate,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> SavingsPlanDecision:
    decision = await _require_owned(
        session, SavingsPlanDecision, decision_id, profile.id, "Decision introuvable"
    )
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(decision, field, value)
    await session.commit()
    await session.refresh(decision)
    return decision


@router.delete("/decisions/{decision_id}", status_code=204)
async def delete_decision(
    decision_id: int,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    decision = await _require_owned(
        session, SavingsPlanDecision, decision_id, profile.id, "Decision introuvable"
    )
    await session.delete(decision)
    await session.commit()


# --------------------------------------------------------------------------- #
# Return of followed accounts
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AccountReturn:
    """Return since the start date, for the whole account."""

    current_value: Decimal
    net_invested: Decimal
    # Capital weighted by its time in the account (Modified Dietz denominator).
    average_capital: Decimal
    reference_gain: Decimal


def _compound_interest(amount: Decimal, annual_rate: Decimal, days: int) -> Decimal:
    growth = (1 + annual_rate / HUNDRED) ** (Decimal(days) / DAYS_PER_YEAR)
    return amount * (growth - 1)


def compute_account_return(
    *,
    current_value: Decimal,
    start_value: Decimal,
    started_on: date,
    today: date,
    reference_rate: Decimal,
    flows: Sequence[tuple[date, Decimal]],
) -> AccountReturn:
    """Separate money added from money earned.

    ``flows`` are net purchases (positive) or sales (negative). Those dated
    before ``started_on`` already belong to ``start_value``, which is the value
    before that day's operations.
    """
    total_days = max(0, (today - started_on).days)
    net_invested = ZERO
    average_capital = start_value
    reference_gain = _compound_interest(start_value, reference_rate, total_days)
    for occurred_on, amount in flows:
        if occurred_on < started_on:
            continue
        invested_days = max(0, (today - occurred_on).days)
        net_invested += amount
        # On the first day nothing has had time to accrue: money added counts in full.
        average_capital += amount * invested_days / total_days if total_days else amount
        reference_gain += _compound_interest(amount, reference_rate, invested_days)
    return AccountReturn(
        current_value=current_value,
        net_invested=net_invested,
        average_capital=average_capital,
        reference_gain=reference_gain,
    )


def _return_rate(gain: Decimal, average_capital: Decimal) -> Decimal | None:
    return money(gain * HUNDRED / average_capital) if average_capital > 0 else None


async def _account_holdings(session: AsyncSession, account_id: int) -> Sequence[Holding]:
    return (
        await session.scalars(select(Holding).where(Holding.account_id == account_id))
    ).all()


async def _account_flows(
    session: AsyncSession, account_id: int
) -> list[tuple[date, Decimal]]:
    """Net purchases (positive) and sales (negative) of the whole account."""
    operations = await session.scalars(
        select(HoldingOperation).join(Holding).where(Holding.account_id == account_id)
    )
    return [
        (
            operation.occurred_on,
            money(Decimal(operation.quantity) * Decimal(operation.unit_price))
            * (1 if operation.operation_type == "buy" else -1),
        )
        for operation in operations
    ]


def _holdings_value(holdings: Sequence[Holding]) -> Decimal:
    # Same rounding as the holdings API, which rounds each position.
    return sum(
        (money(Decimal(item.quantity) * Decimal(item.current_price)) for item in holdings), ZERO
    )


def _ensure_not_future(started_on: date) -> None:
    if started_on > local_today():
        raise HTTPException(status_code=422, detail="La date de depart ne peut pas etre future")


async def _account_read(
    session: AsyncSession, tracked: SavingsPlanAccount, profile_id: int
) -> tuple[SavingsPlanAccountRead, Decimal]:
    """Return the profile's figures and its share of the average capital."""
    account = await session.get_one(Account, tracked.account_id)
    holdings = await _account_holdings(session, account.id)
    result = compute_account_return(
        current_value=_holdings_value(holdings),
        start_value=Decimal(tracked.start_value),
        started_on=tracked.started_on,
        today=local_today(),
        reference_rate=Decimal(tracked.reference_rate),
        flows=await _account_flows(session, account.id),
    )

    async def share(amount: Decimal) -> Decimal:
        return await account_share(session, account.id, profile_id, amount)

    start_value = await share(Decimal(tracked.start_value))
    net_invested = await share(result.net_invested)
    current_value = await share(result.current_value)
    average_capital = await share(result.average_capital)
    gain = money(current_value - start_value - net_invested)
    price_dates = [
        item.price_updated_at.date()
        for item in holdings
        if Decimal(item.quantity) > 0 and item.price_updated_at is not None
    ]
    return (
        SavingsPlanAccountRead(
            id=tracked.id,
            account_id=account.id,
            account_name=account.name,
            started_on=tracked.started_on,
            account_start_value=money(tracked.start_value),
            reference_rate=Decimal(tracked.reference_rate),
            start_value=start_value,
            net_invested=net_invested,
            current_value=current_value,
            gain=gain,
            return_rate=_return_rate(gain, average_capital),
            reference_gain=await share(result.reference_gain),
            prices_updated_on=min(price_dates, default=None),
        ),
        average_capital,
    )


@router.get("/performance", response_model=SavingsPlanPerformance)
async def read_performance(
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> SavingsPlanPerformance:
    visible_accounts = await visible_account_ids(session, profile.id)
    tracked_accounts = (
        await session.scalars(
            select(SavingsPlanAccount)
            .join(Account, Account.id == SavingsPlanAccount.account_id)
            .where(
                SavingsPlanAccount.profile_id == profile.id,
                # Ownership can be withdrawn after an account was followed.
                SavingsPlanAccount.account_id.in_(visible_accounts),
            )
            .order_by(Account.name, SavingsPlanAccount.id)
        )
    ).all()
    rows = [await _account_read(session, tracked, profile.id) for tracked in tracked_accounts]
    accounts = [row for row, _ in rows]
    gain = sum((row.gain for row in accounts), ZERO)
    return SavingsPlanPerformance(
        accounts=accounts,
        start_value=money(sum((row.start_value for row in accounts), ZERO)),
        net_invested=money(sum((row.net_invested for row in accounts), ZERO)),
        current_value=money(sum((row.current_value for row in accounts), ZERO)),
        gain=money(gain),
        return_rate=_return_rate(gain, sum((capital for _, capital in rows), ZERO)),
        reference_gain=money(sum((row.reference_gain for row in accounts), ZERO)),
    )


@router.post("/accounts", response_model=SavingsPlanAccountRead, status_code=201)
async def follow_account(
    payload: SavingsPlanAccountCreate,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> SavingsPlanAccountRead:
    account = await require_holding_account(session, payload.account_id, profile_id=profile.id)
    _ensure_not_future(payload.started_on)
    holdings = await _account_holdings(session, account.id)
    if not holdings:
        raise HTTPException(
            status_code=422,
            detail="Ce compte ne contient aucun actif : sa rentabilite ne peut pas etre calculee",
        )
    if await session.scalar(
        select(SavingsPlanAccount.id).where(
            SavingsPlanAccount.profile_id == profile.id,
            SavingsPlanAccount.account_id == account.id,
        )
    ):
        raise HTTPException(status_code=409, detail="Ce compte est deja suivi")
    start_value = payload.start_value
    if start_value is None:
        if payload.started_on != local_today():
            raise HTTPException(
                status_code=422,
                detail="Indiquez la valeur de depart pour une date passee",
            )
        # Today's operations are counted as flows: take them out of the start value.
        flows = await _account_flows(session, account.id)
        flows_today = sum((amount for day, amount in flows if day >= payload.started_on), ZERO)
        start_value = max(ZERO, _holdings_value(holdings) - flows_today)
    tracked = SavingsPlanAccount(
        profile_id=profile.id,
        account_id=account.id,
        started_on=payload.started_on,
        start_value=money(start_value),
        reference_rate=payload.reference_rate,
    )
    session.add(tracked)
    await session.commit()
    await session.refresh(tracked)
    return (await _account_read(session, tracked, profile.id))[0]


async def _require_followed(
    session: AsyncSession, tracked_id: int, profile_id: int
) -> SavingsPlanAccount:
    tracked = await _require_owned(
        session, SavingsPlanAccount, tracked_id, profile_id, "Compte suivi introuvable"
    )
    await require_holding_account(session, tracked.account_id, profile_id=profile_id)
    return tracked


@router.patch("/accounts/{tracked_id}", response_model=SavingsPlanAccountRead)
async def update_followed_account(
    tracked_id: int,
    payload: SavingsPlanAccountUpdate,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> SavingsPlanAccountRead:
    tracked = await _require_followed(session, tracked_id, profile.id)
    if payload.started_on is not None:
        _ensure_not_future(payload.started_on)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(tracked, field, value)
    await session.commit()
    await session.refresh(tracked)
    return (await _account_read(session, tracked, profile.id))[0]


@router.delete("/accounts/{tracked_id}", status_code=204)
async def unfollow_account(
    tracked_id: int,
    profile: Profile = Depends(require_active_profile),
    session: AsyncSession = Depends(get_session),
) -> None:
    tracked = await _require_owned(
        session, SavingsPlanAccount, tracked_id, profile.id, "Compte suivi introuvable"
    )
    await session.delete(tracked)
    await session.commit()
