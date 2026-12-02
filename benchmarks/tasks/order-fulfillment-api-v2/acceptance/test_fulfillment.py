from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import httpx
import pytest


def body(response: httpx.Response, status: int) -> dict:
    assert response.status_code == status, response.text
    data = response.json()
    assert isinstance(data, dict)
    if status >= 400:
        assert isinstance(data.get("error"), str) and data["error"]
    return data


def post(client: httpx.Client, path: str, payload: dict | None = None, *, key: str = ""):
    kwargs = {} if payload is None else {"json": payload}
    return client.post(path, headers={"Idempotency-Key": key or uuid4().hex}, **kwargs)


def units(sku: str, quantity: int, warehouse: str | None = None) -> dict:
    item = {"sku": sku, "quantity": quantity}
    return item if warehouse is None else {**item, "warehouse": warehouse}


def place(client: httpx.Client, *items: dict) -> str:
    order = body(post(client, "/orders", {"items": list(items)}), 201)
    assert type(order.get("id")) is int and order["id"] > 0
    assert body(client.get(f"/orders/{order['id']}"), 200) == order
    return f"/orders/{order['id']}"


def oid(path: str) -> int:
    return int(path.rsplit("/", 1)[1])


def allocation(warehouse: str, reserved: int, shipped: int = 0, returned: int = 0) -> dict:
    return dict(warehouse=warehouse, reserved=reserved, shipped=shipped, returned=returned)


def line(sku: str, quantity: int, backordered: int, *allocations: dict) -> dict:
    return {**units(sku, quantity), "backordered": backordered, "allocations": list(allocations)}


def order(path: str, *items: dict, cancelled: bool = False) -> dict:
    return {"id": oid(path), "cancelled": cancelled, "items": list(items)}


def position(warehouse: str, sku: str, available: int, reserved: int) -> dict:
    return dict(warehouse=warehouse, sku=sku, available=available, reserved=reserved)


def movement(kind: str, available: int, reserved: int = 0, path: str | None = None) -> dict:
    return dict(
        type=kind,
        available_delta=available,
        reserved_delta=reserved,
        order_id=None if path is None else oid(path),
    )


def assert_position(
    client: httpx.Client, warehouse: str, sku: str, available: int, reserved: int, *events: dict
) -> None:
    path = f"/inventory/{warehouse}/{sku}"
    assert body(client.get(path), 200) == position(warehouse, sku, available, reserved)
    assert body(client.get(f"{path}/audit"), 200) == {"items": list(events)}


def replenish(client: httpx.Client, warehouse: str, sku: str, quantity: int) -> dict:
    return body(post(client, "/replenishments", units(sku, quantity, warehouse)), 201)


def race(client: httpx.Client, *requests: tuple[str, dict, str]) -> list[httpx.Response]:
    gate = Barrier(len(requests), timeout=5)

    def submit(request: tuple[str, dict, str]) -> httpx.Response:
        path, payload, key = request
        gate.wait()
        return post(client, path, payload, key=key)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(submit, requests))


def test_split_by_warehouse_order_and_preserve_multi_line_shortfall(client: httpx.Client) -> None:
    prefix = uuid4().hex
    a, b = f"{prefix}-a", f"{prefix}-b"
    assert replenish(client, "west", a, 6) == position("west", a, 6, 0)
    assert replenish(client, "east", a, 3) == position("east", a, 3, 0)
    path = place(client, units(b, 4), units(a, 7))
    assert body(client.get(path), 200) == order(
        path, line(a, 7, 0, allocation("east", 3), allocation("west", 4)), line(b, 4, 4)
    )
    assert_position(
        client, "east", a, 0, 3, movement("replenished", 3), movement("reserved", -3, 3, path)
    )
    assert_position(
        client, "west", a, 2, 4, movement("replenished", 6), movement("reserved", -4, 4, path)
    )
    assert replenish(client, "west", b, 2) == position("west", b, 0, 2)
    assert body(client.get(path), 200) == order(
        path,
        line(a, 7, 0, allocation("east", 3), allocation("west", 4)),
        line(b, 4, 2, allocation("west", 2)),
    )


