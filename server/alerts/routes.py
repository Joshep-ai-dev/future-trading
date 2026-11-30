"""Price alert API. Alerts belong to the signed-in user; they never place orders."""
from __future__ import annotations

import json
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from server.alerts.service import AlertService
from server.alerts.store import MySQLAlertStore

router = APIRouter(prefix='/api/alerts')
alert_store = MySQLAlertStore()
alert_service = AlertService(alert_store)
MAX_ALERTS = 100
INSTRUMENT = r'^[A-Z0-9]{1,15}-[A-Z0-9]{1,10}-SWAP$'
Condition = Literal['crossing', 'crossing_up', 'crossing_down', 'greater_than', 'less_than']


class Notify(BaseModel):
    model_config = ConfigDict(extra='forbid')
    popup: bool = True
    sound: Literal['none', 'chime', 'bell', 'alarm'] = 'chime'
    desktop: bool = True


class AlertRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    inst_id: str = Field(pattern=INSTRUMENT)
    condition: Condition = 'crossing'
    price: float = Field(gt=0, allow_inf_nan=False)
    trigger: Literal['once', 'every'] = 'once'
    message: str = Field(default='', max_length=200)
    expires_at: int | None = Field(default=None, ge=0)
    notify: Notify = Notify()


class AlertUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['active', 'paused'] | None = None
    condition: Condition | None = None
    price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    trigger: Literal['once', 'every'] | None = None
    message: str | None = Field(default=None, max_length=200)
    expires_at: int | None = Field(default=None, ge=0)
    notify: Notify | None = None


def _user(request: Request) -> int:
    alert_store.initialize()
    return int(request.state.user['id'])


def _future(expires_at: int | None) -> None:
    if expires_at is not None and expires_at <= time.time():
        raise HTTPException(status_code=400, detail='Choose an expiration in the future')


@router.get('')
def list_alerts(request: Request, after: int = Query(0, ge=0)):
    user = _user(request)
    return dict(alerts=alert_store.list(user), events=alert_store.events(user, after),
                watcherError=alert_service.error, checkedAt=int(time.time()))


@router.post('')
def create_alert(parameters: AlertRequest, request: Request):
    user = _user(request)
    _future(parameters.expires_at)
    if len(alert_store.list(user)) >= MAX_ALERTS:
        raise HTTPException(status_code=400, detail=f'You can keep up to {MAX_ALERTS} alerts; delete some first')
    try:
        alert_service.price(parameters.inst_id)   # Rejects instruments OKX does not list.
    except (OSError, ValueError, KeyError) as error:
        raise HTTPException(status_code=400, detail=f'Price for {parameters.inst_id} is unavailable: {error}') from error
    alert = alert_store.create(user, dict(inst_id=parameters.inst_id, cond=parameters.condition, level=parameters.price,
                                          trigger_mode=parameters.trigger, message=parameters.message.strip(),
                                          status='active', expires_at=parameters.expires_at,
                                          notify=json.dumps(parameters.notify.model_dump())))
    alert_service.changed()
    return alert


@router.patch('/{alert_id}')
def update_alert(alert_id: int, parameters: AlertUpdate, request: Request):
    user = _user(request)
    changes = parameters.model_dump(exclude_unset=True)
    if 'expires_at' in changes:
        _future(changes['expires_at'])
    names = dict(condition='cond', price='level', trigger='trigger_mode', message='message', status='status',
                 expires_at='expires_at', notify='notify')
    values = {names[key]: (value.strip() if key == 'message' else json.dumps(value) if key == 'notify' else value)
              for key, value in changes.items()}
    if not alert_store.get(user, alert_id):
        raise HTTPException(status_code=404, detail='Alert not found')
    alert = alert_store.update(user, alert_id, values)
    alert_service.changed()
    return alert


@router.delete('/events')
def clear_alert_log(request: Request):
    alert_store.clear_events(_user(request))
    return dict(ok=True)


@router.delete('/{alert_id}')
def delete_alert(alert_id: int, request: Request):
    alert_store.delete(_user(request), alert_id)
    alert_service.changed()
    return dict(ok=True)
