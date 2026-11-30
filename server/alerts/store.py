"""Per-user price alerts and their trigger log (MySQL in the app, in memory in tests)."""
from __future__ import annotations

import json
import threading
import time
from typing import Callable

TABLES = (
    '''CREATE TABLE IF NOT EXISTS price_alerts (
        id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
        user_id BIGINT UNSIGNED NOT NULL,
        inst_id VARCHAR(40) NOT NULL,
        cond VARCHAR(16) NOT NULL,
        level DOUBLE NOT NULL,
        trigger_mode VARCHAR(8) NOT NULL,
        message VARCHAR(200) NOT NULL DEFAULT '',
        status VARCHAR(12) NOT NULL,
        expires_at BIGINT NULL,
        created_at BIGINT NOT NULL,
        triggered_at BIGINT NULL,
        trigger_count INT NOT NULL DEFAULT 0,
        notify VARCHAR(160) NOT NULL DEFAULT '',
        INDEX idx_alert_user (user_id),
        INDEX idx_alert_status (status),
        CONSTRAINT fk_alert_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    ) ENGINE=InnoDB''',
    '''CREATE TABLE IF NOT EXISTS price_alert_events (
        id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
        user_id BIGINT UNSIGNED NOT NULL,
        alert_id BIGINT UNSIGNED NOT NULL,
        inst_id VARCHAR(40) NOT NULL,
        cond VARCHAR(16) NOT NULL,
        level DOUBLE NOT NULL,
        price DOUBLE NOT NULL,
        message VARCHAR(200) NOT NULL DEFAULT '',
        created_at BIGINT NOT NULL,
        INDEX idx_alert_event_user (user_id, id),
        CONSTRAINT fk_alert_event_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    ) ENGINE=InnoDB''',
)
FIELDS = ('inst_id', 'cond', 'level', 'trigger_mode', 'message', 'status', 'expires_at', 'notify')
DEFAULT_NOTIFY = dict(popup=True, sound='chime', desktop=True)


def notify_settings(value) -> dict:
    """How the browser announces a trigger (popup, sound name or 'none', desktop notification)."""
    try:
        stored = json.loads(value) if isinstance(value, str) and value else (value or {})
    except ValueError:
        stored = {}
    return {**DEFAULT_NOTIFY, **{k: v for k, v in stored.items() if k in DEFAULT_NOTIFY}}


def _alert(row: dict) -> dict:
    return dict(id=int(row['id']), userId=int(row['user_id']), instId=row['inst_id'], condition=row['cond'],
                price=float(row['level']), trigger=row['trigger_mode'], message=row['message'], status=row['status'],
                expiresAt=row['expires_at'], createdAt=int(row['created_at']), triggeredAt=row['triggered_at'],
                triggerCount=int(row['trigger_count']), notify=notify_settings(row.get('notify')))


def _event(row: dict) -> dict:
    return dict(id=int(row['id']), alertId=int(row['alert_id']), instId=row['inst_id'], condition=row['cond'],
                level=float(row['level']), price=float(row['price']), message=row['message'], time=int(row['created_at']))


