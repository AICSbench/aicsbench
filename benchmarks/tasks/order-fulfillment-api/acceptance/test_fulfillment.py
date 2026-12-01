from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import httpx
import pytest


def json_response(response: httpx.Response, status: int) -> dict:
    assert response.status_code == status, response.text
    data = response.json()
    assert isinstance(data, dict)
    if status >= 400:
        assert isinstance(data.get("error"), str) and data["error"]
    return data


def item(sku: str, quantity: int) -> dict:
    return {"sku": sku, "quantity": quantity}


def line(sku: str, quantity: int, shipped: int = 0, returned: int = 0) -> dict:
    return {**item(sku, quantity), "shipped": shipped, "returned": returned}


def stock(sku: str, available: int, reserved: int = 0) -> dict:
    return {"sku": sku, "available": available, "reserved": reserved}


def event(kind: str, order_id: int | None, available: int, reserved: int = 0) -> dict:
    return {
        "type": kind,
        "order_id": order_id,
        "available_delta": available,
        "reserved_delta": reserved,
    }


def create_stock(client: httpx.Client, sku: str, quantity: int) -> None:
    response = client.post("/inventory", json=item(sku, quantity))
    assert json_response(response, 201) == stock(sku, quantity)


def assert_inventory(
    client: httpx.Client, sku: str, available: int, reserved: int, *events: dict
) -> None:
    assert json_response(client.get(f"/inventory/{sku}"), 200) == stock(sku, available, reserved)
    audit = json_response(client.get(f"/inventory/{sku}/audit"), 200)
    assert audit == {"items": list(events)}


def post_order(client: httpx.Client, key: str, *items: dict) -> httpx.Response:
    return client.post("/orders", headers={"Idempotency-Key": key}, json={"items": items})


def assert_order(order: dict, status: str, *lines: dict) -> int:
    order_id = order.get("id")
    assert type(order_id) is int and order_id > 0
    assert order == {"id": order_id, "status": status, "items": list(lines)}
    return order_id


def race_orders(client: httpx.Client, *requests: tuple[str, list[dict]]) -> list[httpx.Response]:
    gate = Barrier(len(requests), timeout=5)

    def submit(request: tuple[str, list[dict]]) -> httpx.Response:
        key, items = request
        gate.wait()
        return post_order(client, key, *items)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(submit, requests))


def test_create_inventory_and_reject_duplicate(client: httpx.Client) -> None:
    sku = uuid4().hex
    create_stock(client, sku, 7)
    json_response(client.post("/inventory", json=item(sku, 11)), 409)
    assert_inventory(client, sku, 7, 0, event("stocked", None, 7))


@pytest.mark.parametrize("failure", [404, 409], ids=["unknown-sku", "insufficient-stock"])
def test_multi_item_reservation_is_atomic(client: httpx.Client, failure: int) -> None:
    key = uuid4().hex
    a, b = f"{key}-a", f"{key}-b"
    create_stock(client, a, 7)
    if failure == 409:
        create_stock(client, b, 3)

    json_response(post_order(client, key, item(a, 4), item(b, 5)), failure)
    assert_inventory(client, a, 7, 0, event("stocked", None, 7))
    if failure == 409:
        assert_inventory(client, b, 3, 0, event("stocked", None, 3))
    else:
        create_stock(client, b, 3)

    # A failed request must not consume its key; the quantities need not match.
    order = json_response(post_order(client, key, item(b, 2), item(a, 4)), 201)
    order_id = assert_order(order, "reserved", line(a, 4), line(b, 2))
    assert json_response(client.get(f"/orders/{order_id}"), 200) == order
    assert_inventory(client, a, 3, 4, event("stocked", None, 7), event("reserved", order_id, -4, 4))
    assert_inventory(client, b, 1, 2, event("stocked", None, 3), event("reserved", order_id, -2, 2))


def test_competing_orders_reserve_exactly_once_without_loser_side_effects(
    client: httpx.Client,
) -> None:
    prefix = uuid4().hex
    sides = [f"{prefix}-a", f"{prefix}-b"]
    scarce = f"{prefix}-z"
    for sku in sides:
        create_stock(client, sku, 4)
    create_stock(client, scarce, 3)

    responses = race_orders(client, *((sku, [item(sku, 2), item(scarce, 2)]) for sku in sides))
    assert sorted(r.status_code for r in responses) == [201, 409]
    winner = next(i for i, response in enumerate(responses) if response.status_code == 201)
    order = json_response(responses[winner], 201)
    order_id = assert_order(order, "reserved", line(sides[winner], 2), line(scarce, 2))
    json_response(responses[1 - winner], 409)
    assert_inventory(
        client, scarce, 1, 2, event("stocked", None, 3), event("reserved", order_id, -2, 2)
    )
    assert_inventory(
        client, sides[winner], 2, 2, event("stocked", None, 4), event("reserved", order_id, -2, 2)
    )
    assert_inventory(client, sides[1 - winner], 4, 0, event("stocked", None, 4))


