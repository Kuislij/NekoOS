#!/usr/bin/env python3
"""Read public compatibility evidence for one explicitly selected Steam game.

For the test lab. No Steam account, installed library, game settings or NekoOS
measurements are read or written. Only the numeric AppID enters the requests.
"""
import argparse
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'games/airootfs/usr/local/lib/nekoos/apps'))
import game_sources as store

COMMUNITY = 'www.protondb.com'
DECK = ('unknown', 'unsupported', 'playable', 'verified')
STEAMOS = ('unknown', 'unsupported', 'compatible')
TIERS = ('platinum', 'gold', 'silver', 'bronze', 'borked', 'pending', 'native')
LIMIT = 128 * 1024


def public_json(key, service):
    # Both origins and both query formats are fixed. No referrers, redirects,
    # credentials, proxy URLs, tracking strings or caller-supplied headers.
    key = store.appid(key)
    if service == 'valve':
        host = store.STORE
        path = f'/saleaction/ajaxgetdeckappcompatibilityreport?nAppID={key}'
    elif service == 'protondb':
        host = COMMUNITY
        path = f'/api/v1/reports/summaries/{key}.json'
    else:
        raise ValueError('Unknown source')
    connection = http.client.HTTPSConnection(host, timeout=7)
    try:
        connection.request('GET', path, headers={'Accept': 'application/json', 'User-Agent': 'NekoOS/1'})
        response = connection.getresponse()
        if response.status != 200 or response.headers.get_content_type() != 'application/json':
            raise ValueError('Missing source')
        raw = response.read(LIMIT + 1)
        if not 0 < len(raw) <= LIMIT:
            raise ValueError('Invalid response length')
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=store.unique)
        if not isinstance(doc, dict):
            raise ValueError('Unexpected response')
        return doc
    except (OSError, http.client.HTTPException, RecursionError, ValueError):
        raise ValueError('Public summary unavailable') from None
    finally:
        connection.close()


def target(row, prefix, categories, token):
    code = row.get(prefix + 'resolved_category', 0)
    items = row.get(prefix + 'resolved_items', [])
    if type(code) is not int or not isinstance(items, list) or len(items) > 256:
        raise ValueError('Invalid category')
    status = categories[code] if 0 <= code < len(categories) else 'unknown'
    blocked = False
    for item in items:
        if (not isinstance(item, dict) or type(item.get('display_type')) is not int
                or not isinstance(item.get('loc_token'), str)):
            raise ValueError('Invalid review item')
        if item['display_type'] == 2 and item['loc_token'] == token:
            blocked = True
    # A missing warning never proves that multiplayer works. A contradiction
    # must not turn a blocking review item into a positive assessment.
    if blocked and status != 'unsupported':
        status = 'unknown'
    return dict(status=status, anti_cheat_warning=blocked)


def valve(key):
    doc = public_json(key, 'valve')
    row = doc.get('results')
    if (type(doc.get('success')) is not int or doc['success'] != 1 or not isinstance(row, dict)
            or type(row.get('appid')) is not int or row['appid'] != int(key)):
        raise ValueError('No matching Valve review')
    return dict(deck=target(row, '', DECK, '#SteamDeckVerified_TestResult_UnsupportedAntiCheatConfiguration'),
                steamos=target(row, 'steamos_', STEAMOS, '#SteamOS_TestResult_UnsupportedAntiCheatConfiguration'))


def protondb(key):
    doc = public_json(key, 'protondb')
    total = doc.get('total')
    if (doc.get('tier') not in TIERS or type(total) is not int or not 1 <= total <= 2**31 - 1
            or any(name in doc and (type(doc[name]) is not int or doc[name] != int(key))
                   for name in ('appid', 'appId', 'steamAppId'))):
        raise ValueError('No matching community summary')
    # The summaries endpoint normally omits AppID, BuildID and dates.
    return dict(tier=doc['tier'], reports=total, identity='request_path',
                url=f'https://{COMMUNITY}/app/{key}')


def collect(identity, *, community=False):
    key = store.appid(identity)
    platforms = store.fetch(key)
    result = dict(appid=key, platforms=platforms, local_test=False, online='unverified',
                  retrieved_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    try:
        result['valve'] = review = valve(key)
        if any(item['anti_cheat_warning'] for item in review.values()):
            result['online'] = 'valve_anti_cheat_warning'
    except ValueError:
        result['valve'] = None
    if community:
        try:
            result['protondb'] = protondb(key)
        except ValueError:
            result['protondb'] = None
    return result


def main():
    parser = argparse.ArgumentParser(description='Сведения о выбранной игре без запуска и изменения Steam.',
                                     allow_abbrev=False)
    parser.add_argument('--valve', required=True, metavar='APPID', help='Отправить один номер игры в магазин Steam')
    parser.add_argument('--protondb', action='store_true', help='Отдельно отправить этот же номер в ProtonDB')
    args = parser.parse_args()
    try:
        result = collect(args.valve, community=args.protondb)
    except ValueError as exc:
        parser.exit(1, str(exc) + '\n')
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
