"""Local CSV price API."""
from datetime import date, timedelta
from typing import Literal
from contextlib import asynccontextmanager
from queue import Queue
import asyncio
import threading
import time
from threading import Thread
import json
import logging
import os
import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from server.market.data import load_bars, load_chart_bars, TIMEFRAMES
from server.market.live_quote import silver_quote
from server.market.online_analysis import router as online_analysis_router
from server.forecast_research import ForecastRequest, run_forecast_test
from server.forecast_live import LiveForecaster
from server.forecast_forward import ForwardForecastRequest, issue_forward_forecast, observed_outcome
from server.forecast_models import TrainForecastRequest, train_saved_model, list_models, load_model, delete_model
from server.strategies.strategy import BacktestRequest
from server.strategies.bb_reversal_adapter import run_bb_reversal_backtest
from server.strategies.registry import STRATEGIES, get_strategy
from server.market.market_refresh import refresh_service
from server.market.history_backfill import history_backfill
from server.storage.user_data_store import user_data_store
from server.alerts.routes import router as alerts_router, alert_service, alert_store
from server.exchanges.live_exchange import OrderStepError, safe_exchange_error
from server.core.workspaces import WorkspaceRegistry
from server.storage.credential_store import credential_store
from server.core.serialization import optional_volume
from server.strategies.fine_tuning import fine_tune
from server.market.orderflow_recorder import orderflow_service
from server.news.routes import router as news_router
from server.strategies.lab_routes import router as lab_router
from server.news.service import news_service
from server.storage.auth_store import SESSION_DAYS, auth_store

workspaces = WorkspaceRegistry(user_data_store)
live_forecaster = LiveForecaster(lambda: load_chart_bars('1m', 'xag'), workspaces.minute_feed)


def bind_forecast_owner(parameters, request: Request):
    """The forecast filter may only read the signed-in user's own saved models."""
    if getattr(parameters, 'adx_supertrend', None) is not None:
        parameters.adx_supertrend = {**parameters.adx_supertrend, 'forecast_owner': int(request.state.user['id'])}
    return parameters


def require_trading_strategy():
    if not STRATEGIES:
        raise HTTPException(status_code=409, detail='No trading strategies are configured. Add a new strategy before starting a backtest or automated trading.')


def workspace(request: Request):
    """The signed-in user's isolated paper, exchange and live-bot services."""
    return workspaces.get(int(request.state.user['id']))

@asynccontextmanager
async def lifespan(app):
    auth_store.initialize()
    if auth_store.available():
        try:
            user_data_store.initialize()
            workspaces.restore_running()
            alert_store.initialize()
            alert_service.start()
        except Exception:
            logging.getLogger(__name__).exception('User data storage is unavailable')
    refresh_service.start()
    orderflow_service.start()
    news_service.start()
    try:
        yield
    finally:
        alert_service.shutdown()
        news_service.shutdown()
        orderflow_service.shutdown()
        await workspaces.shutdown()
        from server.market.okx_public_stream import okx_public_stream
        await okx_public_stream.close()
        from server.market.public_stream import public_streams
        await public_streams.close()
        history_backfill.shutdown()
        refresh_service.shutdown()


app = FastAPI(title='Silver Price Research', lifespan=lifespan)
app.include_router(news_router)
app.include_router(alerts_router)
app.include_router(online_analysis_router)
app.include_router(lab_router)
app.add_middleware(GZipMiddleware, minimum_size=1000)
logger = logging.getLogger(__name__)
AUTH_COOKIE = 'silver_session'
TRADER_PATHS = ('/api/exchange/connect', '/api/exchange/disconnect', '/api/exchange/reconnect',
                '/api/exchange/forget', '/api/exchange/order', '/api/exchange/cancel', '/api/exchange/close', '/api/exchange/protection',
                '/api/exchange/auto/', '/api/paper/start', '/api/paper/speed', '/api/paper/pause',
                '/api/paper/resume', '/api/paper/manual/', '/api/profiles', '/api/market-refresh', '/api/market-backfill',
                '/api/news/refresh')


@app.middleware('http')
async def authenticated_api(request: Request, call_next):
    path = request.url.path
    public_auth = path in ('/api/auth/me', '/api/auth/sign-up', '/api/auth/sign-in', '/api/auth/sign-out')
    if not path.startswith('/api/') or path == '/api/health' or public_auth:
        return await call_next(request)
    if not auth_store.available():
        return JSONResponse({'detail': auth_store.startup_error or 'Configure MySQL in .env and restart the backend.'}, status_code=503)
    try:
        user = auth_store.user_for_token(request.cookies.get(AUTH_COOKIE))
    except Exception:
        return JSONResponse({'detail': 'The account database is unavailable.'}, status_code=503)
    if not user:
        return JSONResponse({'detail': 'Sign in to continue.'}, status_code=401)
    if request.method != 'GET' and any(path == prefix or path.startswith(prefix) for prefix in TRADER_PATHS) and user['level'] not in ('trader', 'admin'):
        return JSONResponse({'detail': 'Trader account level required.'}, status_code=403)
    request.state.user = user
    return await call_next(request)


class SignUpRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=5, max_length=254, pattern=r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
    display_name: str = Field(min_length=2, max_length=80)
    password: str = Field(min_length=10, max_length=128)


class SignInRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class AccountLevelRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    level: Literal['viewer','trader','admin']


def set_auth_cookie(response: Response, token: str) -> None:
    response.set_cookie(AUTH_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite='strict', secure=os.getenv('SILVER_HTTPS', '').lower() == 'true')

class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    timeframe: Literal['1m', '3m', '5m', '10m', '15m', '30m', '1h', '4h', '1d'] = '1m'
    market: str = Field(default='xag', pattern=r'^(xag|stable|dataset:[a-f0-9]{64})$')


class ChartViewRequest(Parameters):
    session_id: int
    clock: float = Field(ge=0,le=4102444800)


class BBBacktestRequest(BacktestRequest):
    """Any registered strategy; the name is kept for existing routes and tests."""


class ProfileSaveRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=48)
    settings: BBBacktestRequest

    @field_validator('name')
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('Setup name cannot be blank')
        return value


class FineTuneRequest(BaseModel):
    search_method: Literal['grid','random'] = 'grid'
    validation_start: date | None = None
    forward_start: date | None = None
    model_config = ConfigDict(extra='forbid')
    settings: BBBacktestRequest


