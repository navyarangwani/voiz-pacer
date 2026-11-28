"""Bounded cohorts let planned ECS replacements make progress on a busy trunk."""
import asyncio
import json
import logging
import time
from urllib.request import Request, urlopen


class TaskProtection:
    def __init__(self, agent_uri, monotonic=time.monotonic):
        self.url = agent_uri.rstrip("/") + "/task-protection/v1/state"
        self.monotonic = monotonic
        self.lock = asyncio.Lock()
        self.active = 0
        self.accept_until = 0

    def _request(self, enabled):
        payload = {"ProtectionEnabled": enabled}
        if enabled:
            payload["ExpiresInMinutes"] = 15
        req = Request(self.url, data=json.dumps(payload).encode(), method="PUT",
                      headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=2) as response:
            if json.load(response).get("protection", {}).get("ProtectionEnabled") is not enabled:
                raise RuntimeError("ECS did not confirm the requested protection state")

    async def _set(self, enabled):
        # Retain the lock until the agent request settles even during cancellation.
        request = asyncio.create_task(asyncio.to_thread(self._request, enabled))
        try:
            await asyncio.shield(request)
        except asyncio.CancelledError:
            await request
            raise

    async def acquire(self):
        async with self.lock:
            if self.active and self.monotonic() >= self.accept_until:
                return False
            if not self.active:
                await self._set(True)
                # 2 min intake + 1 min claim lease + 10 min call fits the 15 min TTL.
                self.accept_until = self.monotonic() + 120
            self.active += 1
            return True

    async def release(self):
        async with self.lock:
            self.active -= 1
            if not self.active:
                try:
                    await self._set(False)
                except Exception:
                    logging.getLogger("pacer.protection").error("event=unprotect_failed")
