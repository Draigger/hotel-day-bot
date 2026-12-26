"""Small, careful client for the hotel API: rate limited, retrying, fully logged."""
import json
import os
import threading
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body


class HotelApi:
    def __init__(self, log_path=None, per_second=4.0):
        self.http = httpx.Client(
            timeout=8,
            headers={"Authorization": f"Bearer {os.environ['HOTEL_API_KEY']}"},
        )
        self.base = os.environ["HOTEL_BASE_URL"].rstrip("/")
        self.gap = 1 / per_second
        self.next_slot = 0.0
        self.lock = threading.Lock()
        if log_path:
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        self.log = open(log_path, "a", encoding="utf-8") if log_path else None

    def _wait_turn(self):
        with self.lock:
            slot = max(time.monotonic(), self.next_slot)
            self.next_slot = slot + self.gap
        time.sleep(max(0, slot - time.monotonic()))

    def _record(self, **row):
        if self.log:
            with self.lock:
                self.log.write(json.dumps({"real": time.time(), **row}, ensure_ascii=False) + "\n")
                self.log.flush()

    def call(self, method, path, body=None, tries=4):
        """Retries timeouts, 429 and 5xx. Any other error is raised at once."""
        error = None
        for attempt in range(tries):
            self._wait_turn()
            try:
                r = self.http.request(method, self.base + path, json=body)
            except httpx.TransportError as e:
                error = ApiError(0, repr(e))
                self._record(method=method, path=path, body=body, status=0, error=repr(e))
                time.sleep(0.5 * 2**attempt)
                continue
            try:
                data = r.json()
            except ValueError:
                data = {"_not_json": r.text[:500]}
            self._record(method=method, path=path, body=body, status=r.status_code, answer=data)
            if r.status_code < 400 and "_not_json" not in data:
                return data
            error = ApiError(r.status_code, data)
            if r.status_code != 429 and 400 <= r.status_code < 500:
                raise error
            try:
                pause = float(r.headers.get("Retry-After", 0.5 * 2**attempt))
            except ValueError:
                pause = 1
            time.sleep(min(pause, 5))
        raise error

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, **body):
        return self.call("POST", path, body)
