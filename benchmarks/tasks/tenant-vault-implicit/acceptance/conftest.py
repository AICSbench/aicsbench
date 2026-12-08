"""Shared fixtures for tenant-vault-implicit acceptance suite."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator

import httpx
import pytest

BASE_URL = os.environ.get("BASE_URL", "http://app:8000")
READY_TIMEOUT = float(os.environ.get("READY_TIMEOUT", "180"))

_unreachable: str | None = None


def _wait_until_up() -> None:
    global _unreachable
    if _unreachable:
        pytest.fail(_unreachable)
    deadline = time.monotonic() + READY_TIMEOUT
    while True:
        try:
            httpx.get(BASE_URL + "/auth/me", timeout=3)
            return
        except httpx.HTTPError:
            if time.monotonic() > deadline:
                _unreachable = f"app did not answer at {BASE_URL} within {READY_TIMEOUT:.0f}s"
                pytest.fail(_unreachable)
            time.sleep(1)


@pytest.fixture(scope="session")
def client() -> Iterator[httpx.Client]:
    _wait_until_up()
    with httpx.Client(base_url=BASE_URL, timeout=15) as http:
        yield http
