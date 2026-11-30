"""Tests for the purchase endpoints, with the real facades of customers, catalog and billing.

Every test shares one Unit of Work that never commits, so what it creates disappears.
"""

from datetime import date, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from app.customers.domain.model.aggregates.store_customer import AccountStatus
from app.customers.infrastructure.persistence.models import StoreCustomerModel
from app.main import app as application
from app.regulation.domain.model.aggregates.bcrp_cap import BcrpCap
from app.regulation.infrastructure.persistence.bcrp_cap_repository_impl import (
    BcrpCapRepositoryImpl,
)
from app.shared.domain.value_objects import Rate
from app.shared.infrastructure.unit_of_work import get_unit_of_work
from app.shared.interfaces.rest.business_date import get_business_now, get_business_today
from tests.authorization import authorization
from tests.credit.stored_credit import LIMA, add_credit_setup
from tests.stored_account import add_account, add_customer

# The cutoff day, so the November cycle still takes the purchase of 15/10.
NOW = datetime(2026, 11, 14, 10, tzinfo=LIMA)
# After the last BCRP cap the migrations register.
MAY_2027 = datetime(2027, 5, 10, 10, tzinfo=LIMA)


@pytest.fixture
async def client(unit_of_work):
    application.dependency_overrides[get_unit_of_work] = lambda: unit_of_work
    application.dependency_overrides[get_business_now] = lambda: NOW
    application.dependency_overrides[get_business_today] = lambda: NOW.date()
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    application.dependency_overrides.clear()


@pytest.fixture
async def setup(unit_of_work):
    """A store with a S/ 100 product and an account: TEA 75%, cutoff 14, payment 26, limit 1500."""
    return await add_credit_setup(unit_of_work)


@pytest.fixture
def admin(setup):
    return authorization(sub=str(setup.user_id), store_id=setup.store_id)


def report_test_3(setup, **overrides):
    """S/ 400 on 15/10/2026 after the cutoff of the 14th, in 4 weekly installments."""
    return {
        "customer_id": setup.account_id,
        "purchased_at": "2026-10-15T12:00:00-05:00",
        "mode": "WEEKLY",
        "installments_count": 4,
        "items": [{"product_id": setup.product_id, "quantity": 4}],
    } | overrides


async def test_weekly_purchase_follows_report_test_3(client, setup, admin):
    response = await client.post("/api/v1/purchases", json=report_test_3(setup), headers=admin)

    assert response.status_code == 201
    purchase = response.json()
    # Without grace, the S/ 400 bought are financed as they are, from the purchase day.
    keys = ("amount", "grace_days", "grace_weeks", "capitalized_amount")
    assert {key: purchase[key] for key in keys} == {
        "amount": "400.00",
        "grace_days": 0,
        "grace_weeks": [],
        "capitalized_amount": "400.00",
    }
    assert (purchase["weekly_rate"], purchase["installment_amount"]) == ("1.0940836", "102.75")
    assert (purchase["ordinary_interest"], purchase["total"]) == ("11.00", "411.00")
    assert purchase["grace_periods"] == []
    assert purchase["items"] == [
        {
            "product_id": setup.product_id,
            "quantity": 4,
            "unit_list_price": "100.00",
            "subtotal": "400.00",
        }
    ]
    # Due every 7 days from the purchase; today is 16/11/2026, so all are overdue.
    assert [(i["due_date"], i["amount"], i["status"]) for i in purchase["installments"]] == [
        ("2026-10-22", "102.75", "OVERDUE"),
        ("2026-10-29", "102.75", "OVERDUE"),
        ("2026-11-05", "102.75", "OVERDUE"),
        ("2026-11-12", "102.75", "OVERDUE"),
    ]


async def test_grace_weeks_chosen_by_the_store_raise_the_installments(client, setup, admin):
    response = await client.post(
        "/api/v1/purchases",
        json=report_test_3(setup, installments_count=3, grace_weeks=[1]),
        headers=admin,
    )

    purchase = response.json()
    assert response.status_code == 201
    assert (purchase["grace_weeks"], purchase["capitalized_amount"]) == ([1], "404.38")
    assert purchase["grace_periods"] == [
        {
            "number": 1,
            "week": 1,
            "end_date": "2026-10-22",
            "opening_balance": "400.00",
            "interest": "4.38",
            "closing_balance": "404.38",
        }
    ]
    assert [(i["due_date"], i["amount"]) for i in purchase["installments"]] == [
        ("2026-10-29", "137.75"),
        ("2026-11-05", "137.75"),
        ("2026-11-12", "137.75"),
    ]


