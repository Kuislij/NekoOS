"""Verified inputs for one isolated, offline Proton trial outside Steam (#66)."""
import arch_openttd_kit as game
import arch_runtime_kit as runtime

VERSION = '4.0.20261110.268882'
PROTON = 'UMU-Proton-11.0-2e'
ORIGIN = 'https://github.com/Open-Wine-Components/'
INPUTS = {
    'launcher': (ORIGIN + 'umu-launcher/releases/download/1.4.4/umu-launcher-1.4.4-zipapp.tar', 430080,
                 'eb590691841f7fad3fc3ad8fd5db4ccb87849fe7948e62b28ece7a4ee48cc851'),
    'proton': (ORIGIN + f'umu-proton/releases/download/{PROTON}/{PROTON}-x86_64.tar.gz', 507503745,
               '6c5c2fdcef91c5c2a604625ce75008e5a3bada1a5a3317db6dbff2f33211aa9a'),
    'runtime': (f'https://repo.steampowered.com/steamrt4/images/{VERSION}/SteamLinuxRuntime_4.tar.xz', 175327868,
                '44ac1a893aab6d8b602e08f36e857c1aaae268a7842731683b09db83dc627f24'),
    'game': (game.ORIGIN + game.INPUTS[1][0], *game.INPUTS[1][1:3]),
    'graphics': runtime.INPUTS['graphics'],
    'sound': runtime.INPUTS['sound'],
}
# Hashes from the pinned archives, checked again after extraction and after reboot.
LAUNCHER = 'd0005a58602041229cc467dab03dc0c0b9e8cce09a8145b16b7683244cf17804'
VALVE = {
    'VERSIONS.txt': 'f3332ee290f7b011ef23ebcea39ea3f267247d671fb25e0aabcebd7060e000d1',
    '_v2-entry-point': 'ab9beb61c7c614caeb53e70ea0f4a1736d18b71eacb907ab09832db53cf6e46d',
    'pressure-vessel/bin/pv-verify': '974154fb432e23e2bee1f1742326416e7de11d508bbb13a9718a9135e27c4e6e',
    'run': '09d22d27fb71b1f183011d3310062afea0eff3f7d4aaca6a2e389a05803d5fda',
    'toolmanifest.vdf': 'e1c2598db7ae7adfa780b51ee24f391ac0fa11f4049f49aaead0319f8c84d27f',
}
RUNNER = {
    'files/lib/wine/dxvk/x86_64-windows/d3d11.dll':
        '6475d74c1fc5d7aa761219b4222b88fd958b5a449653ee9fa870a21bd04a0225',
    'files/lib/wine/dxvk/x86_64-windows/dxgi.dll':
        '0d0ffa59cf8760a4cdb74928cc47588b4fcd1eebb0812af0fe7aabf1f61b7c2b',
    'files/lib/wine/x86_64-windows/d3d11.dll':
        'c697707c426344ba7066221988a47ccb0b04902c0c56d23635b4c30342e69b93',
    'files/lib/wine/x86_64-windows/dxgi.dll':
        '91d2dc0be7d2d04b4d87a026b99d4129c835bae6e8d9bf2f098b1be66efb8604',
    'files/lib/wine/x86_64-windows/wined3d.dll':
        'aad83c3d1e54edfba1a6b5bf16669cc75f88393269462d061365b5e8a88f1ac4',
    'proton': '196712088843f8b29e8d5c73f68df509aa414213d5cc030590613ba1b381674e',
    'toolmanifest.vdf': 'bb81d44a687cc6f4ea7ae05fa9f0502f35c48e462051809dce3b2a58492e3498',
    'version': '58e38297a1448cb7feadc676f01e92f16a0da45ec0c02d5c477109ec24f21daf',
    'files/lib/wine/x86_64-unix/wine64-preloader': 'cfc840bd4b3ec046dc7812d928c0dbf448d4f918a209ab81f9df51716099e0e1',
    'files/lib/wine/x86_64-unix/ntdll.so': '063a9b41054040e503bab095a3f7580d9d2b5f330879f080f9d7225dd3e3c6c3',
    'files/lib/wine/x86_64-windows/ntdll.dll': 'ac1f84fcd8fce805f23f0d0b918e444870b349ab118a13257ca7cc5257a28976',
    'files/lib/wine/x86_64-windows/kernel32.dll': 'df229390c7085c1b742b491fa933cae7effd7e1f914753c85214a5593b6a32be',
    'files/lib/wine/x86_64-windows/winex11.drv': '535cc2251e7d038f6b14dfedcbb684f7da1cbd56d1f48e0220767da6ca28ded7',
    'files/lib/wine/x86_64-windows/opengl32.dll': 'd3a9ac5e931eabdb40ded834168b904c315dd937ff414bb7c5622e88981dfc37',
    'files/lib/wine/x86_64-windows/xaudio2_8.dll': '88060bfee2a655d33a0c75828d822f0ff12aaeff0ce365451a625eeb37167244',
    'files/lib/wine/x86_64-windows/xaudio2_9.dll': '6781e4e598a7c96c617dee59b2dee60e57c1142a468fe2af0781d34d60092801',
    'files/lib/wine/x86_64-windows/winepulse.drv': '76215de968fb942b9e6df0e0d8f2ccc6f126c06a419c674bccb726615b09f30c',
}


def expected():
    return dict(inputs={k: dict(size=n, sha256=h) for k, (_, n, h) in INPUTS.items()},
                bases={name: dict(size=n, sha256=h) for name, (n, h) in game.BASESETS.items()},
                program=game.EXE, launcher=LAUNCHER, valve=VALVE, runner=RUNNER,
                name=PROTON, version=VERSION)


def program(root):
    return runtime.guest_zip(root, 'arch_proton_guest', expected())
