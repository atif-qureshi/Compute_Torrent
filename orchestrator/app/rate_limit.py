"""Slow down password guessing. Counts live in memory, for one coordinator process."""
import ipaddress
import math
import time
from collections import deque
from typing import Callable, Iterable, Optional


class AttemptLimiter:
    """Blocks a key after `limit` failures within `window` seconds."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float] = time.monotonic, max_keys: int = 20_000):
        self.limit = limit
        self.window = window
        self.clock = clock
        self.max_keys = max_keys
        self._failures: dict[str, deque] = {}

    def _recent(self, key: str) -> Optional[deque]:
        failures = self._failures.get(key)
        if failures is None:
            return None
        oldest = self.clock() - self.window
        while failures and failures[0] <= oldest:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return None
        return failures

    def retry_after(self, key: str) -> int:
        """Seconds until the key may try again; 0 when it may try now."""
        failures = self._recent(key)
        if failures is None or len(failures) < self.limit:
            return 0
        return max(1, math.ceil(failures[0] + self.window - self.clock()))

    def fail(self, key: str) -> None:
        if key not in self._failures and len(self._failures) >= self.max_keys:
            for known in list(self._failures):
                self._recent(known)
            while len(self._failures) >= self.max_keys:
                self._failures.pop(next(iter(self._failures)))
        self._failures.setdefault(key, deque()).append(self.clock())

    def clear(self, key: str) -> None:
        self._failures.pop(key, None)


class Quota(AttemptLimiter):
    """Allows `limit` actions within `window` seconds for each key. A limit of 0 turns it off."""

    def take(self, *keys: str) -> int:
        """Count one action for every key, or return the seconds to wait and count nothing."""
        if not self.limit:
            return 0
        wait = max(self.retry_after(key) for key in keys)
        if not wait:
            for key in keys:
                self.fail(key)
        return wait


class BodyLimit:
    """Refuses request bodies that are too large, before anything stores or parses them."""

    def __init__(self, app, default: int, paths: dict[str, int]):
        self.app, self.default, self.paths = app, default, paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = self.paths.get(scope["path"].rstrip("/"), self.default)
        stated = dict(scope["headers"]).get(b"content-length", b"")
        if stated.isdigit() and int(stated) > limit:
            return await self._refuse(send)
        received, refused, started = 0, False, False

        async def counted():
            nonlocal received, refused
            message = await receive()
            received += len(message.get("body") or b"")
            if received > limit:
                refused = True
                return {"type": "http.disconnect"}
            return message

        async def guarded(message):
            nonlocal started
            if refused and not started:
                return  # The application's answer to the cut-off body; ours follows.
            started = True
            await send(message)

        try:
            await self.app(scope, counted, guarded)
        except Exception:
            if not refused or started:
                raise
        if refused and not started:
            await self._refuse(send)

    @staticmethod
    async def _refuse(send):
        body = b'{"detail":"The request is too large"}'
        await send({"type": "http.response.start", "status": 413, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})


def client_address(request) -> str:
    """The address of the person signing in.

    The web portals sign people in from the server side and name the person's address in a
    header. Only a local or private caller may do that. A forged header can at most avoid
    the per-address limits; the per-account limit still counts every attempt.
    """
    peer = request.client.host if request.client else ""
    try:
        if ipaddress.ip_address(peer).is_private:
            return str(ipaddress.ip_address(request.headers.get("x-ct-client-address", "").strip()))
    except ValueError:
        pass
    return peer or "unknown"


class LoginGuard:
    """Limits guesses per account and address, per account, and per address.

    The account-wide limit is higher. It stops guesses spread over many addresses
    without letting one stranger lock somebody out with a few wrong passwords.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        window = 15 * 60
        self.pair = AttemptLimiter(10, window, clock)
        self.account = AttemptLimiter(50, window, clock)
        self.address = AttemptLimiter(200, window, clock)

    def _checks(self, account: str, address: str) -> Iterable[tuple[AttemptLimiter, str]]:
        return ((self.pair, f"{account}|{address}"), (self.account, account), (self.address, address))

    def retry_after(self, account: str, address: str) -> int:
        return max(limiter.retry_after(key) for limiter, key in self._checks(account, address))

    def fail(self, account: str, address: str) -> None:
        for limiter, key in self._checks(account, address):
            limiter.fail(key)

    def succeed(self, account: str, address: str) -> None:
        self.pair.clear(f"{account}|{address}")
        self.account.clear(account)