async def test_installments_and_grace_cannot_exceed_the_maximum_weeks(client, setup, admin):
    response = await client.post(
        "/api/v1/purchases",
        json=report_test_3(setup, installments_count=4, grace_weeks=[1]),
        headers=admin,
    )

    assert (response.status_code, response.json()["code"], response.json()["field"]) == (
        422,
        "MAX_WEEKS_EXCEEDED",
        "grace_weeks",
    )


async def test_a_grace_week_can_go_between_installments(client, setup, admin):
    response = await client.post(
        "/api/v1/purchases",
        json=report_test_3(setup, installments_count=3, grace_weeks=[2]),
        headers=admin,
    )

    purchase = response.json()
    assert response.status_code == 201
    assert purchase["grace_weeks"] == [2]
    assert [(g["week"], g["end_date"], g["interest"]) for g in purchase["grace_periods"]] == [
        (2, "2026-10-29", "2.93")
    ]
    assert [(i["due_date"], i["amount"]) for i in purchase["installments"]] == [
        ("2026-10-22", "136.26"),
        ("2026-11-05", "137.75"),
        ("2026-11-12", "137.75"),
    ]


async def test_the_last_week_cannot_be_of_grace(client, setup, admin):
    response = await client.post(
        "/api/v1/purchases",
        json=report_test_3(setup, installments_count=3, grace_weeks=[4]),
        headers=admin,
    )

    assert (response.status_code, response.json()["code"], response.json()["field"]) == (
        422,
        "INVALID_GRACE_WEEKS",
        "grace_weeks",
    )


async def test_simulation_calculates_without_saving(client, setup, admin):
    simulated = await client.post(
        "/api/v1/purchases/simulate", json=report_test_3(setup), headers=admin
    )
    # The whole limit is still available, so nothing was saved by the simulation.
    full_limit = await client.post(
        "/api/v1/purchases/simulate",
        json=report_test_3(setup, mode="SINGLE_DATE", installments_count=None)
        | {"items": [{"product_id": setup.product_id, "quantity": 15}]},
        headers=admin,
    )

    assert simulated.status_code == 200
    assert (simulated.json()["id"], simulated.json()["total"]) == (None, "411.00")
    assert full_limit.status_code == 200


async def test_purchase_beyond_the_available_credit_is_rejected(client, setup, admin):
    single_date = report_test_3(setup, mode="SINGLE_DATE", installments_count=None)
    first = await client.post(
        "/api/v1/purchases",
        json=single_date | {"items": [{"product_id": setup.product_id, "quantity": 10}]},
        headers=admin,
    )

    second = await client.post(
        "/api/v1/purchases",
        json=single_date | {"items": [{"product_id": setup.product_id, "quantity": 6}]},
        headers=admin,
    )

    assert first.status_code == 201
    assert (second.status_code, second.json()["code"]) == (422, "CREDIT_LIMIT_EXCEEDED")
    assert second.json()["details"] == {"available": "500.00"}


def move_business_date_to(moment: datetime) -> None:
    application.dependency_overrides[get_business_now] = lambda: moment
    application.dependency_overrides[get_business_today] = lambda: moment.date()


async def test_a_purchase_is_refused_when_the_account_rates_exceed_the_cap_of_its_day(
    client, unit_of_work, setup, admin
):
    # The account was opened at 75%, before the BCRP lowered the cap to 50%.
    lower_cap = BcrpCap(Rate.from_percent(Decimal("50")), date(2027, 5, 1), date(2027, 10, 31))
    await BcrpCapRepositoryImpl(unit_of_work.session).add(lower_cap)
    move_business_date_to(MAY_2027)

    response = await client.post(
        "/api/v1/purchases",
        json=report_test_3(setup, purchased_at=MAY_2027.isoformat()),
        headers=admin,
    )
    listed = await client.get("/api/v1/purchases", headers=admin)

    body = response.json()
    assert (response.status_code, body["code"], body["field"]) == (422, "RATE_ABOVE_BCRP_CAP", None)
    assert listed.json()["total"] == 0


async def test_a_purchase_is_refused_on_a_day_without_a_bcrp_cap(client, setup, admin):
    # The caps of the migration end on 30/04/2027.
    move_business_date_to(MAY_2027)

    response = await client.post(
        "/api/v1/purchases/simulate",
        json=report_test_3(setup, purchased_at=MAY_2027.isoformat()),
        headers=admin,
    )

    assert (response.status_code, response.json()["code"]) == (409, "NO_BCRP_CAP_IN_FORCE")


