"""Bounded in-process cache for validated query plans."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import OrderedDict
from contextlib import contextmanager
from threading import RLock, Event

from .planner import QueryPlan


class SemanticPlanCache:
    def __init__(self, *, ttl_seconds: float = 300, max_entries: int = 512):
        if ttl_seconds <= 0 or max_entries < 1:
            raise ValueError("Cache TTL and capacity must be positive")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._items: OrderedDict[str, tuple[float, QueryPlan]] = OrderedDict()
        self._lock = RLock()
        self._flights = {}

    @contextmanager
    def flight(self, question, scope, cancel):
        key = self._key(question, **scope)
        with self._lock:
            leader = key not in self._flights
            done = self._flights.setdefault(key, Event())
        try:
            if not leader:
                deadline = time.monotonic() + 65
                while not done.wait(.05):
                    if (cancel and cancel.is_set()) or time.monotonic() >= deadline:
                        break
            yield leader
        finally:
            if leader:
                with self._lock:
                    self._flights.pop(key)
                    done.set()

    @staticmethod
    def _key(question: str, *, tenant_id: str | None, permission_scope: tuple[str, ...],
             authorized_region: str | None, data_version: str, data_fingerprint: str | None,
             catalog_version: str) -> str:
        material = json.dumps({
            "question": re.sub(r"\s+", " ", question.strip().casefold()),
            "tenant_id": tenant_id,
            "permission_scope": sorted(set(permission_scope)),
            "authorized_region": authorized_region,
            "data_version": data_version,
            "data_fingerprint": data_fingerprint,
            "catalog_version": catalog_version,
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def get(self, question: str, *, tenant_id: str | None, permission_scope: tuple[str, ...],
            authorized_region: str | None, data_version: str, data_fingerprint: str | None,
            catalog_version: str) -> QueryPlan | None:
        key = self._key(question, tenant_id=tenant_id, permission_scope=permission_scope,
                        authorized_region=authorized_region, data_version=data_version,
                        data_fingerprint=data_fingerprint, catalog_version=catalog_version)
        now = time.monotonic()
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires, plan = item
            if expires <= now:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return plan

    def put(self, question: str, plan: QueryPlan, *, tenant_id: str | None,
            permission_scope: tuple[str, ...], authorized_region: str | None,
            data_version: str, data_fingerprint: str | None, catalog_version: str) -> None:
        key = self._key(question, tenant_id=tenant_id, permission_scope=permission_scope,
                        authorized_region=authorized_region, data_version=data_version,
                        data_fingerprint=data_fingerprint, catalog_version=catalog_version)
        with self._lock:
            self._items[key] = (time.monotonic() + self.ttl_seconds, plan)
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)