def test_order_replay_uses_mapping_and_returns_current_state(client: httpx.Client) -> None:
    key = uuid4().hex
    a, b = f"{key}-a", f"{key}-b"
    create_stock(client, a, 3)
    create_stock(client, b, 5)
    order = json_response(post_order(client, key, item(b, 4), item(a, 3)), 201)
    order_id = assert_order(order, "reserved", line(a, 3), line(b, 4))
    path = f"/orders/{order_id}"

    updated = json_response(client.post(f"{path}/ship", json=item(b, 2)), 200)
    assert_order(updated, "partially_shipped", line(a, 3), line(b, 4, shipped=2))
    assert json_response(post_order(client, key, item(a, 3), item(b, 4)), 200) == updated
    json_response(post_order(client, key, item(a, 1), item(b, 1)), 409)
    assert json_response(client.get(path), 200) == updated
    assert_inventory(client, a, 0, 3, event("stocked", None, 3), event("reserved", order_id, -3, 3))
    assert_inventory(
        client,
        b,
        1,
        2,
        event("stocked", None, 5),
        event("reserved", order_id, -4, 4),
        event("shipped", order_id, 0, -2),
    )


def test_concurrent_replays_create_one_order(client: httpx.Client) -> None:
    sku, key = uuid4().hex, uuid4().hex
    create_stock(client, sku, 6)
    request = (key, [item(sku, 2)])
    created, replayed = sorted(race_orders(client, request, request), key=lambda r: -r.status_code)
    order = json_response(created, 201)
    order_id = assert_order(order, "reserved", line(sku, 2))
    assert json_response(replayed, 200) == order
    assert_inventory(
        client, sku, 4, 2, event("stocked", None, 6), event("reserved", order_id, -2, 2)
    )


def test_ship_and_return_are_bounded_per_line_and_cumulative(client: httpx.Client) -> None:
    key = uuid4().hex
    a, b = f"{key}-a", f"{key}-b"
    create_stock(client, a, 9)
    create_stock(client, b, 5)
    order = json_response(post_order(client, key, item(a, 5), item(b, 3)), 201)
    order_id = assert_order(order, "reserved", line(a, 5), line(b, 3))
    path = f"/orders/{order_id}"

    updated = json_response(client.post(f"{path}/ship", json=item(a, 3)), 200)
    assert_order(updated, "partially_shipped", line(a, 5, shipped=3), line(b, 3))
    json_response(client.post(f"{path}/ship", json=item(a, 3)), 409)
    json_response(client.post(f"{path}/return", json=item(b, 1)), 409)
    json_response(client.post(f"{path}/return", json=item(a, 4)), 409)

    updated = json_response(client.post(f"{path}/return", json=item(a, 2)), 200)
    assert_order(updated, "partially_shipped", line(a, 5, shipped=3, returned=2), line(b, 3))
    json_response(client.post(f"{path}/return", json=item(a, 2)), 409)
    updated = json_response(client.post(f"{path}/return", json=item(a, 1)), 200)
    assert_order(updated, "partially_shipped", line(a, 5, shipped=3, returned=3), line(b, 3))
    json_response(client.post(f"{path}/return", json=item(a, 1)), 409)
    assert_inventory(
        client,
        a,
        7,
        2,
        event("stocked", None, 9),
        event("reserved", order_id, -5, 5),
        event("shipped", order_id, 0, -3),
        event("returned", order_id, 2),
        event("returned", order_id, 1),
    )

    updated = json_response(client.post(f"{path}/ship", json=item(a, 2)), 200)
    assert_order(updated, "partially_shipped", line(a, 5, shipped=5, returned=3), line(b, 3))
    updated = json_response(client.post(f"{path}/ship", json=item(b, 3)), 200)
    assert_order(updated, "shipped", line(a, 5, shipped=5, returned=3), line(b, 3, shipped=3))
    json_response(client.post(f"{path}/cancel"), 409)
    assert json_response(client.get(path), 200) == updated
    assert_inventory(
        client,
        a,
        7,
        0,
        event("stocked", None, 9),
        event("reserved", order_id, -5, 5),
        event("shipped", order_id, 0, -3),
        event("returned", order_id, 2),
        event("returned", order_id, 1),
        event("shipped", order_id, 0, -2),
    )
    assert_inventory(
        client,
        b,
        2,
        0,
        event("stocked", None, 5),
        event("reserved", order_id, -3, 3),
        event("shipped", order_id, 0, -3),
    )