class LiveBotStartRequest(BBBacktestRequest):
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    confirmation: Literal['START LIVE STRATEGY']

@app.post('/api/chart-view')
def session_chart(parameters: ChartViewRequest, request: Request):
    ws = workspace(request)
    from server.market.chart_view import chart_view
    with ws.paper.lock:
        state = ws.paper.state
        if not state or state['startedAt'] != parameters.session_id:
            raise HTTPException(status_code=409, detail='The paper session has changed. Reload its chart.')
        replay = state.get('mode') == 'replay'
        clock = min(parameters.clock, state.get('virtualTime',0) if replay else ws.paper.now())
        snapshots = list(state.get('minuteCandles',[]))
        settings = dict(state['settings']['bb_reversal'])
    try:
        frame, _ = load_bars('1m', instrument=state['settings'].get('market', 'xag'))
        return chart_view(frame,snapshots,parameters.timeframe,clock,settings,replay)
    except (ValueError,OSError) as error:
        raise HTTPException(status_code=400,detail=str(error)) from error

@app.get('/api/health')
def health():
    return {'application': 'silver-price', 'version': 3}


@app.get('/api/auth/me')
def auth_me(request: Request):
    if not auth_store.configured():
        return {'configured': False, 'available': False, 'error': 'MySQL is not configured.', 'user': None}
    if not auth_store.available():
        return {'configured': True, 'available': False, 'error': auth_store.startup_error, 'user': None}
    return {'configured': True, 'available': True, 'error': None, 'user': auth_store.user_for_token(request.cookies.get(AUTH_COOKIE))}


@app.post('/api/auth/sign-up')
def auth_sign_up(parameters: SignUpRequest, response: Response):
    if not auth_store.available():
        raise HTTPException(status_code=503, detail=auth_store.startup_error or 'Configure MySQL in .env and restart the backend.')
    try:
        user, token = auth_store.sign_up(parameters.email, parameters.display_name, parameters.password)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    set_auth_cookie(response, token)
    return {'user': user}


@app.post('/api/auth/sign-in')
def auth_sign_in(parameters: SignInRequest, response: Response):
    if not auth_store.available():
        raise HTTPException(status_code=503, detail=auth_store.startup_error or 'Configure MySQL in .env and restart the backend.')
    try:
        user, token = auth_store.sign_in(parameters.email, parameters.password)
    except ValueError as error:
        raise HTTPException(status_code=401, detail=str(error)) from error
    set_auth_cookie(response, token)
    return {'user': user}


@app.post('/api/auth/sign-out')
def auth_sign_out(request: Request, response: Response):
    auth_store.sign_out(request.cookies.get(AUTH_COOKIE))
    response.delete_cookie(AUTH_COOKIE, samesite='strict')
    return {'signedOut': True}


@app.get('/api/auth/users')
def auth_users(request: Request):
    if request.state.user['level'] != 'admin':
        raise HTTPException(status_code=403, detail='Admin account level required.')
    return {'users': auth_store.list_users()}


@app.patch('/api/auth/users/{user_id}/level')
def auth_user_level(user_id: int, parameters: AccountLevelRequest, request: Request):
    if request.state.user['level'] != 'admin':
        raise HTTPException(status_code=403, detail='Admin account level required.')
    try:
        return {'user': auth_store.set_level(user_id, parameters.level)}
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get('/api/profiles')
def list_profiles(request: Request):
    return [profile for profile in user_data_store.list_profiles(int(request.state.user['id']))
            if profile.get('settings', {}).get('strategy', 'bb_outer_reversal') in STRATEGIES]


@app.post('/api/profiles')
def save_profile(parameters: ProfileSaveRequest, request: Request):
    return user_data_store.save_profile(int(request.state.user['id']), parameters.name.strip(),
                                        parameters.settings.model_dump(mode='json'))


@app.delete('/api/profiles')
def delete_profile(request: Request, name: str = Query(min_length=1, max_length=48)):
    if not user_data_store.delete_profile(int(request.state.user['id']), name.strip()):
        raise HTTPException(status_code=404, detail='Saved setup not found')
    return {'deleted': name.strip()}


@app.get('/api/market-status')
def market_status():
    return refresh_service.status()


class BackfillRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    days: int = Field(ge=1, le=3650)


@app.get('/api/market-backfill')
def market_backfill_status():
    return history_backfill.status()


@app.post('/api/market-backfill')
def market_backfill(parameters: BackfillRequest):
    try:
        return history_backfill.start(parameters.days)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post('/api/market-backfill/stop')
def market_backfill_stop():
    return history_backfill.stop()


@app.post('/api/market-refresh')
def market_refresh():
    return refresh_service.refresh()


@app.get('/api/paper')
def paper_status(request: Request):
    ws = workspace(request)
    return ws.paper.status()


class ExchangeConnectRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    instrument: str = Field(default='xag', min_length=1, max_length=120)
    api_key: str = Field(min_length=1,max_length=512)
    secret: str = Field(min_length=1,max_length=512)
    passphrase: str | None = Field(default=None,max_length=512)


class ExchangeOrderRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    direction: Literal['long','short']
    quantity: float = Field(gt=0,le=1e9)
    stop_price: float | None = Field(default=None,gt=0,le=1e9)
    take_profit_price: float | None = Field(default=None,gt=0,le=1e9)
    leverage: int = Field(ge=1,le=100)
    order_type: Literal['market','limit'] = 'market'
    limit_price: float | None = Field(default=None,gt=0,le=1e9)
    confirmation: Literal['PLACE LIVE ORDER']

    @model_validator(mode='after')
    def check_limit(self):
        if self.order_type == 'limit' and self.limit_price is None:
            raise ValueError('A limit order needs a limit price')
        if self.order_type == 'market' and self.limit_price is not None:
            raise ValueError('A market order cannot carry a limit price')
        if self.order_type == 'limit' and (self.stop_price is not None or self.take_profit_price is not None):
            raise ValueError('Add TP/SL after the limit order fills')
        return self


class ExchangeCancelRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    order_id: str = Field(min_length=1,max_length=120)


class ExchangeDisconnectRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    instrument: str = Field(default='xag', min_length=1, max_length=120)


class ExchangeProtectionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    side: Literal['long','short'] | None = None
    stop_price: float | None = Field(default=None,gt=0,le=1e9)
    take_profit_price: float | None = Field(default=None,gt=0,le=1e9)
    confirmation: Literal['UPDATE LIVE TPSL']


class ExchangeCloseRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    side: Literal['long','short'] | None = None
    margin_mode: Literal['isolated','cross'] | None = None
    confirmation: Literal['CLOSE LIVE POSITION']


@app.get('/api/exchange/markets')
def exchange_markets(venue: Literal['okx','htx','mexc','binance','hyperliquid']):
    from server.exchanges.market_catalog import market_catalog
    try:
        return {'markets': market_catalog(venue)}
    except Exception as error:
        raise HTTPException(status_code=502, detail=f'{venue.upper()} market discovery failed. Retry after checking exchange connectivity.') from error


@app.get('/api/exchange/quotes')
def exchange_quotes(venue: Literal['okx','htx','mexc','binance','hyperliquid']):
    from server.exchanges.market_quotes import market_quotes
    try:
        return market_quotes(venue)
    except Exception as error:
        raise HTTPException(status_code=502, detail='Market quotes are unavailable. Retrying automatically.') from error


@app.get('/api/exchange/status')
def exchange_status(request: Request):
    ws = workspace(request)
    return {'venues':ws.exchange.status(),'bot':ws.bot.status(),'savedVenues':credential_store.venues(request.state.user['id'])}


@app.post('/api/exchange/connect')
def exchange_connect(parameters: ExchangeConnectRequest, request: Request):
    ws = workspace(request)
    try:
        result = ws.exchange.connect(parameters.venue,parameters.api_key,parameters.secret,parameters.passphrase,
                                     parameters.instrument)
        credential_store.save(parameters.venue,parameters.api_key,parameters.secret,parameters.passphrase,request.state.user['id'])
        return result
    except ValueError as error:
        raise HTTPException(status_code=400,detail=str(error)) from error
    except Exception as error:
        # Exchange/library errors may echo request details. Never return credentials to the browser.
        raise HTTPException(status_code=502,detail=f'{parameters.venue.upper()} connection failed. Check API permissions, {parameters.instrument.upper()} contract access, account mode, and network availability.') from error


@app.get('/api/exchange/leverage')
def exchange_leverage(venue: Literal['okx','htx','mexc','binance','hyperliquid'], request: Request):
    from server.exchanges.leverage import leverage_profile
    try:
        return leverage_profile(workspace(request).exchange, venue)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/exchange/overview')
def exchange_overview(venue: Literal['okx','htx','mexc','binance','hyperliquid'], request: Request):
    ws = workspace(request)
    try:
        return ws.exchange.overview(venue)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


from server.exchanges.live_exchange import RateLimitedError  # noqa: E402


@app.get('/api/exchange/trade-history')
def exchange_trade_history(venue: Literal['okx','htx','mexc','binance','hyperliquid'], request: Request):
    ws = workspace(request)
    try:
        return {'trades': ws.exchange.display_read(venue, 'history', 8.0, lambda: ws.exchange.trade_history(venue))}
    except RateLimitedError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Closed trade history is unavailable from the exchange.') from error


@app.get('/api/exchange/depth')
async def exchange_depth_stream(venue: Literal['okx','htx','mexc','binance','hyperliquid'],
                                kind: Literal['orderBook','trades'], request: Request):
    """Order book or recent trades for one visible panel; the exchange is watched only while it is open."""
    ws = workspace(request)
    try:
        ws.exchange._get(venue)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return StreamingResponse(ws.streams.depth_events(venue, kind), media_type='text/event-stream',
                             headers={'Cache-Control':'no-cache', 'X-Accel-Buffering':'no'})


@app.get('/api/exchange/stream')
async def exchange_stream(venue: Literal['okx','htx','mexc','binance','hyperliquid'], request: Request):
    ws = workspace(request)
    try:
        ws.exchange._get(venue)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return StreamingResponse(ws.streams.events(venue), media_type='text/event-stream',
                             headers={'Cache-Control':'no-cache', 'X-Accel-Buffering':'no'})


