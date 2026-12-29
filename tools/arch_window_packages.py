"""Optional local window transport, only on the dedicated offline QA medium.

Complete pacman -Sp --needed xpra xorg-server-xvfb against the reviewed
2026/09/29 desktop. Verify the archive metadata and detached signature
exactly like the Xephyr baseline. Do not install any of this in the Live ISO.
"""

PACKAGES = {
    'python-cairo-1.29.1-1': ('python-cairo-1.29.1-1-x86_64.pkg.tar.zst', 101924,
        'c03ea810f4e7c44e672971180e51387d3f110eef0aa2367b03f0dfa6bfecfeca'),
    'python-packaging-26.3-1': ('python-packaging-26.3-1-any.pkg.tar.zst', 263904,
        'b6020d9f99a21fe3b209c7e4253c33ba36e644e8d75a9cac6af5ca0fe4fb1e6c'),
    'libyuv-r2921+644251f25-1': ('libyuv-r2921+644251f25-1-x86_64.pkg.tar.zst', 269130,
        '953c7ee536b35be829a3cc8c614f9a0b553830f5d4d030f35fc452d0199612ce'),
    'libavif-1.4.2-1': ('libavif-1.4.2-1-x86_64.pkg.tar.zst', 322252,
        '296986d8795009e86279608a311c580154d84b82d53365495d76cf28ef375441'),
    'libraqm-0.11.0-1': ('libraqm-0.11.0-1-x86_64.pkg.tar.zst', 40283,
        '205027d2395411e46fa442673ff24b2bd21ae464ce3ee6bc72b71f9efda60082'),
    'libimagequant-4.4.1-2': ('libimagequant-4.4.1-2-x86_64.pkg.tar.zst', 271926,
        'c26846108d4cf718c844bcdf2323293d5cc5c9f847e891bd95239efbcf34e24b'),
    'python-pillow-12.3.0-1': ('python-pillow-12.3.0-1-x86_64.pkg.tar.zst', 977436,
        '623cbe9a6f99f4bb7fbeda45382514637988e1a90814b87c44670b669899573e'),
    'python-lz4-4.4.5-2': ('python-lz4-4.4.5-2-x86_64.pkg.tar.zst', 42296,
        'c8a34decf5e15cfbaa54a12c93c2919b7c12297fd1d031f86addd7805f5e09cc'),
    'xf86-video-dummy-0.4.1-3': ('xf86-video-dummy-0.4.1-3-x86_64.pkg.tar.zst', 10541,
        '07123c812258c5d2221995265c205d62919b39b56f323fb0a467211eecd21f87'),
    'python-netifaces-0.11.0-9': ('python-netifaces-0.11.0-9-x86_64.pkg.tar.zst', 15059,
        'b5295b9bf15a2149ca3db79d31243a513117c473aac078dc062d78500a623283'),
    'python-rencode-1.0.9-1': ('python-rencode-1.0.9-1-x86_64.pkg.tar.zst', 66960,
        '7b14cb53415f3e9bec4768ac90c8c2f00f9a16e2ec3b5beb9ae12538df445fda'),
    'glu-9.0.3-3': ('glu-9.0.3-3-x86_64.pkg.tar.zst', 160043,
        'a981608b5a1c7d6cdee0e71385035dc45ada61dc1221429adde16909e17222e6'),
    'freeglut-3.8.0-1': ('freeglut-3.8.0-1-x86_64.pkg.tar.zst', 189103,
        '654537d5b3652fb115b018fcb971074929cf9e5101279c3e16bfd296052334ee'),
    'python-opengl-3.1.10-3': ('python-opengl-3.1.10-3-any.pkg.tar.zst', 2186651,
        'd5025f158780e2c4a738c52647c714fdb9fb97af331d541c3959addc1c43d57f'),
    'xpra-6.4.4-1': ('xpra-6.4.4-1-x86_64.pkg.tar.zst', 12200784,
        '5ed9f3003501711a75d8bc7f04b36f4c151f1fd1659166e01d40c32ee99e2890'),
    'xorg-server-xvfb-21.1.24-1': ('xorg-server-xvfb-21.1.24-1-x86_64.pkg.tar.zst', 873434,
        '7f2116f869aedf51eb899dcfee4cf1f3bf6f9f42c71e089dcdbc0907d529e985'),
}
