"""The credit calculations against the test data of the report (Pruebas N°1, N°2 and N°3)."""

from datetime import date
from decimal import Decimal

import pytest

from app.credit.domain.services.credit_calculations import (
    capitalize,
    french_schedule,
    interest_over,
    weekly_plan,
)
from app.shared.domain.errors import BusinessError
from app.shared.domain.value_objects import Money, Rate

TEA_75 = Rate.from_percent(Decimal("75"))


def money(value: str) -> Money:
    return Money(Decimal(value))


def rows_of(schedule):
    return [
        (
            row.number,
            row.due_date,
            str(row.opening_balance.amount),
            str(row.interest.amount),
            str(row.amortization.amount),
            str(row.amount.amount),
            str(row.closing_balance.amount),
        )
        for row in schedule
    ]


def test_report_test_1_weekly_purchase_before_the_cutoff():
    principal = capitalize(money("350.00"), TEA_75, days=11)

    schedule = french_schedule(principal, TEA_75, 4, first_period_start=date(2026, 9, 26))

    assert principal == money("356.04")
    assert rows_of(schedule) == [
        (1, date(2026, 10, 3), "356.04", "3.90", "87.56", "91.46", "268.48"),
        (2, date(2026, 10, 10), "268.48", "2.94", "88.52", "91.46", "179.96"),
        (3, date(2026, 10, 17), "179.96", "1.97", "89.49", "91.46", "90.47"),
        (4, date(2026, 10, 24), "90.47", "0.99", "90.47", "91.46", "0.00"),
    ]
    assert sum(row.interest.amount for row in schedule) == Decimal("9.80")
    assert sum(row.amount.amount for row in schedule) == Decimal("365.84")


def test_report_test_3_weekly_purchase_after_the_cutoff():
    principal = capitalize(money("400.00"), TEA_75, days=42)

    schedule = french_schedule(principal, TEA_75, 4, first_period_start=date(2026, 11, 26))

    assert principal == money("426.99")
    assert rows_of(schedule) == [
        (1, date(2026, 12, 3), "426.99", "4.67", "105.01", "109.68", "321.98"),
        (2, date(2026, 12, 10), "321.98", "3.52", "106.16", "109.68", "215.82"),
        (3, date(2026, 12, 17), "215.82", "2.36", "107.32", "109.68", "108.50"),
        # The course formula over 1 installment: 108.50 × (1 + TE7d) = 109.69, a cent above the
        # others, which were worked out over more installments.
        (4, date(2026, 12, 24), "108.50", "1.19", "108.50", "109.69", "0.00"),
    ]
    assert sum(row.interest.amount for row in schedule) == Decimal("11.74")
    assert sum(row.amount.amount for row in schedule) == Decimal("438.73")


@pytest.mark.parametrize(
    ("principal", "tea", "count"),
    [("426.99", "75", 4), ("523.45", "40", 6), ("1000.00", "112.5", 8), ("87.31", "20", 1)],
)
def test_every_row_adds_up_and_the_installments_differ_by_a_cent_at_most(principal, tea, count):
    schedule = french_schedule(
        money(principal), Rate.from_percent(Decimal(tea)), count, date(2026, 11, 26)
    )

    amounts = [row.amount.amount for row in schedule]
    assert max(amounts) - min(amounts) <= Decimal("0.01")
    for row in schedule:
        assert row.interest.amount + row.amortization.amount == row.amount.amount
        assert row.opening_balance.amount - row.amortization.amount == row.closing_balance.amount
    assert sum(row.amortization.amount for row in schedule) == Decimal(principal)
    assert schedule[-1].closing_balance == money("0")


def test_report_test_2_single_date_purchase_without_interest():
    assert interest_over(money("250.00"), Rate.from_percent(Decimal("0")), days=7) == money("0")


def test_single_date_interest_uses_the_period_rate():
    # 1000 × ((1.75)^(30/360) − 1) = 47.739...
    assert interest_over(money("1000.00"), TEA_75, days=30) == money("47.74")


def test_each_installment_is_the_course_formula_over_its_opening_balance():
    # R = SI · TEP(1+TEP)^m / ((1+TEP)^m − 1), m the installments left, rounded to cents:
    # 2.26 over 4 gives 0.57, and each next one is worked out again over what is left, so
    # rounding to cents may leave one a cent apart.
    schedule = french_schedule(
        money("2.26"), Rate.from_percent(Decimal("40")), 4, date(2026, 12, 1)
    )

    assert [str(row.amount.amount) for row in schedule] == ["0.57", "0.57", "0.58", "0.57"]
    assert schedule[-1].closing_balance == money("0")


def test_after_a_grace_week_before_the_last_installment_it_goes_up():
    # S/ 23.90, TEA 35% (TE7d 0.5852426%), 7 installments, grace in week 7. The grace adds its
    # interest, so the last installment is above every earlier one, instead of the 3.48 that
    # equal installments of 3.50 before the grace used to leave.
    grace, rows = weekly_plan(
        money("23.90"), Rate.from_percent(Decimal("35")), 7, [7], date(2026, 11, 30)
    )

    assert [str(row.amount.amount) for row in rows] == [
        "3.49",
        "3.50",
        "3.49",
        "3.50",
        "3.49",
        "3.50",
        "3.51",
    ]
    assert [
        (g.week, str(g.opening_balance.amount), str(g.closing_balance.amount)) for g in grace
    ] == [(7, "3.47", "3.49")]
    assert rows[-1].closing_balance == money("0")


def test_few_cents_in_many_installments_are_paid_exactly():
    # S/ 0.29 in 7 used to be refused, as 7 equal installments cannot pay it.
    schedule = french_schedule(
        money("0.29"), Rate.from_percent(Decimal("40")), 7, date(2026, 12, 1)
    )

    assert sum(row.amortization.amount for row in schedule) == Decimal("0.29")
    assert all(row.amount.amount >= Decimal("0.01") for row in schedule)
    assert schedule[-1].closing_balance == money("0")


def test_more_installments_than_the_debt_allows_are_refused():
    # S/ 0.10 is paid off in 10 installments of a cent, so an 11th would be of S/ 0.00.
    with pytest.raises(BusinessError) as error:
        french_schedule(money("0.10"), Rate.from_percent(Decimal("40")), 11, date(2026, 12, 1))

    assert (error.value.code, error.value.field) == ("TOO_MANY_INSTALLMENTS", "installments_count")


@pytest.mark.parametrize("tea", ["0.01", "40", "114.68"])
def test_every_plan_from_the_minimum_price_is_paid_off_and_every_installment_pays_some_debt(tea):
    rate = Rate.from_percent(Decimal(tea))
    for cents in range(10, 401, 3):
        for count in range(1, min(cents, 20) + 1):
            schedule = french_schedule(Money(Decimal(cents) / 100), rate, count, date(2026, 12, 1))

            assert schedule[-1].closing_balance == money("0"), (cents, count)
            assert all(row.amortization.amount > 0 for row in schedule), (cents, count)