@app.get('/api/exchange/candles')
def exchange_candles(venue: Literal['okx','htx','mexc','binance','hyperliquid'],
                     timeframe: Literal['1m','3m','5m','10m','15m','30m','1h','4h','1d'] = '1m',
                     before: int | None = None, recent: bool = False,
                     public_symbol: str | None = None, *, request: Request):
    public_client = None
    try:
        if public_symbol is None:
            exchange, market = workspace(request).exchange._get(venue)
        else:
            if venue != 'okx':
                raise ValueError('Public live candles are available for OKX.')
            from server.market.dataset_sync import public_exchange
            public_client = exchange = public_exchange(venue)
            market = exchange.markets.get(public_symbol)
            if not market or not market.get('swap') or not market.get('linear'):
                raise ValueError('Choose an OKX linear perpetual market.')
        durations = {'1m':60,'3m':180,'5m':300,'10m':600,'15m':900,'30m':1800,'1h':3600,'4h':14400,'1d':86400}
        supported = [key for key in durations if key in exchange.timeframes
                     and durations[key] <= durations[timeframe] and durations[timeframe] % durations[key] == 0]
        source = max(supported, key=lambda key: durations[key]) if supported else '1m'
        limit = min(500, 2 * (durations[timeframe] // durations[source])) if recent and before is None else 500
        since = None if before is None else max(0, before * 1000 - limit * durations[source] * 1000)
        if venue == 'htx' and before is not None:
            # HTX contract klines ignore `from`/`to` when `size` is present.
            # CCXT adds `size` whenever limit is supplied, so omit it for
            # backward pages and bound the request explicitly with `until`.
            candles = exchange.fetch_ohlcv(market['symbol'], source, since=since,
                                           params={'until': before * 1000 - 1})
        else:
            candles = exchange.fetch_ohlcv(market['symbol'], source, since=since, limit=limit)
            if before is not None:
                # Exchanges cap rows per request (OKX: 300) below `limit`, so a page
                # starting at `since` can stop short of `before`; continue forward
                # or the newest part of every older page would be missing.
                step = durations[source] * 1000
                for _ in range(8):
                    if not candles or candles[-1][0] + step >= before * 1000:
                        break
                    more = [row for row in exchange.fetch_ohlcv(
                        market['symbol'], source, since=candles[-1][0] + step, limit=limit)
                        if row[0] > candles[-1][0]]
                    if not more:
                        break
                    candles += more
        if before is not None:
            candles = [candle for candle in candles if candle[0] < before * 1000]
        # Exchanges apply different per-request caps (often 100-300 rows), so a
        # short page does not mean history ended. The client stops when a page
        # contains no candle older than its current boundary.
        return {'candles': candles, 'hasMore': bool(candles)}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Exchange candle history is unavailable.') from error
    finally:
        close = getattr(public_client, 'close', None)
        if callable(close):
            close()


class HistoryDownloadRequest(BaseModel):
    venue: Literal['okx','htx','mexc','binance','hyperliquid']
    symbol: str = Field(min_length=1, max_length=120)
    days: int = Field(default=7, ge=1, le=30)
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode='after')
    def valid_download_dates(self):
        from datetime import datetime, timezone
        if (self.start_date is None) != (self.end_date is None):
            raise ValueError('Choose both start and end dates')
        if self.start_date is not None:
            if self.end_date < self.start_date:
                raise ValueError('End date must be on or after start date')
            if (self.end_date-self.start_date).days >= 30:
                raise ValueError('Download up to 30 days at a time')
            if self.end_date > datetime.now(timezone.utc).date():
                raise ValueError('History dates cannot be in the future')
        return self


@app.post('/api/exchange/history/download')
def download_exchange_history(parameters: HistoryDownloadRequest, request: Request):
    from server.market.datasets import download_minutes
    try:
        exchange, market = workspace(request).exchange._get(parameters.venue)
        if market['symbol'] != parameters.symbol:
            raise ValueError('The selected market changed. Retry the download.')
        bounds = {}
        if parameters.start_date is not None:
            bounds = dict(start_ms=int(pd.Timestamp(parameters.start_date, tz='UTC').timestamp()*1000),
                          end_ms=int(pd.Timestamp(parameters.end_date+timedelta(days=1), tz='UTC').timestamp()*1000))
        return download_minutes(exchange, dict(market), parameters.venue, parameters.days, **bounds)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        import ccxt
        logging.getLogger(__name__).warning('History download failed for %s: %s', parameters.venue, safe_exchange_error(error))
        if isinstance(error, ccxt.RateLimitExceeded):
            raise HTTPException(status_code=429, detail='The exchange rate limit was reached. Wait briefly, then retry the history download.') from error
        if isinstance(error, ccxt.BadSymbol):
            raise HTTPException(status_code=400, detail='The exchange does not expose candle history for this symbol.') from error
        raise HTTPException(status_code=502, detail=f'{parameters.venue.upper()} public candle history request failed. Your account connection may still be active. Retry a shorter, recent date range.') from error


@app.get('/api/market/datasets')
def market_datasets():
    from server.market.datasets import list_datasets
    return {'datasets': list_datasets()}


class DatasetSyncRequest(BaseModel):
    market: str = Field(pattern=r'^dataset:[a-f0-9]{64}$')


class PaperMarketRequest(BaseModel):
    venue: Literal['htx','hyperliquid']
    symbol: str = Field(min_length=1, max_length=120)


@app.post('/api/market/datasets/prepare')
def prepare_paper_market(parameters: PaperMarketRequest):
    from server.market.dataset_sync import prepare_dataset
    try:
        return prepare_dataset(parameters.venue, parameters.symbol)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Could not load this public paper market. Retry when exchange history is available.') from error


@app.post('/api/market/datasets/sync')
def sync_paper_dataset(parameters: DatasetSyncRequest):
    from server.market.dataset_sync import sync_dataset
    try:
        return sync_dataset(parameters.market)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Market sync failed. Saved candles remain available; automatic sync will retry.') from error


@app.get('/api/market/datasets/export')
def export_market_dataset(market: str):
    from server.market.datasets import dataset_path
    try:
        path = dataset_path(market)
        if not path.exists():
            raise ValueError('Download this market history first')
        return FileResponse(path, media_type='text/csv', filename='market-1m-history.csv')
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post('/api/exchange/disconnect')
def exchange_disconnect(parameters: ExchangeDisconnectRequest, request: Request):
    ws = workspace(request)
    try:
        return ws.exchange.disconnect(parameters.venue)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post('/api/exchange/reconnect')
def exchange_reconnect(parameters: ExchangeDisconnectRequest, request: Request):
    ws = workspace(request)
    try:
        credentials = credential_store.load(parameters.venue,request.state.user['id'])
        return ws.exchange.connect(parameters.venue, **credentials, instrument=parameters.instrument)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Saved exchange connection failed. Check network and API access.') from error


@app.post('/api/exchange/forget')
def exchange_forget(parameters: ExchangeDisconnectRequest, request: Request):
    credential_store.delete(parameters.venue,request.state.user['id'])
    return {'message':'Saved API credentials deleted.'}


@app.post('/api/exchange/order')
def exchange_order(parameters: ExchangeOrderRequest, request: Request):
    ws = workspace(request)
    try:
        if parameters.order_type == 'limit':
            return ws.exchange.open_limit(parameters.venue,parameters.direction,parameters.quantity,
                                          parameters.limit_price,leverage=parameters.leverage)
        return ws.exchange.open_with_stop(parameters.venue,parameters.direction,parameters.quantity,
                                            parameters.stop_price,parameters.take_profit_price,
                                            leverage=parameters.leverage)
    except ValueError as error:
        raise HTTPException(status_code=400,detail=str(error)) from error
    except (OrderStepError, RuntimeError) as error:
        logger.warning('Live order failed for user %s: %s', request.state.user['id'], error)
        raise HTTPException(status_code=502,detail=f'{error} Check the exchange order and position status before retrying.') from error
    except Exception as error:
        logger.exception('Live order failed')
        raise HTTPException(status_code=502,detail=f'Live order failed ({safe_exchange_error(error)}). Check the exchange order and position status before retrying.') from error
    finally:
        ws.streams.refresh(parameters.venue)


@app.post('/api/exchange/cancel')
def exchange_cancel(parameters: ExchangeCancelRequest, request: Request):
    ws = workspace(request)
    try:
        return ws.exchange.cancel_order(parameters.venue, parameters.order_id)
    except ValueError as error:
        raise HTTPException(status_code=400,detail=str(error)) from error
    except Exception as error:
        logger.warning('Order cancel failed for user %s: %s', request.state.user['id'], error)
        raise HTTPException(status_code=502,detail=f'Cancel failed ({safe_exchange_error(error)}). Check the order at the exchange.') from error
    finally:
        ws.streams.refresh(parameters.venue)


@app.get('/api/exchange/protection')
def exchange_protection(venue: Literal['okx','htx','mexc','binance','hyperliquid'], request: Request,
                        side: Literal['long','short'] | None = None):
    return workspace(request).exchange.protection(venue, side)


@app.post('/api/exchange/protection')
def exchange_update_protection(parameters: ExchangeProtectionRequest, request: Request):
    ws = workspace(request)
    try:
        return ws.exchange.update_protection(parameters.venue, parameters.stop_price, parameters.take_profit_price, parameters.side)
    except ValueError as error:
        raise HTTPException(status_code=400,detail=str(error)) from error
    except Exception as error:
        logger.warning('TP/SL update failed for user %s: %s', request.state.user['id'], error)
        raise HTTPException(status_code=502,detail=f'{safe_exchange_error(error, 480) if not isinstance(error, OrderStepError) else error} '
                                                   'Check the position’s TP/SL orders at the exchange.') from error
    finally:
        ws.streams.refresh(parameters.venue)


@app.post('/api/exchange/close')
def exchange_close(parameters: ExchangeCloseRequest, request: Request):
    ws = workspace(request)
    try:
        return ws.exchange.close_position(parameters.venue, side=parameters.side, margin_mode=parameters.margin_mode)
    except ValueError as error:
        raise HTTPException(status_code=400,detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502,detail='Close request failed. Check the live position and open reduce-only orders at the exchange.') from error
    finally:
        ws.streams.refresh(parameters.venue)


@app.post('/api/exchange/auto/start')
def exchange_auto_start(parameters: LiveBotStartRequest, request: Request):
    require_trading_strategy()
    ws = workspace(request)
    if not get_strategy(parameters.strategy).live_supported:
        raise HTTPException(status_code=400, detail=f'{get_strategy(parameters.strategy).label} runs in backtests and paper trading only. Validate it there before live use.')
    try:
        return ws.bot.start(parameters.venue,parameters)
    except ValueError as error:
        raise HTTPException(status_code=400,detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502,detail='Could not start the live strategy. Verify exchange account state and protective-order support.') from error


@app.post('/api/exchange/auto/stop')
def exchange_auto_stop(request: Request):
    ws = workspace(request)
    return ws.bot.stop()


class PaperStartRequest(BBBacktestRequest):
    """Reuse strategy validation while excluding historical date restrictions."""
    execution_mode: Literal['manual','bot'] = 'bot'
    paper_mode: Literal['live','replay'] = 'live'
    replay_start: str | None = None
    replay_end: str | None = None
    replay_speed: float = Field(default=300,ge=1,le=10000)

    @model_validator(mode='after')
    def replay_dates(self):
        if self.execution_mode == 'manual' and self.paper_mode != 'live':
            raise ValueError('Manual paper trading requires live market prices')
        if self.paper_mode == 'replay':
            from datetime import date
            try:
                start, end = date.fromisoformat(self.replay_start or ''), date.fromisoformat(self.replay_end or '')
            except ValueError as error:
                raise ValueError('Choose valid replay start and end dates') from error
            if end < start:
                raise ValueError('Replay end date must be on or after the start date')
        return self
    @model_validator(mode='before')
    @classmethod
    def ignore_historical_dates(cls, value):
        if isinstance(value, dict):
            return {**value, 'start_date':'2000-01-01',
                    'validation_date':'2000-01-02', 'end_date':'2000-01-02'}
        return value


@app.post('/api/paper/start')
def paper_start(parameters: PaperStartRequest, request: Request):
    if parameters.execution_mode == 'bot':
        require_trading_strategy()
    bind_forecast_owner(parameters, request)
    ws = workspace(request)
    try:
        return ws.paper.begin(parameters)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/paper/market')
def paper_market_prices(market: str = Query(default='xag', pattern=r'^(xag|dataset:[a-f0-9]{64})$'), *, request: Request):
    try:
        candles = workspace(request).paper.price_minutes(market)
        now = time.time()
        return dict(candles=candles, checkedAt=now, stale=not candles or now-candles[-1]['time'] > 120)
    except Exception as error:
        raise HTTPException(status_code=502, detail='Public paper market feed unavailable. Retrying automatically.') from error


class ManualPaperOrder(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    direction: Literal['long','short']
    quantity: float = Field(gt=0, le=1e12)
    leverage: int = Field(default=1, ge=1, le=100)
    stop_price: float | None = Field(default=None, gt=0)
    take_profit_price: float | None = Field(default=None, gt=0)
    order_type: Literal['market','limit'] = 'market'
    limit_price: float | None = Field(default=None, gt=0)
    request_id: str = Field(min_length=1, max_length=80)

    @model_validator(mode='after')
    def check_limit(self):
        if (self.order_type == 'limit') != (self.limit_price is not None):
            raise ValueError('Only a limit order carries a limit price, and it needs one')
        return self


class ManualPaperProtection(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    stop_price: float | None = Field(default=None, gt=0)
    take_profit_price: float | None = Field(default=None, gt=0)


@app.get('/api/paper/manual/protection')
def read_manual_paper_protection(request: Request):
    try:
        return workspace(request).paper.manual_protection()
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post('/api/paper/manual/protection')
def update_manual_paper_protection(parameters: ManualPaperProtection, request: Request):
    try:
        return workspace(request).paper.set_manual_protection(parameters)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Could not update virtual protection. Retry when market data is available.') from error


@app.post('/api/paper/manual/order')
def manual_paper_order(parameters: ManualPaperOrder, request: Request):
    try:
        return workspace(request).paper.manual_order(parameters)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Paper order could not obtain a current exchange price. No live order is sent.') from error


@app.post('/api/paper/manual/cancel')
def manual_paper_cancel(request: Request):
    try:
        return workspace(request).paper.manual_cancel()
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post('/api/paper/manual/close')
def manual_paper_close(request: Request):
    try:
        return workspace(request).paper.manual_close()
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=502, detail='Paper close could not obtain a current exchange price. Retry when the feed recovers.') from error


class ReplaySpeed(BaseModel):
    speed: float = Field(ge=1,le=10000)


@app.post('/api/paper/speed')
def paper_speed(parameters: ReplaySpeed, request: Request):
    ws = workspace(request)
    try:
        return ws.paper.set_speed(parameters.speed)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post('/api/paper/{action}')
def paper_action(action: Literal['pause', 'resume'], request: Request):
    if action == 'resume':
        require_trading_strategy()
    ws = workspace(request)
    try:
        return ws.paper.set_running(action == 'resume')
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

@app.post('/api/analyze')
def run(parameters: Parameters):
    try:
        frame, quality = load_bars(parameters.timeframe, instrument=parameters.market)
        complete = frame.dropna(subset=['open', 'high', 'low', 'close'])
        if complete.empty:
            raise ValueError('No complete bars available for this timeframe.')
        page = candle_page(complete)
        return dict(params=parameters.model_dump(), quality=quality, candles=page['candles'],
                    history=dict(hasMore=page['hasMore'], nextBefore=page['nextBefore']),
                    asOf=int(complete.index[-1].timestamp()),
                    dataRange=dict(startDate=frame.index[0].strftime('%Y-%m-%d'),
                                   endDate=frame.index[-1].strftime('%Y-%m-%d')))
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/data-range')
def data_range(market: str = 'xag'):
    try:
        frame, _ = load_bars('1h' if market == 'stable' else '1m', instrument=market)
        complete = frame.dropna(subset=['open','high','low','close'])
        if complete.empty:
            raise ValueError('No complete market candles available')
        return dict(startDate=complete.index[0].strftime('%Y-%m-%d'),
                    endDate=complete.index[-1].strftime('%Y-%m-%d'))
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _run_backtest(parameters: BBBacktestRequest):
    frame, _ = load_bars(parameters.entry_timeframe, instrument=parameters.market)
    return run_bb_reversal_backtest(frame, parameters)


@app.post('/api/ml-directional/train')
def train_ml_directional(parameters: BBBacktestRequest):
    """Train the ML Directional walk-forward models for the chosen period and report their quality."""
    if parameters.strategy != 'ml_directional':
        raise HTTPException(status_code=400, detail='Select ML Directional to train its models.')
    from server.strategies.ml.directional import settings_from, train_blocks
    from server.strategies.strategy import seconds as day_seconds
    duration = TIMEFRAMES[parameters.entry_timeframe]
    frame, _ = load_bars(parameters.entry_timeframe, instrument=parameters.market)
    end = pd.Timestamp(day_seconds(parameters.end_date+timedelta(days=1)), unit='s', tz='UTC')
    frame = frame.dropna(subset=['open', 'high', 'low', 'close'])
    frame = frame.loc[frame.index+pd.Timedelta(seconds=duration) <= end]
    start = pd.Timestamp(day_seconds(parameters.start_date), unit='s', tz='UTC')
    return train_blocks(frame, settings_from(parameters.ml_directional), start=start, bar_seconds=duration)


class SavedForecastTestRequest(BaseModel):
    start_date: date
    end_date: date


@app.get('/api/forecast/models')
def forecast_models(request: Request):
    return list_models(int(request.state.user['id']))


@app.post('/api/forecast/models')
def train_forecast_model(parameters: TrainForecastRequest, request: Request):
    try:
        frame, _ = load_bars(parameters.timeframe, instrument='xag')
        return train_saved_model(frame, parameters, int(request.state.user['id']))
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.delete('/api/forecast/models/{model_id}')
def delete_forecast_model(model_id: str, request: Request):
    try:
        if not delete_model(int(request.state.user['id']), model_id):
            raise HTTPException(status_code=404, detail='Saved model not found for this account')
        return {'deleted': model_id}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post('/api/forecast/models/{model_id}/test')
def test_saved_forecast(model_id: str, parameters: SavedForecastTestRequest, request: Request):
    try:
        model, metadata = load_model(int(request.state.user['id']), model_id)
        config = ForecastRequest(**metadata['config'], **parameters.model_dump())
        frame, _ = load_bars(config.timeframe, instrument='xag')
        return run_forecast_test(frame, config, saved_model=model, metadata=metadata)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/market/live-candles')
def live_chart_candles():
    """Public OHLCV for chart display; never starts a trading session."""
    try:
        rows = workspaces.minute_feed(300)
        now = time.time()
        if not rows:
            raise ValueError('No live candles returned')
        return dict(candles=rows, checkedAt=now, stale=now-rows[-1]['time'] > 120)
    except (OSError, ValueError, KeyError, IndexError) as error:
        raise HTTPException(status_code=503, detail='Live chart candles are unavailable. Displaying existing history and retrying.') from error


@app.get('/api/market/orderbook')
def public_market_order_book(part: Literal['book', 'trades'] = 'book'):
    """Public OKX XAG order book and recent trades for the paper terminal (display only)."""
    from server.market.public_book import public_order_book
    try:
        return public_order_book(part)
    except (OSError, ValueError, KeyError, IndexError) as error:
        raise HTTPException(status_code=503, detail='Order book is unavailable. Retrying automatically.') from error


@app.get('/api/market/realtime')
async def public_market_realtime(kind: Literal['ticker', 'orderBook', 'trades'], market: str = 'xag',
                                 okx_symbol: str | None = None):
    """Real-time public ticker, order book or trades for OKX or a downloaded market."""
    if okx_symbol is not None:
        from server.market.okx_public_stream import SYMBOL, okx_public_stream
        if okx_symbol == SYMBOL:
            stream = okx_public_stream
        else:
            from server.market.public_stream import public_streams
            try:
                stream = await asyncio.to_thread(public_streams.get_okx, okx_symbol)
            except ValueError as error:
                raise HTTPException(status_code=404, detail=str(error)) from error
    elif market == 'xag':
        from server.market.okx_public_stream import okx_public_stream as stream
    elif market.startswith('dataset:'):
        from server.market.public_stream import public_streams
        try:
            stream = await asyncio.to_thread(public_streams.get, market)
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
    else:
        raise HTTPException(status_code=400, detail='Real-time data is available for live exchange markets only')
    return StreamingResponse(stream.events(kind), media_type='text/event-stream',
                             headers={'Cache-Control':'no-cache', 'X-Accel-Buffering':'no'})


@app.get('/api/forecast/quote')
def forecast_quote():
    try:
        return silver_quote()
    except (OSError, ValueError, KeyError, IndexError) as error:
        raise HTTPException(status_code=503, detail='Live silver price is unavailable; retrying will not change saved forecasts.') from error


@app.get('/api/forecast/live')
def live_chart_forecast(horizon_minutes: int = Query(120, ge=15, le=480), train_days: int = Query(3, ge=1, le=7)):
    """Display-only future price path for the XAG chart, re-predicted from the latest completed candle."""
    try:
        return live_forecaster.forecast(horizon_minutes, train_days)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/forecast/models/{model_id}/live')
def rolling_forecast(model_id: str, request: Request):
    try:
        model, metadata = load_model(int(request.state.user['id']), model_id)
        state = refresh_service.status()
        if not state.get('running') and time.time()-(state.get('lastSuccess') or 0) >= 15:
            refresh_service.refresh()
        parameters = ForwardForecastRequest(**metadata['config'], model_id=model_id)
        frame, _ = load_bars(parameters.timeframe, instrument='xag')
        prediction = issue_forward_forecast(frame, parameters, saved_model=model, metadata=metadata)
        return dict(prediction=prediction, history=prediction['history'], actual=[], checkedAt=int(time.time()),
                    note='Rolling forecast: recalculated from the latest completed candle. Saved tests remain fixed.')
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/forecast/forward/{run_id}/chart')
def forward_forecast_chart(run_id: int, request: Request):
    records = user_data_store.list_forward_forecasts(int(request.state.user['id']))
    row = next((row for row in records if row['id'] == run_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail='Forward test not found')
    prediction = row['prediction']
    frame, _ = load_bars(prediction['timeframe'], instrument='xag')
    duration = pd.Timedelta(seconds=TIMEFRAMES[prediction['timeframe']])
    closes = frame.index+duration
    known = frame.loc[(closes <= pd.Timestamp.now(tz='UTC')) & (closes <= pd.Timestamp(prediction['targetTime'], unit='s', tz='UTC'))].dropna(subset=['close'])
    past = known.loc[known.index+duration <= pd.Timestamp(prediction['originTime'], unit='s', tz='UTC')].tail(100)
    actual = known.loc[known.index+duration > pd.Timestamp(prediction['originTime'], unit='s', tz='UTC')]
    encode = lambda values: [dict(time=int((stamp+duration).timestamp()), close=float(bar.close)) for stamp, bar in values.iterrows()]
    return dict(history=prediction.get('history') or encode(past), actual=encode(actual), prediction=prediction)


@app.post('/api/forecast/forward')
def create_forward_forecast(parameters: ForwardForecastRequest, request: Request):
    try:
        model, metadata = (load_model(int(request.state.user['id']), parameters.model_id)
                           if parameters.model_id else (None, None))
        if metadata:
            parameters = ForwardForecastRequest(**metadata['config'], model_id=parameters.model_id)
        # Refresh public candles before taking the prediction snapshot.
        refresh_service.refresh()
        frame, _ = load_bars(parameters.timeframe, instrument='xag')
        prediction = (issue_forward_forecast(frame, parameters, saved_model=model, metadata=metadata)
                      if model is not None else issue_forward_forecast(frame, parameters))
        return user_data_store.save_forward_forecast(int(request.state.user['id']), prediction)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/forecast/forward')
def list_forward_forecasts(request: Request):
    owner = int(request.state.user['id'])
    records = user_data_store.list_forward_forecasts(owner)
    now = int(time.time())
    due = [row for row in records if row['actual'] is None and row['prediction']['targetTime'] <= now]
    state = refresh_service.status()
    if any(row['actual'] is None for row in records) and not state.get('running') and now-(state.get('lastSuccess') or 0) >= 60:
        Thread(target=refresh_service.refresh, daemon=True).start()
    frames = {}
    for row in records:
        prediction = row['prediction']
        row['status'] = 'verified' if row['actual'] is not None else 'pending'
        if row['actual'] is None and prediction['targetTime'] <= now:
            timeframe = prediction['timeframe']
            if timeframe not in frames:
                try:
                    frames[timeframe] = load_bars(timeframe, instrument='xag')[0]
                except (ValueError, OSError):
                    frames[timeframe] = None
            actual = observed_outcome(prediction, frames[timeframe], now) if frames[timeframe] is not None else None
            if actual is not None:
                user_data_store.settle_forward_forecast(owner, row['id'], actual)
                row.update(actual=actual, status='verified')
            else:
                row['status'] = 'awaiting_data'
    return records


@app.post('/api/forecast/test')
def forecast_test(parameters: ForecastRequest):
    try:
        frame, _ = load_bars(parameters.timeframe, instrument='xag')
        return run_forecast_test(frame, parameters)
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post('/api/backtest')
def backtest(parameters: BBBacktestRequest, request: Request):
    require_trading_strategy()
    bind_forecast_owner(parameters, request)
    try:
        result = _run_backtest(parameters)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    try:
        result['runId'] = user_data_store.save_backtest(int(request.state.user['id']), result)
    except Exception:
        logger.exception('Could not save backtest result')
        result['runId'] = None
    return result


@app.get('/api/backtests')
def backtest_history(request: Request):
    return user_data_store.list_backtests(int(request.state.user['id']))


@app.get('/api/backtests/{run_id}')
def backtest_open(run_id: int, request: Request):
    """Reopen a saved run: stored summary and trades, chart rebuilt from its settings."""
    saved = user_data_store.get_backtest(int(request.state.user['id']), run_id)
    if not saved:
        raise HTTPException(status_code=404, detail='Saved backtest not found')
    try:
        result = _run_backtest(BBBacktestRequest(**saved['settings']))
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    result['backtest']['summary'], result['backtest']['trades'] = saved['summary'], saved['trades']
    result['runId'] = run_id
    return result


class BacktestRename(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str | None = Field(default=None, max_length=80)


@app.patch('/api/backtests/{run_id}')
def backtest_rename(run_id: int, parameters: BacktestRename, request: Request):
    user_data_store.rename_backtest(int(request.state.user['id']), run_id, (parameters.name or '').strip() or None)
    return {'id': run_id, 'name': parameters.name}


@app.delete('/api/backtests/{run_id}')
def backtest_delete(run_id: int, request: Request):
    user_data_store.delete_backtest(int(request.state.user['id']), run_id)
    return {'deleted': run_id}


@app.get('/api/paper/history')
def paper_history(request: Request):
    return user_data_store.paper_history(int(request.state.user['id']))


@app.get('/api/paper/history/{session_started}/trades')
def paper_history_trades(session_started: int, request: Request):
    return user_data_store.paper_trades(int(request.state.user['id']), session_started)


@app.get('/api/exchange/bot-events')
def bot_events(request: Request):
    return user_data_store.bot_events(int(request.state.user['id']))


class SearchStopped(Exception):
    """Raised inside a tuner when its user asks to stop the search."""


# One cancel signal per user: a new search replaces it, the stop route sets it.
search_cancels: dict[int, threading.Event] = {}


@app.post('/api/backtest/fine-tune/stop')
def fine_tune_stop(request: Request):
    cancel = search_cancels.get(int(request.state.user['id']))
    if cancel:
        cancel.set()
    return {'stopping': cancel is not None}


@app.post('/api/backtest/fine-tune')
def fine_tune_backtest(parameters: FineTuneRequest, request: Request):
    require_trading_strategy()
    if parameters.settings.strategy != 'bb_outer_reversal':
        raise HTTPException(status_code=400, detail='Fine-tuning searches BB Outer Band Reversal parameters only.')
    updates = Queue()
    user_id = int(request.state.user['id'])
    previous = search_cancels.get(user_id)
    if previous:
        previous.set()  # Starting a new search stops the user's previous one.
    cancel = search_cancels[user_id] = threading.Event()

    def progress(percent, message):
        if cancel.is_set():
            raise SearchStopped()
        updates.put({'type': 'progress', 'percent': percent, 'message': message})

    def work():
        try:
            frame, _ = load_bars(parameters.settings.entry_timeframe, instrument=parameters.settings.market)
            result = fine_tune(frame, parameters.settings, search_method=parameters.search_method,
                           validation_start=parameters.validation_start, forward_start=parameters.forward_start,
                           progress=progress)
            updates.put({'type': 'result', 'result': result})
        except SearchStopped:
            updates.put({'type': 'stopped', 'detail': 'Search stopped.'})
        except (ValueError, OSError) as error:
            updates.put({'type': 'error', 'detail': str(error)})
        except Exception as error:
            logger.exception('Fine tuning failed')
            updates.put({'type': 'error', 'detail': str(error) or 'Fine tuning failed. Check the backend log.'})
        finally:
            if search_cancels.get(user_id) is cancel:
                search_cancels.pop(user_id, None)
            updates.put(None)

    Thread(target=work, daemon=True).start()

    def events():
        while True:
            update = updates.get()
            if update is None:
                break
            try:
                encoded = json.dumps(update, allow_nan=False,
                                     default=lambda value: value.item() if hasattr(value, 'item') else str(value))
            except (TypeError, ValueError) as error:
                encoded = json.dumps({'type': 'error', 'detail': f'Could not encode tuning result: {error}'})
            yield encoded + '\n'

    return StreamingResponse(events(), media_type='application/x-ndjson',
                             headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


class CandleRequest(Parameters):
    before: int | None = Field(default=None, ge=0, le=4102444800)
    after: int | None = Field(default=None, ge=0, le=4102444800)
    limit: int = Field(default=5000, ge=1, le=5000)


def candle_page(frame, before=None, limit=5000, *, after: int | None = None):
    if before is not None:
        frame = frame.iloc[:frame.index.searchsorted(pd.Timestamp(before, unit='s', tz='UTC'))]
    if after is not None:
        frame = frame.iloc[frame.index.searchsorted(pd.Timestamp(after, unit='s', tz='UTC'), side='right'):]
    complete = frame.dropna(subset=['open', 'high', 'low', 'close'])
    selected = complete.head(limit) if after is not None else complete.tail(limit)
    candles = [dict(time=int(row.Index.timestamp()), open=float(row.open), high=float(row.high),
                    low=float(row.low), close=float(row.close),
                    **optional_volume(getattr(row, 'volume', None)))
               for row in selected.itertuples()]
    return dict(candles=candles, hasMore=len(complete) > len(selected),
                nextBefore=candles[0]['time'] if candles else None)


@app.post('/api/candles')
def history(parameters: CandleRequest):
    try:
        frame = load_chart_bars(parameters.timeframe, instrument=parameters.market)
        return candle_page(frame, parameters.before, parameters.limit, after=parameters.after)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


class PatternRequest(BaseModel):
    market: str = Field(default='xag', pattern=r'^(xag|stable|dataset:[a-f0-9]{64})$')
    model_config = ConfigDict(extra='forbid')
    timeframe: Literal['1m', '3m', '5m', '10m', '15m', '30m', '1h', '4h', '1d'] = '15m'
    window: int = Field(default=48, ge=8, le=500)
    horizon: int = Field(default=24, ge=1, le=500)
    top_k: int = Field(default=20, ge=1, le=200)
    end: int | None = Field(default=None, ge=0, le=4102444800)
    # Predicted closes after the last candle (actual + forecast query) and how much news flow counts (0-1).
    forecast: list[float] | None = Field(default=None, max_length=500)
    news_weight: float = Field(default=0., ge=0, le=1)


@app.post('/api/patterns')
def similar_patterns(parameters: PatternRequest):
    """Past windows most similar to the latest (or ``end``) window and their future high/low bands."""
    from server.market.patterns import find_similar
    try:
        bars, _ = load_bars(parameters.timeframe, instrument=parameters.market)
        end = pd.Timestamp(parameters.end, unit='s', tz='UTC') if parameters.end else None
        from server.news.features import news_features
        news = news_features(bars.index, TIMEFRAMES[parameters.timeframe], store=news_service.store)
        return find_similar(bars, window=parameters.window, horizon=parameters.horizon, top_k=parameters.top_k, end=end,
                            forecast=parameters.forecast, news=news, news_weight=parameters.news_weight)
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/orderflow/status')
def orderflow_status():
    """Order-book and trade-flow recorder health (rows written, connection, last minute)."""
    return orderflow_service.status()


@app.get('/api/strategies')
def strategies():
    from server.strategies.registry import STRATEGIES
    return dict(strategies=[dict(key=r.key, label=r.label, liveSupported=r.live_supported) for r in STRATEGIES.values()])


@app.get('/api/costs/htx')
def htx_cost_snapshot():
    from server.exchanges.htx_costs import fetch_htx_costs
    try:
        return fetch_htx_costs()
    except Exception as error:
        raise HTTPException(status_code=502, detail='Could not fetch HTX XAG costs. Existing settings were preserved. '+str(error)) from error
