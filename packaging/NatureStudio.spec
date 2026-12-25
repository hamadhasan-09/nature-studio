# Build on 64-bit Windows with the locked Python 3.12 environment.
from pathlib import Path

root = Path(SPECPATH).parent
datas = [
    (str(root / "config" / "studio.yaml"), "config"),
    (str(root / "alembic" / "env.py"), "alembic"),
]
datas += [(str(p), "alembic/versions") for p in (root / "alembic" / "versions").glob("*.py")]

a = Analysis(
    [str(root / "portable_entry.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=["sqlalchemy.dialects.sqlite", "alembic.ddl.sqlite",
                   "alembic.ddl.postgresql", "sqlalchemy.dialects.postgresql.psycopg"],
    excludes=["pytest", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="NatureStudio",
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False,
)
collection = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="NatureStudio")
