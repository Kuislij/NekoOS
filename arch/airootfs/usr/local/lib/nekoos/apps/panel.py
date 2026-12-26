#!/usr/bin/env python3
"""Add the app catalog to the stock Xfce dock when creating a new profile."""
import sys
import xml.etree.ElementTree as ET


def add_launcher(channel):
    plugins = channel.find("property[@name='plugins']")
    dock = channel.find("property[@name='panels']/property[@name='panel-2']/property[@name='plugin-ids']")
    if plugins is None or dock is None or dock.get('type') != 'array':
        raise ValueError('Missing Xfce dock in the supplied factory profile')
    if plugins.find(".//value[@value='neko-apps.desktop']") is not None:
        return
    used = {plugin.get('name') for plugin in plugins}
    position = len(dock)
    for index, slot in enumerate(dock):
        name = 'plugin-' + slot.attrib['value']
        plugin = plugins.find(f"property[@name='{name}']")
        if plugin is None:
            raise ValueError('Invalid Xfce dock slot')
        if plugin.find(".//value[@value='xfce4-appfinder.desktop']") is not None:
            position = index
    number = next(i for i in range(1, len(used) + 2) if f'plugin-{i}' not in used)
    item = ET.SubElement(plugins, 'property', name=f'plugin-{number}', type='string', value='launcher')
    entries = ET.SubElement(item, 'property', name='items', type='array')
    ET.SubElement(entries, 'value', type='string', value='neko-apps.desktop')
    dock.insert(position, ET.Element('value', type='int', value=str(number)))


if __name__ == '__main__':
    tree = ET.parse(sys.stdin.buffer)
    add_launcher(tree.getroot())
    ET.indent(tree, space='  ')
    tree.write(sys.stdout.buffer, encoding='utf-8', xml_declaration=True)
