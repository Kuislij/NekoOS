#!/usr/bin/env python3
"""Install the catalog and volume controls when creating a new Xfce profile."""
import sys
import xml.etree.ElementTree as ET


def plugin_slots(channel, panel):
    plugins = channel.find("property[@name='plugins']")
    slots = channel.find(f"property[@name='panels']/property[@name='{panel}']/property[@name='plugin-ids']")
    if plugins is None or slots is None or slots.get('type') != 'array':
        raise ValueError(f'Missing Xfce {panel} in the supplied factory profile')
    used = {plugin.get('name') for plugin in plugins}
    number = next(i for i in range(1, len(used) + 2) if f'plugin-{i}' not in used)
    entries = []
    for slot in slots:
        name = 'plugin-' + slot.attrib['value']
        plugin = plugins.find(f"property[@name='{name}']")
        if plugin is None:
            raise ValueError('Invalid Xfce panel slot')
        entries.append(plugin)
    return plugins, slots, entries, number


def add_volume(channel):
    plugins, bar, entries, number = plugin_slots(channel, 'panel-1')
    if plugins.find("property[@value='pulseaudio']") is not None:
        return
    position = next((i for i, p in enumerate(entries) if p.get('value') == 'clock'), len(bar))
    ET.SubElement(plugins, 'property', name=f'plugin-{number}', type='string', value='pulseaudio')
    bar.insert(position, ET.Element('value', type='int', value=str(number)))


def add_launcher(channel):
    plugins, dock, slots, number = plugin_slots(channel, 'panel-2')
    if plugins.find(".//value[@value='neko-apps.desktop']") is not None:
        return
    position = len(dock)
    for index, plugin in enumerate(slots):
        if plugin.find(".//value[@value='xfce4-appfinder.desktop']") is not None:
            position = index
    item = ET.SubElement(plugins, 'property', name=f'plugin-{number}', type='string', value='launcher')
    entries = ET.SubElement(item, 'property', name='items', type='array')
    ET.SubElement(entries, 'value', type='string', value='neko-apps.desktop')
    dock.insert(position, ET.Element('value', type='int', value=str(number)))


if __name__ == '__main__':
    tree = ET.parse(sys.stdin.buffer)
    add_launcher(tree.getroot())
    add_volume(tree.getroot())
    ET.indent(tree, space='  ')
    tree.write(sys.stdout.buffer, encoding='utf-8', xml_declaration=True)
