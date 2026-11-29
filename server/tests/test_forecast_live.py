import unittest
import warnings

import numpy as np
import pandas as pd

from server.forecast_live import LiveForecaster, choose_step

NOW = 1_800_000_000 - 1_800_000_000 % 3600 + 30


def minutes(days: float, end: int = NOW) -> pd.DataFrame:
    count = int(days*1440)
    index = pd.date_range(end=pd.Timestamp(end-30-60, unit='s', tz='UTC'), periods=count, freq='60s')
    rng = np.random.default_rng(3)
    close = 40+np.cumsum(rng.normal(0, .02, count))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.normal(0, .01, count))
    return pd.DataFrame(dict(open=open_, high=np.maximum(open_, close)+spread, low=np.minimum(open_, close)-spread,
                             close=close, volume=rng.uniform(100, 1000, count)), index=index)


class ChooseStepTests(unittest.TestCase):
    def test_short_history_uses_one_minute_and_long_history_coarser_steps(self) -> None:
        self.assertEqual(choose_step(120, 1), ('1m', 60))
        self.assertEqual(choose_step(120, 3), ('3m', 180))
        self.assertEqual(choose_step(120, 7), ('5m', 300))

    def test_rejects_paths_with_too_many_steps(self) -> None:
        with self.assertRaises(ValueError):
            choose_step(480, 1)


class LiveForecasterTests(unittest.TestCase):
    def setUp(self) -> None:
        warnings.simplefilter('ignore')
        self.clock = [NOW]
        self.history = minutes(4)
        self.forecaster = LiveForecaster(lambda: self.history, clock=lambda: self.clock[0])

    def test_path_starts_after_last_completed_candle_and_covers_horizon(self) -> None:
        result = self.forecaster.forecast(60, 2)
        seconds = result['stepSeconds']
        self.assertEqual(result['originTime'], NOW-30)
        self.assertEqual(len(result['path']), 60*60//seconds)
        self.assertEqual(result['path'][0]['time'], result['originTime']+seconds)
        self.assertEqual(result['path'][-1]['time'], result['originTime']+3600)
        for point in result['path']:
            self.assertLessEqual(point['lower'], point['close'])
            self.assertGreaterEqual(point['upper'], point['close'])
        self.assertTrue(0 <= result['upProbability'] <= 1)
        # Training never uses targets that end after the origin.
        self.assertLessEqual(result['trainEnd'], result['originTime']-3600+seconds)

    def test_model_is_reused_until_retrain_interval(self) -> None:
        first = self.forecaster.forecast(60, 2)
        self.clock[0] += 60
        self.history = minutes(4, end=self.clock[0])
        second = self.forecaster.forecast(60, 2)
        self.assertEqual(first['trainedAt'], second['trainedAt'])
        self.assertEqual(second['originTime'], first['originTime']+60)
        self.clock[0] += 15*60
        self.history = minutes(4, end=self.clock[0])
        self.assertGreater(self.forecaster.forecast(60, 2)['trainedAt'], first['trainedAt'])

    def test_live_minutes_extend_stale_history(self) -> None:
        live = minutes(.1)
        self.history = minutes(4).iloc[:-5]
        rows = [dict(time=int(t.timestamp()), **row) for t, row in live.iterrows()]
        forecaster = LiveForecaster(lambda: self.history, lambda limit: rows, clock=lambda: NOW)
        self.assertEqual(forecaster.forecast(60, 2)['originTime'], NOW-30)

    def test_stale_candles_are_rejected(self) -> None:
        self.clock[0] += 3600
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.forecaster.forecast(60, 2)


if __name__ == '__main__':
    unittest.main()
