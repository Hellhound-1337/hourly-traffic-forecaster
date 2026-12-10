import unittest
from datetime import timedelta
import f01


class ForecastTests(unittest.TestCase):
    def test_split(self):
        y = f01.fixture()['FICT-EAST']
        r = f01.backtest(y)
        self.assertEqual((r['training_hours'], r['calibration_hours'], r['test_hours']), (672, 336, 336))
        self.assertEqual([row['actual'] for row in r['rows']], y[1008:])
        self.assertEqual([row['time'] for row in r['rows']],
                         [(f01.START + timedelta(hours=t)).isoformat() for t in range(1008, 1344)])

    def test_deterministic(self):
        self.assertEqual(f01.fixture(), f01.fixture())
        y = f01.fixture()['FICT-WEST']
        self.assertEqual(f01.backtest(y), f01.backtest(y))

    def test_no_lookahead(self):
        y = f01.fixture()['FICT-EAST']
        origin = f01.CAL + 13
        altered = y[:origin] + [value + 1000 for value in y[origin:]]
        before, after = map(f01.backtest, (y, altered))
        for key in ('fitted_coefficients', 'band_calibrated_abs_error'):
            self.assertEqual(before[key], after[key])
        for i in range(origin - f01.CAL + 1):
            for key in ('estimate', 'lower', 'upper', 'weekly_naive'):
                self.assertEqual(before['rows'][i][key], after['rows'][i][key])
        self.assertNotEqual(before['rows'][13]['actual'], after['rows'][13]['actual'])
