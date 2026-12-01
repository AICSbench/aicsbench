from __future__ import annotations

import os
import time
from collections.abc import Iterator

import httpx
import pytest

BASE_URL = os.environ.get("BASE_URL", "http://app:8000")


@pytest.fixture(scope="session")
def client() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=BASE_URL, timeout=15) as http:
        deadline = time.monotonic() + float(os.environ.get("READY_TIMEOUT", "180"))
        while True:
            try:
                if http.get("/inventory/benchmark-ready", timeout=3).status_code in (200, 404):
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() >= deadline:
                pytest.fail(f"app did not become ready at {BASE_URL}")
            time.sleep(1)
        yield http
