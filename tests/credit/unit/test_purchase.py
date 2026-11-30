"""Tests for the Purchase aggregate."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.credit.domain.model.aggregates.purchase import (
    InstallmentStatus,
    PaymentMode,
    Purchase,
    PurchaseItem,
    PurchaseStatus,
)
from app.shared.domain.errors import BusinessError
from app.shared.domain.value_objects import Money, Rate


def register(
    mode=PaymentMode.WEEKLY, installments_count=4, max_weeks=8, items=None, grace_weeks=()
):
    """Report test N°3: S/ 400 bought on 15/10/2026, in the cycle paid on 26/11/2026."""
    purchase = Purchase.register(
        store_id=1,
        account_id=2,
        cycle_id=3,
        cycle_payment_date=date(2026, 11, 26),
        purchased_at=datetime(2026, 10, 15, 17, tzinfo=UTC),
        purchase_day=date(2026, 10, 15),
        mode=mode,
        items=[PurchaseItem(10, 4, Money(Decimal("100.00")))] if items is None else items,
        tea=Rate.from_percent(Decimal("75")),
        late_tea=Rate.from_percent(Decimal("8.5")),
        installments_count=installments_count,
        max_weeks=max_weeks,
        created_by=7,
        grace_weeks=grace_weeks,
    )
    for number, installment in enumerate(purchase.installments, start=1):
        installment.id = 100 + number
    return purchase


def test_weekly_purchase_finances_its_amount_from_the_purchase_day():
    purchase = register()

    # No interest is added before the first week: what is financed is what was bought.
    assert purchase.amount == Money(Decimal("400"))
    assert (purchase.grace_days, purchase.grace_weeks, purchase.term_days) == (0, [], None)
    assert purchase.capitalized_amount == Money(Decimal("400"))
    assert purchase.weekly_rate.percent.quantize(Decimal("0.0000001")) == Decimal("1.0940836")
    assert purchase.installment_amount == Money(Decimal("102.75"))
    assert purchase.ordinary_interest == Money(Decimal("11.00"))
    assert {i.amount for i in purchase.installments} == {purchase.installment_amount}
    assert [i.due_date for i in purchase.installments] == [
        date(2026, 10, 22),
        date(2026, 10, 29),
        date(2026, 11, 5),
        date(2026, 11, 12),
    ]
    assert purchase.grace_rows() == []


def test_grace_weeks_add_their_interest_and_raise_the_installments():
    purchase = register(installments_count=3, grace_weeks=[1])

    # Week 1 pays nothing and adds 400 x TE7d = 4.38; the 4-week term stays, so the 3
    # installments are higher than without grace.
    assert (purchase.grace_days, purchase.grace_weeks) == (7, [1])
    assert purchase.capitalized_amount == Money(Decimal("404.38"))
    assert purchase.installment_amount == Money(Decimal("137.75"))
    assert [i.due_date for i in purchase.installments] == [
        date(2026, 10, 29),
        date(2026, 11, 5),
        date(2026, 11, 12),
    ]
    (grace,) = purchase.grace_rows()
    assert (grace.number, grace.week, grace.end_date) == (1, 1, date(2026, 10, 22))
    assert (grace.opening_balance, grace.interest, grace.closing_balance) == (
        Money(Decimal("400")),
        Money(Decimal("4.38")),
        Money(Decimal("404.38")),
    )


def test_a_grace_week_between_installments_raises_the_installments_after_it():
    purchase = register(installments_count=3, grace_weeks=[2])

    # Week 1 pays the first of 3 installments; week 2 pays nothing and adds 268.12 x TE7d = 2.93;
    # weeks 3 and 4 pay the 271.05 left in 2 equal installments, higher than the first.
    assert (purchase.grace_days, purchase.grace_weeks) == (7, [2])
    assert [
        (i.due_date, i.opening_balance.amount, i.amount.amount, i.closing_balance.amount)
        for i in purchase.installments
    ] == [
        (date(2026, 10, 22), Decimal("400.00"), Decimal("136.26"), Decimal("268.12")),
        (date(2026, 11, 5), Decimal("271.05"), Decimal("137.75"), Decimal("136.27")),
        (date(2026, 11, 12), Decimal("136.27"), Decimal("137.75"), Decimal("0.00")),
    ]
    (grace,) = purchase.grace_rows()
    assert (grace.week, grace.end_date, grace.opening_balance, grace.interest) == (
        2,
        date(2026, 10, 29),
        Money(Decimal("268.12")),
        Money(Decimal("2.93")),
    )
    assert purchase.capitalized_amount == Money(Decimal("402.93"))
    # The amount financed is the 400 bought: the interest is that of the installments and of the
    # grace week, so amount plus interest is what the installments pay.
    assert purchase.ordinary_interest == Money(Decimal("11.76"))
    assert purchase.total == Money(Decimal("411.76"))
    assert purchase.amount.amount + purchase.ordinary_interest.amount == purchase.total.amount


def test_grace_weeks_can_be_at_the_start_and_between_installments():
    purchase = register(installments_count=2, grace_weeks=[3, 1])

    assert purchase.grace_weeks == [1, 3]
    assert [(row.week, row.closing_balance) for row in purchase.grace_rows()] == [
        (1, Money(Decimal("404.38"))),
        (3, Money(Decimal("205.51"))),
    ]
    assert [i.due_date for i in purchase.installments] == [date(2026, 10, 29), date(2026, 11, 12)]
    assert purchase.installments[-1].closing_balance == Money(Decimal("0"))


def test_an_installment_accrues_from_the_one_before_it_across_the_grace_weeks():
    purchase = register(installments_count=3, grace_weeks=[2])
    first, second, _ = purchase.installments

    assert purchase.accrual_start(first) == (date(2026, 10, 15), Money(Decimal("400")))
    assert purchase.accrual_start(second) == (date(2026, 10, 22), Money(Decimal("268.12")))


@pytest.mark.parametrize(
    ("count", "grace", "field"),
    [(3, [1, 2], "grace_weeks"), (6, [], "installments_count")],
)
def test_installments_and_grace_weeks_stay_within_the_maximum_weeks(count, grace, field):
    with pytest.raises(BusinessError) as error:
        register(installments_count=count, grace_weeks=grace, max_weeks=4)

    assert (error.value.code, error.value.field) == ("MAX_WEEKS_EXCEEDED", field)


@pytest.mark.parametrize(
    ("mode", "count", "grace"),
    [
        (PaymentMode.SINGLE_DATE, None, [1]),
        # The plan lasts 3 weeks: the last one pays the last installment.
        (PaymentMode.WEEKLY, 2, [3]),
        (PaymentMode.WEEKLY, 2, [0]),
        (PaymentMode.WEEKLY, 3, [1, 1]),
    ],
)
def test_grace_weeks_are_weekly_different_and_before_the_last_week(mode, count, grace):
    with pytest.raises(BusinessError) as error:
        register(mode=mode, installments_count=count, grace_weeks=grace)

    assert (error.value.code, error.value.field) == ("INVALID_GRACE_WEEKS", "grace_weeks")


def test_single_date_purchase_charges_the_interest_until_the_cycle_payment_date():
    purchase = register(mode=PaymentMode.SINGLE_DATE, installments_count=None)

    assert (purchase.term_days, purchase.installments) == (42, [])
    # 400 × ((1.75)^(42/360) − 1) = 26.986...
    assert purchase.ordinary_interest == Money(Decimal("26.99"))
    assert purchase.outstanding_principal() == Money(Decimal("400"))


@pytest.mark.parametrize(
    ("mode", "count", "code"),
    [
        (PaymentMode.WEEKLY, None, "INVALID_INSTALLMENTS_COUNT"),
        (PaymentMode.WEEKLY, 0, "INVALID_INSTALLMENTS_COUNT"),
        (PaymentMode.WEEKLY, 9, "MAX_WEEKS_EXCEEDED"),
        (PaymentMode.SINGLE_DATE, 2, "INVALID_INSTALLMENTS_COUNT"),
    ],
)
def test_installments_count_must_fit_the_mode_and_the_maximum_weeks(mode, count, code):
    with pytest.raises(BusinessError) as error:
        register(mode=mode, installments_count=count)

    assert (error.value.code, error.value.field) == (code, "installments_count")


def test_items_need_a_quantity_and_the_purchase_needs_items():
    with pytest.raises(BusinessError) as no_quantity:
        PurchaseItem(10, 0, Money(Decimal("1")))
    with pytest.raises(BusinessError) as no_items:
        register(items=[])

    assert no_quantity.value.code == "INVALID_QUANTITY"
    assert no_items.value.code == "NO_ITEMS"


def test_paying_every_installment_pays_the_purchase():
    purchase = register(installments_count=2)

    purchase.mark_installment_paid(101, payment_id=50)
    assert purchase.status == PurchaseStatus.ACTIVE
    assert purchase.outstanding_principal() == purchase.installments[1].amortization
    purchase.mark_installment_paid(102, payment_id=51)

    assert purchase.status == PurchaseStatus.PAID
    assert purchase.outstanding_principal() == Money(Decimal(0))
    with pytest.raises(BusinessError) as error:
        purchase.mark_installment_paid(101, payment_id=52)
    assert (error.value.code, error.value.status) == ("ALREADY_PAID", 409)


def test_prepaying_cancels_only_the_pending_installments():
    purchase = register()
    purchase.mark_installment_paid(101, payment_id=50)

    purchase.cancel_remaining_installments(payment_id=60)

    assert purchase.status == PurchaseStatus.PREPAID
    assert [i.status for i in purchase.installments] == [InstallmentStatus.PAID] + [
        InstallmentStatus.CANCELLED
    ] * 3
    assert purchase.installments[0].payment_id == 50
    with pytest.raises(BusinessError) as error:
        purchase.cancel_remaining_installments(payment_id=61)
    assert error.value.code == "ALREADY_PAID"


def test_single_date_purchase_is_paid_once():
    purchase = register(mode=PaymentMode.SINGLE_DATE, installments_count=None)

    purchase.mark_paid(payment_id=70)

    assert (purchase.status, purchase.payment_id) == (PurchaseStatus.PAID, 70)
    with pytest.raises(BusinessError) as error:
        purchase.mark_paid(payment_id=71)
    assert error.value.code == "ALREADY_PAID"


def test_pending_installment_past_its_due_date_shows_as_overdue():
    installment = register().installments[0]  # due on 22/10/2026

    assert installment.status_on(date(2026, 10, 22)) == InstallmentStatus.PENDING
    assert installment.status_on(date(2026, 10, 23)) == InstallmentStatus.OVERDUE


def test_a_product_goes_in_one_item_only():
    price = Money(Decimal("1"))

    with pytest.raises(BusinessError) as error:
        register(items=[PurchaseItem(10, 1, price), PurchaseItem(10, 2, price)])

    assert (error.value.code, error.value.field) == ("DUPLICATE_PRODUCT", "items")


def test_total_is_what_the_customer_pays():
    weekly = register()
    single_date = register(mode=PaymentMode.SINGLE_DATE, installments_count=None)

    assert weekly.total == Money(Decimal("411.00"))
    assert single_date.total == Money(Decimal("426.99"))


def test_voiding_cancels_every_installment_and_records_who_and_when():
    purchase = register()
    voided_at = datetime(2026, 10, 16, 9, tzinfo=UTC)

    purchase.void(user_id=7, now=voided_at)

    assert (purchase.status, purchase.voided_by, purchase.voided_at) == (
        PurchaseStatus.VOIDED,
        7,
        voided_at,
    )
    assert {i.status for i in purchase.installments} == {InstallmentStatus.CANCELLED}
    assert purchase.outstanding_principal() == Money(Decimal(0))


def with_an_installment_paid() -> Purchase:
    purchase = register()
    purchase.mark_installment_paid(101, payment_id=50)
    return purchase


def prepaid() -> Purchase:
    purchase = register()
    purchase.cancel_remaining_installments(payment_id=60)
    return purchase


def paid_single_date() -> Purchase:
    purchase = register(mode=PaymentMode.SINGLE_DATE, installments_count=None)
    purchase.mark_paid(payment_id=70)
    return purchase


@pytest.mark.parametrize("paid", [with_an_installment_paid, prepaid, paid_single_date])
def test_a_purchase_with_something_paid_cannot_be_voided(paid):
    purchase = paid()

    with pytest.raises(BusinessError) as error:
        purchase.void(user_id=7, now=datetime(2026, 10, 16, 9, tzinfo=UTC))

    assert (error.value.code, error.value.status) == ("PURCHASE_NOT_VOIDABLE", 409)
    assert purchase.voided_at is None
