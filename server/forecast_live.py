"""Rolling chart forecast: a short future price path from the last 1-7 days of XAG candles.

Display only; it never feeds strategies or orders. A quantile LightGBM model
(``BoostForecast``) is trained on the most recent ``train_days`` of completed
candles and reused for ``RETRAIN_SECONDS``; every request re-predicts from the
latest completed candle, so the path moves with the market. Targets are close
moves in ATR units, so the path, the 80% band and the up-probability are all
expressed relative to the origin close.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from math import erf, sqrt

import numpy as np
import pandas as pd

from server.forecast_research import fit_forecast_model, forecast_inputs

RETRAIN_SECONDS = 15 * 60
# Smallest step first; the largest step that still leaves enough candles and path points wins.
STEPS = (('1m', 60), ('3m', 180), ('5m', 300), ('15m', 900))
MIN_TRAIN_BARS, MIN_PATH_STEPS, MAX_PATH_STEPS = 1200, 8, 160


@dataclass(frozen=True)
class Spec:
    path_forecast: bool
    model: str
    timeframe: str
    horizon: int
    lookback: int = 1


def choose_step(horizon_minutes: int, train_days: int) -> tuple[str, int]:
    """Pick a candle size with enough training rows and a smooth enough path."""
    chosen = STEPS[0]
    for name, seconds in STEPS:
        bars = train_days*86400//seconds
        steps = horizon_minutes*60//seconds
        if bars >= MIN_TRAIN_BARS and steps >= MIN_PATH_STEPS and horizon_minutes*60 % seconds == 0:
            chosen = (name, seconds)
    name, seconds = chosen
    if horizon_minutes*60//seconds > MAX_PATH_STEPS:
        raise ValueError('Forecast horizon is too long for the selected training window; add training days or shorten the horizon')
    return chosen


def resample(minutes: pd.DataFrame, seconds: int, now: float) -> pd.DataFrame:
    """Aggregate complete 1m candles into complete ``seconds`` candles (gaps stay missing)."""
    bars = minutes.resample(f'{seconds}s').agg(open=('open', 'first'), high=('high', 'max'), low=('low', 'min'),
                                               close=('close', 'last'), volume=('volume', 'sum'), minutes=('close', 'count'))
    complete = (bars.minutes == seconds//60) & (bars.index+pd.Timedelta(seconds=seconds) <= pd.Timestamp(now, unit='s', tz='UTC'))
    return bars.loc[complete, ['open', 'high', 'low', 'close', 'volume']]


class LiveForecaster:
    def __init__(self, history, live_minutes=None, clock=time.time, retrain_seconds: float = RETRAIN_SECONDS):
        """``history()`` returns complete 1m bars (UTC index); ``live_minutes(limit)`` recent OKX minute rows."""
        self.history, self.live_minutes, self.clock = history, live_minutes, clock
        self.retrain_seconds = retrain_seconds
        self.lock = threading.Lock()
        self.models: dict[tuple, tuple[float, object, dict]] = {}

    def minutes(self, train_days: int, horizon_seconds: int) -> pd.DataFrame:
        now = self.clock()
        start = pd.Timestamp(now-train_days*86400-horizon_seconds-6*3600, unit='s', tz='UTC')
        frame = self.history()
        frame = frame.loc[frame.index >= start, ['open', 'high', 'low', 'close', 'volume']]
        if self.live_minutes is not None:
            try:
                rows = [row for row in self.live_minutes(300) if row['time']+60 <= now]
            except (OSError, ValueError, KeyError):
                rows = []
            if rows:
                live = pd.DataFrame(rows)
                live.index = pd.to_datetime(live.time, unit='s', utc=True)
                if 'volume' not in live:
                    live['volume'] = 0.
                live = live[['open', 'high', 'low', 'close', 'volume']].astype(float)
                frame = pd.concat([frame, live]).groupby(level=0).last()
        frame = frame.loc[np.isfinite(frame[['open', 'high', 'low', 'close']].to_numpy()).all(axis=1)].sort_index()
        if frame.empty:
            raise ValueError('No silver candles are available for the forecast')
        return frame

    def forecast(self, horizon_minutes: int, train_days: int) -> dict:
        timeframe, seconds = choose_step(horizon_minutes, train_days)
        horizon = horizon_minutes*60//seconds
        spec = Spec(path_forecast=True, model='boost', timeframe=timeframe, horizon=horizon)
        duration = pd.Timedelta(seconds=seconds)
        with self.lock:
            now = self.clock()
            bars = resample(self.minutes(train_days, horizon*seconds), seconds, now)
            if bars.empty:
                raise ValueError('No completed candles are available for the forecast')
            origin = int((bars.index[-1]+duration).timestamp())
            if now-origin > seconds+180:
                raise ValueError('Silver candles are stale; the forecast resumes when fresh candles arrive')
            features, atr, targets, _ = forecast_inputs(bars, spec, duration)
            key = (timeframe, horizon, train_days)
            cached = self.models.get(key)
            if cached is None or now-cached[0] >= self.retrain_seconds:
                train_start = pd.Timestamp(now-train_days*86400, unit='s', tz='UTC')
                first = int(bars.index.searchsorted(train_start))
                rows = slice(first, len(bars)-horizon)
                usable = int(np.isfinite(targets[['up', 'down', 'trend']].iloc[rows].to_numpy()).all(axis=1).sum())
                if usable < 300:
                    raise ValueError(f'Only {usable} complete training samples; add training days or shorten the horizon')
                model = fit_forecast_model(features, targets, rows, spec)
                calibration = getattr(model, 'calibration', {})
                base = calibration.get('baselineMaeAtr')
                skill = 100*(1-calibration['maeAtr']/base) if base else None
                info = dict(trainedAt=int(now), skillPct=skill, bandCoverage=calibration.get('coverage'), trainStart=int(bars.index[first].timestamp()),
                            trainEnd=int((bars.index[rows.stop-1]+duration).timestamp()), trainingRows=usable)
                cached = self.models[key] = (now, model, info)
                # Keep only a few configurations in memory.
                for old in sorted(self.models, key=lambda k: self.models[k][0])[:-4]:
                    self.models.pop(old, None)
            _, model, info = cached
        last = slice(len(bars)-1, len(bars))
        close, scale = float(bars.close.iloc[-1]), float(atr.iloc[-1])
        if not np.isfinite(scale) or scale <= 0:
            raise ValueError('Latest candles do not provide a complete volatility estimate after a data gap')
        moves = model.forecast_path_rows(features, last)[0]
        up, down, trend = model.forecast_rows(features, last)[0]
        lo, hi = map(float, model.forecast_interval_rows(features, last)[0])
        # Chance of finishing above the origin, read from the calibrated median and 80% band
        # (normal approximation) so it always agrees with the drawn path.
        sigma = max((hi-lo)/(2*1.2816), 1e-9)
        p_up = float(0.5*(1+erf(trend/sigma/sqrt(2))))
        if not np.isfinite([*moves, up, down, trend, lo, hi, p_up]).all():
            raise ValueError('Forecast produced invalid values')
        # Band widens with the square root of elapsed time, reaching the conformal 80% band at the horizon.
        steps = np.arange(1, horizon+1)
        width = np.sqrt(steps/horizon)
        centre = trend
        path = [dict(time=origin+seconds*int(step), close=close+float(move)*scale,
                     lower=close+(float(move)+(lo-centre)*w)*scale, upper=close+(float(move)+(hi-centre)*w)*scale)
                for step, move, w in zip(steps, moves, width)]
        return dict(originTime=origin, originClose=close, timeframe=timeframe, stepSeconds=seconds,
                    horizonMinutes=horizon_minutes, trainDays=train_days, path=path,
                    predictedClose=close+float(trend)*scale, predictedHigh=close+float(up)*scale,
                    predictedLow=close-float(down)*scale, upProbability=p_up, issuedAt=int(self.clock()), **info,
                    note='Model estimate from past candles only; not a guarantee. The band is a calibrated 80% range at the horizon.')
