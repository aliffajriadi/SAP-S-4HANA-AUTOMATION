# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=[],
    datas=[('templates/PP004.xlsx', '.'), ('templates/PP003.xlsx', '.'), ('templates/PP006.xlsx', '.')],
    hiddenimports=['openpyxl', 'win32com.client', 'pythoncom', 'pywintypes', 'dialogs', 'app_paths', 'sap_core', 'blocks.bom', 'blocks.cs02', 'blocks.mm03', 'blocks.planned_order', 'blocks.pp04', 'blocks.upload_pro'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='sap_pro_chain',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
