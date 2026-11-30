"""The credit calculations: single date interest, weekly total grace and French schedule.

Every amount is rounded to cents as soon as it is produced, so what is stored is what is charged.
"""

from collections.abc import Collection
from dataclasses import dataclass, replace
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
    grace: nothing is paid and its interest, rounded to cents, is added to the balance. Each run
    of installments is a French schedule of the balance over the installments still to pay, so
    after a grace week the installments go up; without grace it is one French schedule.
    """
    grace = set(grace_weeks)
    weeks = installments_count + len(grace)
    rate = te7d(tea)
    balance = amount.amount
    grace_rows: list[GraceRow] = []
    rows: list[ScheduleRow] = []
    week = 1
    while week <= weeks:
        if week in grace:
            interest = Money(balance * rate).amount
            grace_rows.append(
                GraceRow(
                    number=len(grace_rows) + 1,
                    week=week,
                    end_date=start + timedelta(days=INSTALLMENT_PERIOD_DAYS * week),
                    opening_balance=Money(balance),
                    interest=Money(interest),
                    closing_balance=Money(balance + interest),
                )
            )
            balance += interest
            week += 1
            continue
        run_end = min((w for w in grace if w > week), default=weeks + 1)
        run_start = start + timedelta(days=INSTALLMENT_PERIOD_DAYS * (week - 1))
        remaining = installments_count - len(rows)
        run = french_schedule(Money(balance), tea, remaining, run_start)[: run_end - week]
        paid_before = len(rows)
        rows.extend(replace(row, number=paid_before + row.number) for row in run)
        balance = run[-1].closing_balance.amount
        week = run_end
    return grace_rows, rows


def french_schedule(
    principal: Money, tea: Rate, count: int, first_period_start: date
) -> list[ScheduleRow]:
    """Return the equal weekly installments, the k-th due on first_period_start + 7k days.

    Each interest is rounded to cents and the amortization is the installment minus it. The last
    installment amortizes whatever is left and its interest takes the cents lost to rounding.
    When rounding leaves more than one installment for the last, the installment goes up a cent
    at a time until it does not, so every installment is always equal. The weekly rate must be
    above zero, as Purchase.register makes sure.

    Raises INSTALLMENTS_CANNOT_BE_EQUAL when no equal installment fits: with a few cents in many
    installments, one cent more in each would pay more than is owed.
    """
    rate = te7d(tea)
    installment = cents(principal.amount * rate / (1 - (1 + rate) ** -count))
    while (left := left_for_the_last(principal.amount, rate, count, installment)) > installment:
        installment += CENT
    if left <= 0:
        raise BusinessError(
            "INSTALLMENTS_CANNOT_BE_EQUAL",
            f"S/ {principal.amount} cannot be paid in {count} equal installments: choose fewer.",
            field="installments_count",
        )
    rows = []
    balance = principal.amount
    for number in range(1, count + 1):
        if number == count:
            amortization = balance
            interest = installment - balance
        else:
            interest = Money(balance * rate).amount
            amortization = installment - interest
        rows.append(
            ScheduleRow(
                number=number,
                due_date=first_period_start + timedelta(days=INSTALLMENT_PERIOD_DAYS * number),
                opening_balance=Money(balance),
                interest=Money(interest),
                amortization=Money(amortization),
                amount=Money(interest + amortization),
                closing_balance=Money(balance - amortization),
            )
        )
        balance -= amortization
    return rows


def cents(amount: Decimal) -> Decimal:
    """Round to cents like Money, also below zero, where an installment being tried may go."""
    return amount.quantize(CENT, ROUND_HALF_UP)


def left_for_the_last(
    principal: Decimal, rate: Decimal, count: int, installment: Decimal
) -> Decimal:
    """Return what the last of count equal installments amortizes after the others are paid.

    Infinite when an earlier one does not even cover its interest, since it is too small.
    """
    balance = principal
    for _ in range(count - 1):
        amortization = installment - cents(balance * rate)
        if amortization <= 0:
            return Decimal("Infinity")
        balance -= amortization
    return balance