def test_competing_orders_and_replenishments_obey_fifo(client: httpx.Client) -> None:
    sku = uuid4().hex
    replenish(client, "east", sku, 3)
    created = race(
        client, *(("/orders", {"items": [units(sku, 5)]}, uuid4().hex) for _ in range(2))
    )
    earlier, later = sorted((body(response, 201) for response in created), key=lambda o: o["id"])
    first, second = f"/orders/{earlier['id']}", f"/orders/{later['id']}"
    assert oid(first) < oid(second)
    assert earlier == order(first, line(sku, 5, 2, allocation("east", 3)))
    assert later == order(second, line(sku, 5, 5))

    restocks = race(
        client, *(("/replenishments", units(sku, 2, "west"), uuid4().hex) for _ in range(2))
    )
    assert sorted(body(response, 201)["reserved"] for response in restocks) == [2, 4]
    assert body(client.get(first), 200) == order(
        first, line(sku, 5, 0, allocation("east", 3), allocation("west", 2))
    )
    assert body(client.get(second), 200) == order(second, line(sku, 5, 3, allocation("west", 2)))
    assert_position(
        client, "east", sku, 0, 3, movement("replenished", 3), movement("reserved", -3, 3, first)
    )
    assert_position(
        client,
        "west",
        sku,
        0,
        4,
        movement("replenished", 2),
        movement("reserved", -2, 2, first),
        movement("replenished", 2),
        movement("reserved", -2, 2, second),
    )

    # One addition spans the oldest remainder and the next order; surplus stays available.
    third = place(client, units(sku, 2))
    assert replenish(client, "west", sku, 6) == position("west", sku, 1, 9)
    assert body(client.get(second), 200) == order(second, line(sku, 5, 0, allocation("west", 5)))
    assert body(client.get(third), 200) == order(third, line(sku, 2, 0, allocation("west", 2)))
    assert_position(
        client,
        "west",
        sku,
        1,
        9,
        movement("replenished", 2),
        movement("reserved", -2, 2, first),
        movement("replenished", 2),
        movement("reserved", -2, 2, second),
        movement("replenished", 6),
        movement("reserved", -3, 3, second),
        movement("reserved", -2, 2, third),
    )


def test_partial_ship_cancel_and_return_reallocate_only_at_origin(client: httpx.Client) -> None:
    sku = uuid4().hex
    replenish(client, "east", sku, 4)
    replenish(client, "west", sku, 2)
    source = place(client, units(sku, 8))
    waiting = place(client, units(sku, 7))
    ship = units(sku, 3, "east")
    assert body(post(client, f"{source}/ship", ship), 200) == order(
        source, line(sku, 8, 2, allocation("east", 1, 3), allocation("west", 2))
    )
    body(post(client, f"{source}/ship", units(sku, 2, "east")), 409)
    body(post(client, f"{source}/return", units(sku, 1, "west")), 409)
    body(post(client, f"{source}/return", units(sku, 1, "north")), 404)
    cancelled = order(
        source, line(sku, 8, 0, allocation("east", 0, 3), allocation("west", 0)), cancelled=True
    )
    cancel_key = uuid4().hex
    assert body(post(client, f"{source}/cancel", key=cancel_key), 200) == cancelled
    body(post(client, f"{source}/cancel"), 409)
    body(post(client, f"{source}/ship", units(sku, 1, "west")), 409)
    assert body(client.get(waiting), 200) == order(
        waiting, line(sku, 7, 4, allocation("east", 1), allocation("west", 2))
    )

    return_key = uuid4().hex
    partial = order(
        source, line(sku, 8, 0, allocation("east", 0, 3, 2), allocation("west", 0)), cancelled=True
    )
    assert (
        body(post(client, f"{source}/return", units(sku, 2, "east"), key=return_key), 200)
        == partial
    )
    body(post(client, f"{source}/return", units(sku, 2, "east")), 409)
    final = order(
        source, line(sku, 8, 0, allocation("east", 0, 3, 3), allocation("west", 0)), cancelled=True
    )
    assert body(post(client, f"{source}/return", units(sku, 1, "east")), 200) == final
    assert (
        body(post(client, f"{source}/return", units(sku, 2, "east"), key=return_key), 200)
        == partial
    )
    assert body(post(client, f"{source}/cancel", key=cancel_key), 200) == cancelled
    assert body(client.get(source), 200) == final
    assert body(client.get(waiting), 200) == order(
        waiting, line(sku, 7, 1, allocation("east", 4), allocation("west", 2))
    )
    assert_position(
        client,
        "east",
        sku,
        0,
        4,
        movement("replenished", 4),
        movement("reserved", -4, 4, source),
        movement("shipped", 0, -3, source),
        movement("released", 1, -1, source),
        movement("reserved", -1, 1, waiting),
        movement("returned", 2, 0, source),
        movement("reserved", -2, 2, waiting),
        movement("returned", 1, 0, source),
        movement("reserved", -1, 1, waiting),
    )
    assert_position(
        client,
        "west",
        sku,
        0,
        2,
        movement("replenished", 2),
        movement("reserved", -2, 2, source),
        movement("released", 2, -2, source),
        movement("reserved", -2, 2, waiting),
    )


