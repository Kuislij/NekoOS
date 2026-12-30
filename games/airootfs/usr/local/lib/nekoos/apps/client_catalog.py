"""Signed Linux launchers with per-user downloads in the personal games profile."""
import discord_client
import steam_client

CLIENTS = {c.IDENTITY: c for c in (steam_client, discord_client)}


def catalog_item(client):
    upstream, revision = client.VERSION.split(':')[-1].rsplit('-', 1)
    variant = dict(provider='arch', channel=client.CHANNEL, package=client.PACKAGE, publisher=client.PUBLISHER,
                   edition='desktop', architecture='x86_64', upstream=upstream, revision=revision,
                   package_version=client.VERSION, requires=['glibc', 'dbus', 'x11', *client.INTERFACES],
                   features=[client.PACKAGE + '-launcher'],
                   access=['user-files', 'network', 'x11', 'session-bus', 'audio', 'gpu'],
                   availability='present', trust='verified', compatibility='verified',
                   checked_on='2026-12-30', evidence='docs/steam.md')
    return dict(id=client.IDENTITY, name=client.NAME, publisher=client.PUBLISHER, summary=client.SUMMARY,
                versions=[upstream], variants=[variant])


def enrich(catalog, launchers):
    catalog['interfaces'].append('multilib')
    for identity, client in CLIENTS.items():
        if launchers.get(identity) != (client.PACKAGE, client.PACKAGE + '.desktop'):
            raise ValueError('Не совпадают пакет и ярлык загрузчика для Linux.')
        catalog['applications'].append(catalog_item(client))


def presentation(identity):
    client = CLIENTS[identity]
    return dict(client.status(), disclosure=client.DISCLOSURE, game_choice=client is steam_client)
