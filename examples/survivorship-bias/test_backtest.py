from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from backtest import DAY, basket
from history import daily, ms, terminal


D = date(2026, 1, 1)


class BasketTest(TestCase):
    def test_new_listing_waits_and_exit_uses_settlement(self):
        prices = {
            'flat': {D - DAY: {}, D: {'open': 1}, D + DAY: {'open': 1, 'close': 1}},
            'new': {D: {'open': 1}, D + DAY: {'open': 10, 'close': 20}},
            'gone': {D - DAY: {}, D: {'open': 10, 'close': 9}},
        }
        rows, report = basket(prices, {'gone': (D, 5)}, D, D + 2 * DAY)
        # Half flat, half down 50%. Next day half flat, half up 100%.
        self.assertEqual(rows, [(D, 2, -25), (D + DAY, 2, 12.5)])
        self.assertEqual(report['max_drawdown_pct'], -25)

    def test_no_drop_for_missing_open(self):
        with self.assertRaises(KeyError):
            basket({'a': {D - DAY: {}}}, {}, D, D + DAY)

    def test_interior_gap(self):
        client = Mock()
        client.series.return_value = [dict(timestamp=f'{d}T00:00:00Z', open=1, close=1, trade_count=1)
                                      for d in (D, D + DAY * 2)]
        with self.assertRaisesRegex(ValueError, 'interior gap'):
            daily(client, 'a')

    @patch('history.native_last', return_value=(ms(D), {(1, Decimal(8), Decimal(2))}))
    def test_last_trade_is_not_settlement(self, _):
        client = Mock()
        fill = dict(coin='a', symbol='a', price='8', trade_id=1, size='2',
                    timestamp=f'{D}T00:00:00Z', direction='Open Long')
        paid = dict(fill, direction='Settlement', price='7', trade_id=2)
        client.series.return_value = [fill, paid]
        self.assertEqual(terminal(client, 'a', D, 8), 7)
        for invalid in ([fill], [dict(fill, trade_id=3), paid], [fill, paid, dict(paid, price='6')]):
            client.series.return_value = invalid
            with self.assertRaises(ValueError):
                terminal(client, 'a', D, 8)