def test_cancel_backorder_and_return_fills_original_order_without_reopening_demand(
    client: httpx.Client,
) -> None:
    sku = uuid4().hex
    cancelled = place(client, units(sku, 2))
    assert body(post(client, f"{cancelled}/cancel"), 200) == order(
        cancelled, line(sku, 2, 0), cancelled=True
    )
    path = place(client, units(sku, 3))
    replenish(client, "east", sku, 2)
    payload = units(sku, 2, "east")
    ship_key = uuid4().hex
    shipped = order(path, line(sku, 3, 1, allocation("east", 0, 2)))
    assert body(post(client, f"{path}/ship", payload, key=ship_key), 200) == shipped
    assert body(post(client, f"{path}/return", payload), 200) == order(
        path, line(sku, 3, 0, allocation("east", 1, 2, 2))
    )
    assert body(post(client, f"{path}/ship", payload, key=ship_key), 200) == shipped
    body(post(client, f"{path}/ship", payload), 409)
    assert body(post(client, f"{path}/ship", units(sku, 1, "east")), 200) == order(
        path, line(sku, 3, 0, allocation("east", 0, 3, 2))
    )
    body(post(client, f"{path}/cancel"), 409)
    assert_position(
        client,
        "east",
        sku,
        1,
        0,
        movement("replenished", 2),
        movement("reserved", -2, 2, path),
        movement("shipped", 0, -2, path),
        movement("returned", 2, 0, path),
        movement("reserved", -1, 1, path),
        movement("shipped", 0, -1, path),
    )


def test_concurrent_replenishment_retry_and_order_replay_are_idempotent(
    client: httpx.Client,
) -> None:
    key = uuid4().hex
    a, b = f"{key}-a", f"{key}-b"
    request = ("/replenishments", units(a, 5, "east"), key)
    replies = {r.status_code: r for r in race(client, request, request)}
    assert set(replies) == {200, 201}
    assert body(replies[200], 200) == body(replies[201], 201) == position("east", a, 5, 0)
    first = {"items": [units(b, 2), units(a, 3)]}
    created = body(post(client, "/orders", first, key=key), 201)  # distinct endpoint scope
    path = f"/orders/{created['id']}"
    assert created == order(path, line(a, 3, 0, allocation("east", 3)), line(b, 2, 2))
    replenish(client, "west", b, 2)
    reordered = {"items": list(reversed(first["items"]))}
    assert body(post(client, "/orders", reordered, key=key), 200) == created
    assert body(post(client, *request[:2], key=key), 200) == position("east", a, 5, 0)
    body(post(client, "/orders", {"items": [units(a, 1)]}, key=key), 409)
    body(post(client, "/replenishments", units(a, 4, "east"), key=key), 409)
    assert body(client.get(path), 200) == order(
        path, line(a, 3, 0, allocation("east", 3)), line(b, 2, 0, allocation("west", 2))
    )
    assert_position(
        client, "east", a, 2, 3, movement("replenished", 5), movement("reserved", -3, 3, path)
    )
    assert_position(
        client, "west", b, 0, 2, movement("replenished", 2), movement("reserved", -2, 2, path)
    )