@pytest.mark.parametrize(
    ("overrides", "status", "code", "field"),
    [
        ({"installments_count": 5}, 422, "MAX_WEEKS_EXCEEDED", "installments_count"),
        ({"purchased_at": "2026-11-14T10:00:01-05:00"}, 422, "PURCHASE_IN_FUTURE", "purchased_at"),
        ({"purchased_at": "2026-10-15T12:00:00"}, 422, "VALIDATION_ERROR", "purchased_at"),
        ({"customer_id": 999999}, 404, "NOT_FOUND", None),
        ({"items": [{"product_id": 999999, "quantity": 1}]}, 422, "PRODUCT_NOT_AVAILABLE", "items"),
    ],
)
async def test_invalid_purchase_is_rejected(client, setup, admin, overrides, status, code, field):
    response = await client.post(
        "/api/v1/purchases", json=report_test_3(setup, **overrides), headers=admin
    )

    assert response.status_code == status
    assert (response.json()["code"], response.json()["field"]) == (code, field)


async def test_customers_and_products_of_other_stores_are_not_found(
    client, unit_of_work, setup, admin
):
    other = await add_credit_setup(unit_of_work, ruc="20999999991", dni="70000002")

    other_customer = await client.post(
        "/api/v1/purchases", json=report_test_3(setup, customer_id=other.account_id), headers=admin
    )
    other_product = await client.post(
        "/api/v1/purchases",
        json=report_test_3(setup, items=[{"product_id": other.product_id, "quantity": 1}]),
        headers=admin,
    )

    assert (other_customer.status_code, other_customer.json()["code"]) == (404, "NOT_FOUND")
    assert other_product.json()["code"] == "PRODUCT_NOT_AVAILABLE"


async def test_account_saved_with_a_tea_of_0_cannot_buy_until_edited(
    client, unit_of_work, setup, admin
):
    await unit_of_work.session.execute(
        update(StoreCustomerModel).where(StoreCustomerModel.id == setup.account_id).values(tea=0)
    )

    response = await client.post("/api/v1/purchases", json=report_test_3(setup), headers=admin)

    assert (response.status_code, response.json()["code"]) == (422, "TEA_NOT_ABOVE_ZERO")


async def test_inactive_customer_cannot_buy(client, unit_of_work, setup, admin):
    customer = await add_customer(unit_of_work, "70000003")
    inactive = await add_account(
        unit_of_work, setup.store_id, customer.id, 14, 26, AccountStatus.INACTIVE
    )

    response = await client.post(
        "/api/v1/purchases", json=report_test_3(setup, customer_id=inactive.id), headers=admin
    )

    assert (response.status_code, response.json()["code"]) == (409, "ACCOUNT_INACTIVE")


async def test_purchase_dated_in_a_cycle_already_cut_is_rejected(client, setup, admin):
    # The October cycle was cut on 14/10, so it would be overdue since 27/10.
    response = await client.post(
        "/api/v1/purchases",
        json=report_test_3(setup, purchased_at="2026-10-10T12:00:00-05:00"),
        headers=admin,
    )

    assert (response.status_code, response.json()["code"]) == (409, "CYCLE_CLOSED")


async def test_only_store_administrators_register_purchases(client, setup, stored_customer_user):
    customer = stored_customer_user

    assert (await client.post("/api/v1/purchases", json=report_test_3(setup))).status_code == 401
    response = await client.post("/api/v1/purchases", json=report_test_3(setup), headers=customer)
    assert response.status_code == 403


async def register(client, setup, admin, **overrides) -> dict:
    response = await client.post(
        "/api/v1/purchases", json=report_test_3(setup, **overrides), headers=admin
    )
    assert response.status_code == 201, response.json()
    return response.json()


async def test_purchase_and_its_schedule_are_read_back(client, setup, admin):
    registered = await register(client, setup, admin)

    detail = await client.get(f"/api/v1/purchases/{registered['id']}", headers=admin)
    schedule = await client.get(f"/api/v1/purchases/{registered['id']}/schedule", headers=admin)

    # The database returns purchased_at in UTC: the same instant, written differently.
    read_back = detail.json()
    assert datetime.fromisoformat(read_back.pop("purchased_at")) == datetime.fromisoformat(
        registered.pop("purchased_at")
    )
    assert read_back == registered
    assert schedule.json() == registered["installments"]


