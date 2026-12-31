"""Synthetic public responses, with no Steam account or real network."""
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_steam_evidence as evidence

CATALOG = {'id': '123', 'name': 'Sample', 'linux': True, 'windows': True, 'checked': '2026-12-31'}
BLOCK = '#SteamOS_TestResult_UnsupportedAntiCheatConfiguration'


def review(**fields):
    row = dict(appid=123, resolved_category=3, steamos_resolved_category=2)
    return dict(success=1, results=row | fields)


@contextmanager
def mock_http(*docs):
    with patch.object(evidence.http.client, 'HTTPSConnection') as transport:
        connection = transport.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.headers.get_content_type.return_value = 'application/json'
        response.read.side_effect = [(d if isinstance(d, bytes) else json.dumps(d).encode()) for d in docs]
        yield transport, connection, response


class PublicEvidence(unittest.TestCase):
    def test_explicit_store_only_no_user_string_in_headers_or_url(self):
        with patch.object(evidence.store, 'fetch', return_value=CATALOG) as catalog, mock_http(review()) as ctx:
            data = evidence.collect('https://store.steampowered.com/app/123/game/?ref=private')
            catalog.assert_called_once_with('123')
            transport, connection, response = ctx
            transport.assert_called_once_with('store.steampowered.com', timeout=7)
            connection.request.assert_called_once_with(
                'GET', '/saleaction/ajaxgetdeckappcompatibilityreport?nAppID=123',
                headers={'Accept': 'application/json', 'User-Agent': 'NekoOS/1'})
            response.read.assert_called_once_with(evidence.LIMIT + 1)
            connection.close.assert_called_once()
        self.assertNotIn('private', json.dumps(data))
        self.assertNotIn('protondb', data)
        self.assertEqual(data['valve']['deck']['status'], 'verified')
        self.assertEqual(data['valve']['steamos']['status'], 'compatible')
        self.assertEqual(data['online'], 'unverified')
        self.assertIs(data['local_test'], False)

    def test_unavailable_or_non_game_never_triggers_a_third_party_lookup(self):
        with patch.object(evidence.store, 'fetch', side_effect=ValueError), mock_http() as (transport, _, _):
            for bad in ['https://unrelated.invalid/app/123', '0', '123', '..', '12?appid=234']:
                with self.assertRaises(ValueError):
                    evidence.collect(bad, community=True)
            transport.assert_not_called()

    def test_anti_cheat_warning_survives_high_community_score(self):
        item = dict(display_type=2, loc_token=BLOCK)
        explicit = review(steamos_resolved_category=1, steamos_resolved_items=[item])
        reports = dict(tier='gold', total=500, steamid='private', user_text='not displayed')
        with patch.object(evidence.store, 'fetch', return_value=CATALOG), mock_http(explicit, reports) as ctx:
            result = evidence.collect('123', community=True)
            transport, connection, _ = ctx
            self.assertEqual([x.args[0] for x in transport.call_args_list],
                             ['store.steampowered.com', 'www.protondb.com'])
            self.assertEqual(connection.request.call_args.args[1], '/api/v1/reports/summaries/123.json')
        self.assertEqual(result['online'], 'valve_anti_cheat_warning')
        self.assertEqual(result['protondb']['tier'], 'gold')
        self.assertFalse(result['valve']['deck']['anti_cheat_warning'])
        self.assertEqual(result['valve']['steamos']['status'], 'unsupported')
        self.assertNotIn('private', json.dumps(result))
        self.assertNotIn('not displayed', json.dumps(result))
        self.assertNotIn('recommended', result)
        self.assertFalse(result['local_test'])

    def test_conflicts_and_unfamiliar_codes_are_conservative(self):
        with mock_http(review(steamos_resolved_items=[dict(display_type=2, loc_token=BLOCK)], resolved_category=7)):
            data = evidence.valve('123')
        self.assertEqual(data['deck']['status'], 'unknown')
        self.assertEqual(data['steamos'], dict(status='unknown', anti_cheat_warning=True))
        with mock_http(review(resolved_category=1, steamos_resolved_category=0,
                              resolved_items=[dict(display_type=2, loc_token=BLOCK.replace('OS_', 'DeckVerified_'))])):
            self.assertTrue(evidence.valve('123')['deck']['anti_cheat_warning'])

    def test_invalid_source_never_becomes_a_positive_or_hides_other_sources(self):
        for bad in (review(appid=321), review(appid=123.0), review(steamos_resolved_category=True),
                    review(resolved_items=[1]), review(resolved_items=[{}]), review() | {'success': True},
                    b'{"ok":1,"ok":2}', b' ' * (evidence.LIMIT + 1), b'\xff', b'[]'):
            with patch.object(evidence.store, 'fetch', return_value=CATALOG), mock_http(bad, dict(tier='gold', total=1)):
                row = evidence.collect('123', community=True)
                self.assertIsNone(row['valve'])
                self.assertEqual(row['online'], 'unverified')
                self.assertEqual(row['protondb']['reports'], 1)
        for bad in ({}, dict(tier='gold', total=True), dict(tier='custom', total=1),
                    dict(tier='gold', total=4, appid=122), dict(tier='platinum', total=0)):
            with patch.object(evidence.store, 'fetch', return_value=CATALOG), mock_http(review(), bad):
                row = evidence.collect('123', community=True)
                self.assertIsNone(row['protondb'])
                self.assertEqual(row['valve']['steamos']['status'], 'compatible')

    def test_no_redirect_retry_html_or_unexpected_host(self):
        with mock_http() as (transport, connection, response):
            with self.assertRaises(ValueError):
                evidence.public_json('123', 'unrelated.invalid')
            transport.assert_not_called()
            for status, mime in [(302, 'application/json'), (200, 'text/html')]:
                response.status = status
                response.headers.get_content_type.return_value = mime
                with self.assertRaises(ValueError):
                    evidence.valve('123')
            connection.request.side_effect = http.client.HTTPException()
            with self.assertRaises(ValueError):
                evidence.protondb('123')
            response.read.assert_not_called()
            self.assertEqual(connection.close.call_count, 3)


if __name__ == '__main__':
    unittest.main()
