"""The credit calculations: single date interest, weekly total grace and French schedule.

Every amount is rounded to cents as soon as it is produced, so what is stored is what is charged.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from app.shared.domain.errors import BusinessError
from app.shared.domain.finance import INSTALLMENT_PERIOD_DAYS, te7d, tep
from app.shared.domain.value_objects import Money, Rate

CENT = Decimal("0.01")


@dataclass(frozen=True)
class ScheduleRow:
    number: int
    due_date: date
    opening_balance: Money
    interest: Money
    amortization: Money
    amount: Money
    closing_balance: Money


def interest_over(amount: Money, tea: Rate, days: int) -> Money:
    """Return the interest of an amount over a number of days, as in a single date purchase."""
    return Money(amount.amount * tep(tea, days))


def capitalize(amount: Money, tea: Rate, days: int) -> Money:
    """Return the debt after a total grace period (Sg): its interest is added to the amount."""
    return Money(amount.amount * (1 + tep(tea, days)))


@dataclass(frozen=True)
class GraceRow:
    """A week of total grace: nothing is paid and its interest is added to the balance.

    number counts the grace weeks; week is its place in the plan, counted from the purchase.
    """

    number: int
    week: int
    end_date: date
    opening_balance: Money
    interest: Money
    closing_balance: Money


def weekly_plan(
    amount: Money, tea: Rate, installments_count: int, grace_weeks: Collection[int], start: date
) -> tuple[list[GraceRow], list[ScheduleRow]]:
    """Return the grace weeks and the installments of a weekly plan, week k ending on start + 7k.

    The plan lasts installments_count plus the grace weeks, and any week but the last may be of
    grace: nothing is paid and its interest, rounded to cents, is added to the balance. Every
    other week pays the French installment of the course, worked out again from that week's
    opening balance over the installments still to pay (see french_installment), so after a
    grace week the installments go up.

    Raises TOO_MANY_INSTALLMENTS when a few cents are spread over so many installments that
    the debt is paid off before the last one, which would be of S/ 0.00.
    """
    grace = set(grace_weeks)
    rate = te7d(tea)
    balance = amount.amount
    grace_rows: list[GraceRow] = []
    rows: list[ScheduleRow] = []
    for week in range(1, installments_count + len(grace) + 1):
        due = start + timedelta(days=INSTALLMENT_PERIOD_DAYS * week)
        interest = cents(balance * rate)
        if week in grace:
            grace_rows.append(
                GraceRow(
                    number=len(grace_rows) + 1,
                    week=week,
                    end_date=due,
                    opening_balance=Money(balance),
                    interest=Money(interest),
                    closing_balance=Money(balance + interest),
                )
            )
            balance += interest
            continue
        left = installments_count - len(rows)
        if left == 1:
            if balance <= 0:
                raise BusinessError(
                    "TOO_MANY_INSTALLMENTS",
                    f"S/ {amount.amount} is paid off before {installments_count} installments:"
                    " choose fewer.",
                    field="installments_count",
                )
            amortization = balance
        else:
            amortization = french_installment(balance, rate, left) - interest
        rows.append(
            ScheduleRow(
                number=len(rows) + 1,
                due_date=due,
                opening_balance=Money(balance),
                interest=Money(interest),
                amortization=Money(amortization),
                amount=Money(interest + amortization),
                closing_balance=Money(balance - amortization),
            )
        )
        balance -= amortization
    return grace_rows, rows


def french_schedule(
    principal: Money, tea: Rate, count: int, first_period_start: date
) -> list[ScheduleRow]:
    """Return the weekly installments of a plan without grace, the k-th due 7k days after start."""
    return weekly_plan(principal, tea, count, (), first_period_start)[1]


def french_installment(balance: Decimal, rate: Decimal, left: int) -> Decimal:
    """Return the French installment of the course, R = SI · TEP(1+TEP)^m / ((1+TEP)^m − 1).

    SI is the opening balance of the week and m the installments still to pay, this one
    included, so it is worked out again every week, as when the conditions of the plan change.
    It is rounded to cents, so two installments may differ by a cent; the last one amortizes
    whatever is left. It is never under a cent while something is owed, so every installment
    pays off part of the debt.
    """
    growth = (1 + rate) ** left
    installment = cents(balance * rate * growth / (growth - 1)) if rate else cents(balance / left)
    return max(installment, cents(balance * rate) + CENT)


def cents(amount: Decimal) -> Decimal:
    """Round to cents like Money."""
    return amount.quantize(CENT, ROUND_HALF_UP)