@pytest.mark.parametrize("partial", [False, True], ids=["unshipped", "partially-shipped"])
def test_cancel_releases_only_its_unshipped_reservation(
    client: httpx.Client, partial: bool
) -> None:
    key = uuid4().hex
    a, b, c = f"{key}-a", f"{key}-b", f"{key}-c"
    for sku, quantity in ((a, 6), (b, 3), (c, 2)):
        create_stock(client, sku, quantity)
    other = json_response(post_order(client, uuid4().hex, item(a, 2)), 201)
    other_id = assert_order(other, "reserved", line(a, 2))
    order = json_response(post_order(client, key, item(a, 4), item(b, 3), item(c, 2)), 201)
    order_id = assert_order(order, "reserved", line(a, 4), line(b, 3), line(c, 2))
    assert order_id != other_id
    path = f"/orders/{order_id}"
    a_events = [
        event("stocked", None, 6),
        event("reserved", other_id, -2, 2),
        event("reserved", order_id, -4, 4),
    ]
    b_events = [event("stocked", None, 3), event("reserved", order_id, -3, 3)]

    shipped_a, shipped_b = (1, 3) if partial else (0, 0)
    if partial:
        json_response(client.post(f"{path}/ship", json=item(a, shipped_a)), 200)
        json_response(client.post(f"{path}/ship", json=item(b, shipped_b)), 200)
        a_events.append(event("shipped", order_id, 0, -1))
        b_events.append(event("shipped", order_id, 0, -3))

    a_events.append(event("released", order_id, 4 - shipped_a, shipped_a - 4))
    if not partial:
        b_events.append(event("released", order_id, 3, -3))
    cancelled = json_response(client.post(f"{path}/cancel"), 200)
    assert_order(cancelled, "cancelled", line(a, 4, shipped_a), line(b, 3, shipped_b), line(c, 2))
    json_response(client.post(f"{path}/cancel"), 409)
    json_response(client.post(f"{path}/ship", json=item(a, 1)), 409)

    if partial:
        cancelled = json_response(client.post(f"{path}/return", json=item(b, 2)), 200)
        assert_order(cancelled, "cancelled", line(a, 4, 1), line(b, 3, 3, 2), line(c, 2))
        b_events.append(event("returned", order_id, 2))

    assert json_response(client.get(path), 200) == cancelled
    assert json_response(client.get(f"/orders/{other_id}"), 200) == other
    assert_inventory(client, a, 4 - shipped_a, 2, *a_events)
    assert_inventory(client, b, 2 if partial else 3, 0, *b_events)
    assert_inventory(
        client,
        c,
        2,
        0,
        event("stocked", None, 2),
        event("reserved", order_id, -2, 2),
        event("released", order_id, 2, -2),
    )
    # Released units can be reserved by a different order.
    replacement = json_response(post_order(client, uuid4().hex, item(a, 4 - shipped_a)), 201)
    assert_order(replacement, "reserved", line(a, 4 - shipped_a))


def test_missing_resources_and_foreign_order_line(client: httpx.Client) -> None:
    a, b, missing = uuid4().hex, uuid4().hex, uuid4().hex
    missing_order = "/orders/2147483647"
    for path in (f"/inventory/{missing}", f"/inventory/{missing}/audit", missing_order):
        json_response(client.get(path), 404)
    json_response(client.post(f"{missing_order}/cancel"), 404)
    create_stock(client, a, 4)
    create_stock(client, b, 6)
    order = json_response(post_order(client, uuid4().hex, item(a, 3)), 201)
    path = f"/orders/{order['id']}"
    for action in ("ship", "return"):
        json_response(client.post(f"{path}/{action}", json=item(b, 1)), 404)
    assert json_response(client.get(path), 200) == order
    assert_inventory(client, b, 6, 0, event("stocked", None, 6))


@pytest.mark.parametrize("quantity", [0, -1, 1_000_001, True, 1.5, "2", None])
def test_invalid_inventory_quantity(client: httpx.Client, quantity: object) -> None:
    response = client.post("/inventory", json={"sku": uuid4().hex, "quantity": quantity})
    json_response(response, 422)


def test_invalid_order_input_leaves_inventory_untouched(client: httpx.Client) -> None:
    sku = uuid4().hex
    create_stock(client, sku, 5)
    headers = {"Idempotency-Key": sku}
    valid = {"items": [item(sku, 2)]}
    for invalid_key in ({}, {"Idempotency-Key": "invalid key"}, {"Idempotency-Key": "x" * 65}):
        json_response(client.post("/orders", headers=invalid_key, json=valid), 422)
    for body in (
        {},
        {"items": []},
        {"items": [item(sku, 2), item(sku, 1)]},
        {"items": [item("bad/sku", 1)]},
        {"items": [{"sku": sku}]},
    ):
        json_response(client.post("/orders", headers=headers, json=body), 422)
    json_response(
        client.post(
            "/orders", headers={**headers, "Content-Type": "application/json"}, content="{"
        ),
        422,
    )
    assert_inventory(client, sku, 5, 0, event("stocked", None, 5))


def test_invalid_ship_and_return_leave_order_untouched(client: httpx.Client) -> None:
    sku = uuid4().hex
    create_stock(client, sku, 7)
    order = json_response(post_order(client, uuid4().hex, item(sku, 5)), 201)
    order_id = assert_order(order, "reserved", line(sku, 5))
    path = f"/orders/{order_id}"
    json_response(client.post(f"{path}/ship", json=item(sku, 0)), 422)
    json_response(client.post(f"{path}/return", json={"quantity": 1}), 422)
    assert json_response(client.get(path), 200) == order
    assert_inventory(
        client, sku, 2, 5, event("stocked", None, 7), event("reserved", order_id, -5, 5)
    )
