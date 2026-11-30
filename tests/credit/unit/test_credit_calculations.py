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
        (4, date(2026, 12, 24), "108.50", "1.18", "108.50", "109.68", "0.00"),
    ]
    assert sum(row.interest.amount for row in schedule) == Decimal("11.73")
    assert sum(row.amount.amount for row in schedule) == Decimal("438.72")


@pytest.mark.parametrize(
    ("principal", "tea", "count"),
    [("426.99", "75", 4), ("523.45", "40", 6), ("1000.00", "112.5", 8), ("87.31", "20", 1)],
)
def test_every_installment_is_equal_and_every_row_adds_up(principal, tea, count):
    schedule = french_schedule(
        money(principal), Rate.from_percent(Decimal(tea)), count, date(2026, 11, 26)
    )

    assert {row.amount for row in schedule} == {schedule[0].amount}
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


@pytest.mark.parametrize(
    ("principal", "tea", "count", "installment"),
    [
        # The last of these used to be a cent larger.
        ("2.26", "40", 4, "0.58"),
        ("19.16", "10", 4, "4.82"),
        ("0.56", "75", 4, "0.15"),
        ("9.16", "10", 3, "3.07"),
        ("25.92", "40", 20, "1.39"),
    ],
)
def test_the_installment_goes_up_a_cent_when_the_last_would_be_larger(
    principal, tea, count, installment
):
    schedule = french_schedule(
        money(principal), Rate.from_percent(Decimal(tea)), count, date(2026, 12, 1)
    )

    assert {str(row.amount.amount) for row in schedule} == {installment}
    assert schedule[-1].closing_balance == money("0")
    assert schedule[-1].interest.amount >= 0


def test_few_cents_in_many_installments_cannot_be_equal():
    # 7 x 0.04 = 0.28 does not pay S/ 0.29, and 7 x 0.05 = 0.35 would pay more than is owed.
    with pytest.raises(BusinessError) as error:
        french_schedule(money("0.29"), Rate.from_percent(Decimal("40")), 7, date(2026, 12, 1))

    assert (error.value.code, error.value.field) == (
        "INSTALLMENTS_CANNOT_BE_EQUAL",
        "installments_count",
    )


@pytest.mark.parametrize("tea", ["0.01", "40", "114.68"])
def test_up_to_4_installments_are_always_equal_from_the_minimum_price(tea):
    # From 5 some fail, like S/ 0.11 in 5 or S/ 0.25 in 6.
    rate = Rate.from_percent(Decimal(tea))
    for cents in range(10, 2001):
        for count in range(1, 5):
            schedule = french_schedule(Money(Decimal(cents) / 100), rate, count, date(2026, 12, 1))

            assert len({row.amount for row in schedule}) == 1, (cents, count)
            assert schedule[-1].closing_balance == money("0")


def amounts_of(rows):
    return [str(row.amount.amount) for row in rows]


def test_each_stretch_pays_even_installments_that_go_up_after_the_grace():
    # S/ 23.90, TEA 35% (TE7d 0.5852426%), 7 installments, grace in week 7. The course
    # installment over 7 is 3.49 and stays until the grace; after it, it is worked out again
    # over the 3.52 left. Before, 3.50 six times as if there were no grace left a last of 3.48.
    grace, rows = weekly_plan(
        money("23.90"), Rate.from_percent(Decimal("35")), 7, [7], date(2026, 11, 30)
    )

    assert amounts_of(rows) == ["3.49"] * 6 + ["3.54"]
    assert [
        (g.week, str(g.opening_balance.amount), str(g.closing_balance.amount)) for g in grace
    ] == [(7, "3.50", "3.52")]
    assert rows[-1].closing_balance == money("0")


def test_two_grace_weeks_make_three_even_stretches():
    _, rows = weekly_plan(
        money("24.50"), Rate.from_percent(Decimal("75")), 4, [3, 5], date(2026, 11, 30)
    )

    assert amounts_of(rows) == ["6.29", "6.29", "6.37", "6.44"]
    assert rows[-1].closing_balance == money("0")


def test_the_installment_never_goes_down_after_a_grace_week():
    # At a TEA near 0 the grace adds no interest, and rounding up the first stretch would leave
    # the second a cent lower: 5.06 and then 5.05. It keeps 5.06 instead.
    _, rows = weekly_plan(
        money("10.11"), Rate.from_percent(Decimal("0.0000026")), 2, [2], date(2026, 11, 30)
    )

    assert amounts_of(rows) == ["5.06", "5.06"]
    assert rows[-1].closing_balance == money("0")


@pytest.mark.parametrize("tea", ["0.0000026", "35", "114.68"])
def test_with_one_grace_week_anywhere_every_stretch_is_even_and_never_lower(tea):
    rate = Rate.from_percent(Decimal(tea))
    for cents in range(100, 3001, 37):
        for count in range(2, 12):
            for week in range(1, count + 1):
                try:
                    _, rows = weekly_plan(
                        Money(Decimal(cents) / 100), rate, count, [week], date(2026, 12, 1)
                    )
                except BusinessError:
                    continue
                before, after = rows[: week - 1], rows[week - 1 :]
                assert len({row.amount for row in before}) <= 1, (cents, count, week)
                assert len({row.amount for row in after}) == 1, (cents, count, week)
                if before:
                    assert after[0].amount.amount >= before[0].amount.amount, (cents, count, week)
                assert rows[-1].closing_balance == money("0")
