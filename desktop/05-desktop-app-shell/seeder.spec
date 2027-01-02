# -*- mode: python ; coding: utf-8 -*-

import os
import shutil
from PyInstaller.utils.hooks import collect_all

block_cipher = None
ctk_datas, ctk_binaries, ctk_hiddenimports = collect_all('customtkinter')
bundle_datas = []
assets_dir = os.path.join(SPECPATH, 'assets')
if os.path.isdir(assets_dir):
    bundle_datas.append((assets_dir, 'assets'))
petals_runtime = os.path.abspath(os.path.join(SPECPATH, '..', '06-petals-runtime'))
if not os.path.isfile(os.path.join(petals_runtime, 'Dockerfile')):
    raise RuntimeError('Petals runtime recipe is missing')
from pathlib import Path
runtime_root = Path(petals_runtime)
runtime_sources = sorted(runtime_root.glob('*.py'))
runtime_sources += [runtime_root / 'Dockerfile', runtime_root / 'Dockerfile.cuda']
runtime_sources += sorted(runtime_root.glob('requirements*.txt'))
runtime_sources += sorted(runtime_root.glob('*.whl'))
bundle_datas.extend((str(path), 'petals-runtime') for path in runtime_sources if path.is_file())
bundle_datas.extend(ctk_datas)

a = Analysis(
    ['production_seeder.py'],
    pathex=['.'],
    binaries=ctk_binaries,
    datas=bundle_datas,
    hiddenimports=[
        'petals_control',
        'rent_limits',
        'hardware_details',
        'provider_views',
        'provider_update',
        'release_key',
        'cryptography.hazmat.primitives.asymmetric.ed25519',
        'customtkinter',
        'psutil',
        'websockets',
        'asyncio',
    ] + ctk_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='ComputeTorrent_Seeder',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # No console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico' if os.path.exists('assets/icon.ico') else None,
)
