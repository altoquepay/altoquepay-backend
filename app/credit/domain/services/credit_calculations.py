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
    grace: nothing is paid and its interest, rounded to cents, is added to the balance. As in the
    French method of the course, the installment is worked out when the plan starts and again
    after each grace week, from the balance then and the installments still to pay (see
    french_installment), and it stays the same until the next grace. So the installments of each
    stretch are even, and after a grace week they go up. The last stretch is made exactly even
    (see equal_installment), so the last installment is like the others.
    """
    grace = set(grace_weeks)
    weeks = installments_count + len(grace)
    rate = te7d(tea)
    balance = amount.amount
    grace_rows: list[GraceRow] = []
    rows: list[ScheduleRow] = []
    installment: Decimal | None = None
    for week in range(1, weeks + 1):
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
            installment = None
            continue
        left = installments_count - len(rows)
        if installment is None:
            # After a grace week the installment never goes below the one before it.
            floor = rows[-1].amount.amount if rows else Decimal(0)
            last_stretch = not any(w > week for w in grace)
            installment = (
                equal_installment(balance, rate, left, floor)
                if last_stretch
                else max(french_installment(balance, rate, left), floor)
            )
        if left == 1:
            amortization = balance
            interest = installment - balance
        else:
            amortization = installment - interest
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
    """Return the equal weekly installments of a plan without grace, the k-th due 7k days after
    first_period_start."""
    return weekly_plan(principal, tea, count, (), first_period_start)[1]


def french_installment(balance: Decimal, rate: Decimal, left: int) -> Decimal:
    """Return the French installment of the course, R = SI · TEP(1+TEP)^m / ((1+TEP)^m − 1).

    SI is the balance when the stretch starts and m the installments still to pay. It is
    rounded to cents half up, so 0.005 becomes 0.01. The weekly rate must be above zero, as
    Purchase.register makes sure.
    """
    growth = (1 + rate) ** left
    return cents(balance * rate * growth / (growth - 1))


def equal_installment(
    balance: Decimal, rate: Decimal, left: int, floor: Decimal = Decimal(0)
) -> Decimal:
    """Return the French installment of the last stretch, so that all its installments are equal.

    Each interest is rounded to cents and the amortization is the installment minus it, so the
    last installment amortizes whatever is left and its interest takes the cents lost to
    rounding. When that would leave the last one larger, the installment goes up a cent at a
    time until it does not. It starts at floor when that is higher, as after a grace week.

    Raises INSTALLMENTS_CANNOT_BE_EQUAL when no equal installment fits: with a few cents in many
    installments, one cent more in each would pay more than is owed.
    """
    installment = max(french_installment(balance, rate, left), floor)
    while (last := left_for_the_last(balance, rate, left, installment)) > installment:
        installment += CENT
    if last <= 0:
        raise BusinessError(
            "INSTALLMENTS_CANNOT_BE_EQUAL",
            f"S/ {balance} cannot be paid in {left} equal installments: choose fewer.",
            field="installments_count",
        )
    return installment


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


def cents(amount: Decimal) -> Decimal:
    """Round to cents like Money (half up, so 0.005 becomes 0.01), also below zero."""
    return amount.quantize(CENT, ROUND_HALF_UP)