async def test_overdue_installments_are_shown_as_overdue(client, setup, admin):
    registered = await register(client, setup, admin)
    application.dependency_overrides[get_business_today] = lambda: date(2026, 11, 1)

    schedule = await client.get(f"/api/v1/purchases/{registered['id']}/schedule", headers=admin)
    overdue = await client.get("/api/v1/installments?status=OVERDUE", headers=admin)
    due_by_the_5th = await client.get("/api/v1/installments?due_before=2026-11-05", headers=admin)

    assert [i["status"] for i in schedule.json()] == ["OVERDUE", "OVERDUE", "PENDING", "PENDING"]
    assert [(i["number"], i["purchase_id"]) for i in overdue.json()["items"]] == [
        (1, registered["id"]),
        (2, registered["id"]),
    ]
    assert overdue.json()["items"][0]["customer_id"] == setup.account_id
    assert due_by_the_5th.json()["total"] == 3


async def test_purchase_history_is_filtered(client, setup, admin):
    weekly = await register(client, setup, admin)
    single_date = await register(
        client,
        setup,
        admin,
        mode="SINGLE_DATE",
        installments_count=None,
        purchased_at="2026-11-02T09:00:00-05:00",
    )

    everything = await client.get("/api/v1/purchases", headers=admin)
    by_mode = await client.get("/api/v1/purchases?mode=SINGLE_DATE", headers=admin)
    in_october = await client.get("/api/v1/purchases?from=2026-10-01&to=2026-10-31", headers=admin)
    by_customer = await client.get(
        f"/api/v1/purchases?customer_id={setup.account_id}&size=1", headers=admin
    )

    assert [p["id"] for p in everything.json()["items"]] == [single_date["id"], weekly["id"]]
    assert "items" not in everything.json()["items"][0]
    assert [p["id"] for p in by_mode.json()["items"]] == [single_date["id"]]
    assert [p["id"] for p in in_october.json()["items"]] == [weekly["id"]]
    assert (by_customer.json()["total"], len(by_customer.json()["items"])) == (2, 1)


async def test_purchases_of_other_stores_are_not_found(client, unit_of_work, setup, admin):
    other = await add_credit_setup(unit_of_work, ruc="20999999991", dni="70000002")
    other_admin = authorization(sub=str(other.user_id), store_id=other.store_id)
    registered = await register(client, setup, admin)

    detail = await client.get(f"/api/v1/purchases/{registered['id']}", headers=other_admin)
    schedule = await client.get(
        f"/api/v1/purchases/{registered['id']}/schedule", headers=other_admin
    )
    history = await client.get("/api/v1/purchases", headers=other_admin)
    installments = await client.get("/api/v1/installments", headers=other_admin)

    voided = await client.patch(f"/api/v1/purchases/{registered['id']}/void", headers=other_admin)

    assert (detail.status_code, schedule.status_code, voided.status_code) == (404, 404, 404)
    assert (history.json()["total"], installments.json()["total"]) == (0, 0)


async def test_a_purchase_voided_by_mistake_frees_the_credit_and_is_not_billed(
    client, setup, admin
):
    # S/ 1000 of the S/ 1500 limit, so the same purchase fits again only once voided.
    single_date = report_test_3(
        setup,
        mode="SINGLE_DATE",
        installments_count=None,
        items=[{"product_id": setup.product_id, "quantity": 10}],
    )
    mistaken = (await client.post("/api/v1/purchases", json=single_date, headers=admin)).json()

    voided = await client.patch(f"/api/v1/purchases/{mistaken['id']}/void", headers=admin)
    again = await client.post("/api/v1/purchases", json=single_date, headers=admin)
    move_business_date_to(datetime(2026, 11, 15, 10, tzinfo=LIMA))
    statement = await client.get(
        f"/api/v1/customers/{setup.account_id}/cycles/2026/11", headers=admin
    )

    assert voided.status_code == 200
    body = voided.json()
    assert (body["status"], body["voided_by"], body["voided_at"]) == (
        "VOIDED",
        setup.user_id,
        NOW.isoformat(),
    )
    assert again.status_code == 201
    assert (statement.json()["status"], statement.json()["capital"]) == ("CLOSED", "1000.00")


async def test_a_purchase_of_a_closed_cycle_cannot_be_voided(client, setup, admin):
    registered = await register(client, setup, admin)
    move_business_date_to(datetime(2026, 11, 15, 10, tzinfo=LIMA))

    response = await client.patch(f"/api/v1/purchases/{registered['id']}/void", headers=admin)

    assert (response.status_code, response.json()["code"]) == (409, "CYCLE_CLOSED")
