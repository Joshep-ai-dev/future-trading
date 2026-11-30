import unittest

from server.alerts.service import AlertService, crossed
from server.alerts.store import MemoryAlertStore


def values(level, condition='crossing', trigger='once', expires_at=None, inst_id='XAG-USDT-SWAP'):
    return dict(inst_id=inst_id, cond=condition, level=level, trigger_mode=trigger, message='m', status='active', expires_at=expires_at)


class CrossedTests(unittest.TestCase):
    def test_conditions(self) -> None:
        self.assertTrue(crossed('crossing_up', 44, 43.9, 44))
        self.assertFalse(crossed('crossing_up', 44, 44.1, 43.9))
        self.assertTrue(crossed('crossing_down', 44, 44.1, 43.9))
        self.assertTrue(crossed('crossing', 44, 44.1, 43.9))
        self.assertTrue(crossed('crossing', 44, 43.9, 44.1))
        self.assertFalse(crossed('crossing', 44, 44.1, 44.2))
        self.assertFalse(crossed('crossing', 44, None, 44.2))
        self.assertTrue(crossed('greater_than', 44, None, 44.01))
        self.assertTrue(crossed('less_than', 44, None, 43.99))
        self.assertFalse(crossed('less_than', 44, None, 44))


class AlertServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = MemoryAlertStore()
        self.price = [43.9]
        self.now = [1_000.]
        self.service = AlertService(self.store, fetch=lambda inst: self.price[0], clock=lambda: self.now[0])

    def tick(self, price: float, seconds: float = 1) -> None:
        self.now[0] += seconds
        self.price[0] = price
        self.service.check()

    def test_once_alert_fires_on_crossing_and_stops(self) -> None:
        alert = self.store.create(1, values(44))
        self.tick(43.95)
        self.assertEqual(self.store.events(1), [])
        self.tick(44.05)
        events = self.store.events(1)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]['alertId'], events[0]['price']), (alert['id'], 44.05))
        self.assertEqual(self.store.get(1, alert['id'])['status'], 'triggered')
        self.tick(43.9)
        self.tick(44.1)
        self.assertEqual(len(self.store.events(1)), 1)

    def test_price_already_beyond_level_is_not_a_crossing(self) -> None:
        self.store.create(1, values(44))
        self.tick(44.2)
        self.tick(44.3)
        self.assertEqual(self.store.events(1), [])

    def test_stale_previous_price_does_not_invent_a_crossing(self) -> None:
        self.store.create(1, values(44))
        self.tick(43.9)
        self.tick(44.2, seconds=60)
        self.assertEqual(self.store.events(1), [])

    def test_every_time_rearms_after_a_minute(self) -> None:
        alert = self.store.create(1, values(44, 'greater_than', 'every'))
        self.tick(44.1)
        self.tick(44.2)
        self.assertEqual(len(self.store.events(1)), 1)
        self.tick(44.2, seconds=61)
        self.assertEqual(len(self.store.events(1)), 2)
        self.assertEqual(self.store.get(1, alert['id'])['status'], 'active')

    def test_paused_and_expired_alerts_do_not_fire(self) -> None:
        paused = self.store.create(1, values(44, 'greater_than'))
        self.store.update(1, paused['id'], dict(status='paused'))
        expiring = self.store.create(1, values(44, 'greater_than', expires_at=1_000.5))
        self.service.changed()
        self.tick(44.5)
        self.assertEqual(self.store.events(1), [])
        self.assertEqual(self.store.get(1, expiring['id'])['status'], 'expired')

    def test_events_are_per_user(self) -> None:
        self.store.create(1, values(44, 'greater_than'))
        self.store.create(2, values(45, 'greater_than'))
        self.tick(44.5)
        self.assertEqual(len(self.store.events(1)), 1)
        self.assertEqual(self.store.events(2), [])
        self.assertEqual(self.store.events(1, after=self.store.events(1)[-1]['id']), [])

    def test_no_alerts_means_no_price_requests(self) -> None:
        calls = []
        service = AlertService(self.store, fetch=lambda inst: calls.append(inst) or 1., clock=lambda: 0.)
        self.assertFalse(service.check())
        self.assertEqual(calls, [])


class AlertRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        from server.alerts import routes
        self.routes = routes
        self.store = MemoryAlertStore()
        service = AlertService(self.store, fetch=lambda inst: 44.)
        self.patches = [patch.object(routes, 'alert_store', self.store), patch.object(routes, 'alert_service', service)]
        for item in self.patches:
            item.start()
        self.request = lambda user: SimpleNamespace(state=SimpleNamespace(user={'id': user}))

    def tearDown(self) -> None:
        for item in self.patches:
            item.stop()

    def test_create_update_list_and_delete_are_scoped_to_the_user(self) -> None:
        from fastapi import HTTPException
        routes = self.routes
        alert = routes.create_alert(routes.AlertRequest(inst_id='XAG-USDT-SWAP', price=45, message=' hi '), self.request(1))
        self.assertEqual((alert['price'], alert['message'], alert['status']), (45, 'hi', 'active'))
        with self.assertRaises(HTTPException):
            routes.update_alert(alert['id'], routes.AlertUpdate(status='paused'), self.request(2))
        updated = routes.update_alert(alert['id'], routes.AlertUpdate(status='paused', price=46), self.request(1))
        self.assertEqual((updated['status'], updated['price']), ('paused', 46))
        self.assertEqual(routes.list_alerts(self.request(2))['alerts'], [])
        routes.delete_alert(alert['id'], self.request(2))
        self.assertEqual(len(routes.list_alerts(self.request(1))['alerts']), 1)
        routes.delete_alert(alert['id'], self.request(1))
        self.assertEqual(routes.list_alerts(self.request(1))['alerts'], [])

    def test_notification_settings_default_and_update(self) -> None:
        routes = self.routes
        alert = routes.create_alert(routes.AlertRequest(inst_id='XAG-USDT-SWAP', price=45), self.request(1))
        self.assertEqual(alert['notify'], dict(popup=True, sound='chime', desktop=True))
        quiet = routes.Notify(popup=False, sound='none', desktop=False)
        updated = routes.update_alert(alert['id'], routes.AlertUpdate(notify=quiet), self.request(1))
        self.assertEqual(updated['notify'], dict(popup=False, sound='none', desktop=False))
        with self.assertRaises(Exception):
            routes.Notify(sound='siren')

    def test_rejects_past_expiry_and_bad_instruments(self) -> None:
        from fastapi import HTTPException
        from pydantic import ValidationError
        with self.assertRaises(HTTPException):
            self.routes.create_alert(self.routes.AlertRequest(inst_id='XAG-USDT-SWAP', price=45, expires_at=1), self.request(1))
        with self.assertRaises(ValidationError):
            self.routes.AlertRequest(inst_id='xag/usdt', price=45)


if __name__ == '__main__':
    unittest.main()