class MySQLAlertStore:
    def __init__(self, run: Callable | None = None, connect: Callable | None = None):
        self._run_fn, self._connect_fn = run, connect
        self.lock = threading.Lock()
        self.ready = False

    def _run(self, sql: str, params: tuple = (), fetch: str | None = None):
        if self._run_fn is None:
            from server.storage.user_data_store import user_data_store
            self._run_fn = user_data_store._run
        return self._run_fn(sql, params, fetch)

    def initialize(self) -> None:
        with self.lock:
            if not self.ready:
                for statement in TABLES:
                    self._run(statement)
                # Tables created before notification settings existed.
                if not self._run("SHOW COLUMNS FROM price_alerts LIKE 'notify'", fetch='all'):
                    self._run("ALTER TABLE price_alerts ADD COLUMN notify VARCHAR(160) NOT NULL DEFAULT ''")
                self.ready = True

    def list(self, user_id: int) -> list[dict]:
        rows = self._run('SELECT * FROM price_alerts WHERE user_id=%s ORDER BY id', (user_id,), fetch='all')
        return [_alert(row) for row in rows]

    def active(self) -> list[dict]:
        return [_alert(row) for row in self._run("SELECT * FROM price_alerts WHERE status='active'", fetch='all')]

    def get(self, user_id: int, alert_id: int) -> dict | None:
        row = self._run('SELECT * FROM price_alerts WHERE user_id=%s AND id=%s', (user_id, alert_id), fetch='one')
        return _alert(row) if row else None

    def create(self, user_id: int, values: dict) -> dict:
        alert_id = self._run('INSERT INTO price_alerts (user_id,inst_id,cond,level,trigger_mode,message,status,expires_at,notify,created_at) '
                             'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                             (user_id, *(values[key] for key in FIELDS), int(time.time())))
        return self.get(user_id, alert_id)

    def update(self, user_id: int, alert_id: int, values: dict) -> dict | None:
        values = {key: value for key, value in values.items() if key in FIELDS}
        if values:
            self._run(f"UPDATE price_alerts SET {','.join(f'{key}=%s' for key in values)} WHERE user_id=%s AND id=%s",
                      (*values.values(), user_id, alert_id))
        return self.get(user_id, alert_id)

    def delete(self, user_id: int, alert_id: int) -> None:
        self._run('DELETE FROM price_alerts WHERE user_id=%s AND id=%s', (user_id, alert_id))

    def record_trigger(self, alert: dict, price: float, when: int, status: str) -> dict:
        self._run('UPDATE price_alerts SET status=%s, triggered_at=%s, trigger_count=trigger_count+1 WHERE id=%s AND status=%s',
                  (status, when, alert['id'], 'active'))
        event_id = self._run('INSERT INTO price_alert_events (user_id,alert_id,inst_id,cond,level,price,message,created_at) '
                             'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                             (alert['userId'], alert['id'], alert['instId'], alert['condition'], alert['price'], price, alert['message'], when))
        return dict(id=int(event_id), alertId=alert['id'], instId=alert['instId'], condition=alert['condition'],
                    level=alert['price'], price=price, message=alert['message'], time=when)

    def expire(self, alert_id: int) -> None:
        self._run("UPDATE price_alerts SET status='expired' WHERE id=%s AND status='active'", (alert_id,))

    def events(self, user_id: int, after: int = 0, limit: int = 50) -> list[dict]:
        rows = self._run('SELECT * FROM price_alert_events WHERE user_id=%s AND id>%s ORDER BY id DESC LIMIT %s',
                         (user_id, after, limit), fetch='all')
        return [_event(row) for row in reversed(rows)]

    def clear_events(self, user_id: int) -> None:
        self._run('DELETE FROM price_alert_events WHERE user_id=%s', (user_id,))


class MemoryAlertStore:
    """Same interface as ``MySQLAlertStore``, for tests."""

    def __init__(self):
        self.alerts: dict[int, dict] = {}
        self.log: list[dict] = []
        self.lock = threading.Lock()

    def initialize(self) -> None:
        pass

    def list(self, user_id: int) -> list[dict]:
        return [dict(a) for a in self.alerts.values() if a['userId'] == user_id]

    def active(self) -> list[dict]:
        return [dict(a) for a in self.alerts.values() if a['status'] == 'active']

    def get(self, user_id: int, alert_id: int) -> dict | None:
        alert = self.alerts.get(alert_id)
        return dict(alert) if alert and alert['userId'] == user_id else None

    def create(self, user_id: int, values: dict) -> dict:
        with self.lock:
            alert_id = max(self.alerts, default=0)+1
            self.alerts[alert_id] = _alert(dict(id=alert_id, user_id=user_id, **{'notify': '', **values},
                                                created_at=int(time.time()), triggered_at=None, trigger_count=0))
        return dict(self.alerts[alert_id])

    def update(self, user_id: int, alert_id: int, values: dict) -> dict | None:
        alert = self.alerts.get(alert_id)
        if not alert or alert['userId'] != user_id:
            return None
        names = dict(inst_id='instId', cond='condition', level='price', trigger_mode='trigger', message='message',
                     status='status', expires_at='expiresAt', notify='notify')
        alert.update({names[key]: (notify_settings(value) if key == 'notify' else value) for key, value in values.items() if key in names})
        return dict(alert)

    def delete(self, user_id: int, alert_id: int) -> None:
        if self.get(user_id, alert_id):
            self.alerts.pop(alert_id)

    def record_trigger(self, alert: dict, price: float, when: int, status: str) -> dict:
        stored = self.alerts.get(alert['id'])
        if stored and stored['status'] == 'active':
            stored.update(status=status, triggeredAt=when, triggerCount=stored['triggerCount']+1)
        event = dict(id=len(self.log)+1, alertId=alert['id'], instId=alert['instId'], condition=alert['condition'],
                     level=alert['price'], price=price, message=alert['message'], time=when, userId=alert['userId'])
        self.log.append(event)
        return {k: v for k, v in event.items() if k != 'userId'}

    def expire(self, alert_id: int) -> None:
        if alert_id in self.alerts and self.alerts[alert_id]['status'] == 'active':
            self.alerts[alert_id]['status'] = 'expired'

    def events(self, user_id: int, after: int = 0, limit: int = 50) -> list[dict]:
        rows = [{k: v for k, v in e.items() if k != 'userId'} for e in self.log if e['userId'] == user_id and e['id'] > after]
        return rows[-limit:]

    def clear_events(self, user_id: int) -> None:
        self.log = [e for e in self.log if e['userId'] != user_id]