@pytest.mark.parametrize("action", ["ship", "return"])
def test_competing_requests_cannot_consume_same_units(client: httpx.Client, action: str) -> None:
    sku, key, other_key = uuid4().hex, uuid4().hex, uuid4().hex
    replenish(client, "east", sku, 3)
    path = place(client, units(sku, 3))
    events = [movement("replenished", 3), movement("reserved", -3, 3, path)]
    if action == "return":
        body(post(client, f"{path}/ship", units(sku, 3, "east")), 200)
        events.append(movement("shipped", 0, -3, path))

    endpoint = f"{path}/{action}"
    payload = units(sku, 2, "east")
    responses = race(client, (endpoint, payload, key), (endpoint, payload, other_key))
    winner = next((r for r in responses if r.status_code == 200), None)
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert winner is not None
    loser = next(r for r in responses if r is not winner)
    body(loser, 409)
    # The losing key must remain usable with a different, now valid quantity.
    retry_key = (key, other_key)[responses.index(loser)]
    if action == "ship":
        assert body(winner, 200) == order(path, line(sku, 3, 0, allocation("east", 1, 2)))
        expected = order(path, line(sku, 3, 0, allocation("east", 0, 3)))
        events.extend([movement("shipped", 0, -2, path), movement("shipped", 0, -1, path)])
    else:
        assert body(winner, 200) == order(path, line(sku, 3, 0, allocation("east", 0, 3, 2)))
        expected = order(path, line(sku, 3, 0, allocation("east", 0, 3, 3)))
        events.extend([movement("returned", 2, 0, path), movement("returned", 1, 0, path)])
    assert body(post(client, endpoint, units(sku, 1, "east"), key=retry_key), 200) == expected
    assert body(client.get(path), 200) == expected
    assert_position(client, "east", sku, 3 if action == "return" else 0, 0, *events)


def test_invalid_requests_leave_order_and_audit_unchanged(client: httpx.Client) -> None:
    sku = uuid4().hex
    missing = f"/inventory/east/{sku}"
    body(client.get(missing), 404)
    body(client.get(f"{missing}/audit"), 404)
    body(client.get("/orders/2147483647"), 404)
    replenish(client, "east", sku, 5)
    path = place(client, units(sku, 3))
    valid = units(sku, 1, "east")
    for endpoint in ("/replenishments", f"{path}/ship", f"{path}/return"):
        body(client.post(endpoint, json=valid), 422)
        for quantity in (0, True, 1.5, "2", 1_000_001):
            body(post(client, endpoint, {**valid, "quantity": quantity}), 422)
    for invalid in ([], [units(sku, 1), units(sku, 2)], [units(sku, 0)]):
        body(post(client, "/orders", {"items": invalid}), 422)
    body(post(client, "/replenishments", units(sku, 1, "bad/warehouse")), 422)
    body(
        client.post(
            "/orders",
            content="{",
            headers={"Content-Type": "application/json", "Idempotency-Key": sku},
        ),
        422,
    )
    assert body(client.get(path), 200) == order(path, line(sku, 3, 0, allocation("east", 3)))
    assert_position(
        client, "east", sku, 2, 3, movement("replenished", 5), movement("reserved", -3, 3, path)
    )
