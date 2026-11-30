"""Watch public OKX tickers and fire price alerts.

One background thread polls the last price of every instrument that has an
active alert (about once a second, nothing when there are no alerts) and
compares it with the previous poll. Crossing conditions need a previous price
on the other side of the level, so an alert never fires from a price seen
before it was created. Triggers are written to the alert log, which browsers
poll; alerts keep firing while no browser is open.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

CONDITIONS = ('crossing', 'crossing_up', 'crossing_down', 'greater_than', 'less_than')
TRIGGERS = ('once', 'every')
# "Every time" re-arms after this many seconds, like TradingView's "Once per minute".
REARM_SECONDS = 60
logger = logging.getLogger(__name__)


def fetch_okx_last(inst_id: str) -> float:
    request = Request(f'https://www.okx.com/api/v5/market/ticker?instId={quote(inst_id)}',
                      headers={'User-Agent': 'SilverResearch/1.0'})
    with urlopen(request, timeout=4) as response:
        payload = json.load(response)
    if str(payload.get('code')) != '0' or not payload.get('data') or payload['data'][0].get('instId') != inst_id:
        raise ValueError(f'OKX has no ticker for {inst_id}')
    price = float(payload['data'][0]['last'])
    if not math.isfinite(price) or price <= 0:
        raise ValueError('Invalid OKX price')
    return price


def crossed(condition: str, level: float, previous: float | None, price: float) -> bool:
    if condition == 'greater_than':
        return price > level
    if condition == 'less_than':
        return price < level
    if previous is None:
        return False
    up = previous < level <= price
    down = previous > level >= price
    return {'crossing': up or down, 'crossing_up': up, 'crossing_down': down}[condition]


class AlertService:
    def __init__(self, store, fetch=fetch_okx_last, clock=time.time, interval: float = 1.0):
        self.store, self.fetch, self.clock, self.interval = store, fetch, clock, interval
        self.lock = threading.Lock()
        self.prices: dict[str, tuple[float, float]] = {}   # inst_id -> (price, checked_at)
        self.alerts: list[dict] | None = None
        self.loaded_at = 0.
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread: threading.Thread | None = None
        self.error: str | None = None

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop.clear()
        self.thread = threading.Thread(target=self._loop, name='price-alerts', daemon=True)
        self.thread.start()

    def shutdown(self) -> None:
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=5)

    def changed(self) -> None:
        """Reload alerts on the next check (after a create, edit or delete)."""
        with self.lock:
            self.alerts = None
        self.wake.set()

    def price(self, inst_id: str) -> float:
        """Latest price, fetched now if the watcher has none that is recent."""
        with self.lock:
            cached = self.prices.get(inst_id)
        if cached and self.clock()-cached[1] < 5:
            return cached[0]
        price = self.fetch(inst_id)
        with self.lock:
            self.prices.setdefault(inst_id, (price, self.clock()))
        return price

    def _loop(self) -> None:
        while not self.stop.is_set():
            try:
                busy = self.check()
                self.error = None
            except Exception as error:   # Keep watching after database or network errors.
                busy = True
                self.error = str(error)
                logger.warning('Price alert check failed: %s', error)
            self.wake.wait(self.interval if busy else 5)
            self.wake.clear()

    def check(self) -> bool:
        """Evaluate every active alert once; returns whether any alert is active."""
        now = self.clock()
        with self.lock:
            if self.alerts is None or now-self.loaded_at > 30:
                self.alerts = self.store.active()
                self.loaded_at = now
            alerts = list(self.alerts)
        if not alerts:
            return False
        fired = False
        for inst_id in sorted({alert['instId'] for alert in alerts}):
            try:
                price = self.fetch(inst_id)
            except (OSError, ValueError, KeyError) as error:
                self.error = str(error)
                continue
            with self.lock:
                previous, seen = self.prices.get(inst_id, (None, 0.))
                self.prices[inst_id] = (price, now)
            # A crossing needs a recent previous price; an old one could invent a move.
            if now-seen > 10:
                previous = None
            for alert in alerts:
                if alert['instId'] != inst_id:
                    continue
                if alert['expiresAt'] and now >= alert['expiresAt']:
                    self.store.expire(alert['id'])
                    fired = True
                    continue
                if alert['trigger'] == 'every' and alert['triggeredAt'] and now-alert['triggeredAt'] < REARM_SECONDS:
                    continue
                if crossed(alert['condition'], alert['price'], previous, price):
                    status = 'triggered' if alert['trigger'] == 'once' else 'active'
                    self.store.record_trigger(alert, price, int(now), status)
                    fired = True
        if fired:
            self.changed()
        return True
