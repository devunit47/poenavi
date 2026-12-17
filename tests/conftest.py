"""Global pytest isolation for files that PoENavi normally writes per user."""

import os
import tempfile

import pytest

_TEST_USER_DATA_DIR = tempfile.mkdtemp(prefix="poenavi-pytest-user-data-")
os.environ.setdefault("POENAVI_USER_DATA_DIR", _TEST_USER_DATA_DIR)
# 実運用用daemon writerをpytest終了時のQt teardownへ残さない。
os.environ.setdefault("POETORE_DISABLE_PERFORMANCE_LOG", "1")
# テスト中のQtウィンドウを実画面に表示しない。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def isolated_bundled_font(qapp, monkeypatch):
    from PySide6.QtGui import QFontDatabase

    font = qapp.font()
    family = qapp.property("bundledUiFontFamily")
    font_ids = []
    add_font = QFontDatabase.addApplicationFont

    def register_font(path):
        font_id = add_font(path)
        if font_id != -1:
            font_ids.append(font_id)
        return font_id

    monkeypatch.setattr(QFontDatabase, "addApplicationFont", register_font)
    yield
    qapp.setFont(font)
    qapp.setProperty("bundledUiFontFamily", family)
    for font_id in font_ids:
        QFontDatabase.removeApplicationFont(font_id)


@pytest.fixture(scope="session")
def fork_updater_tree(tmp_path_factory):
    """Exercise the fork candidate without changing any release input."""
    from pathlib import Path
    import subprocess

    root = Path(__file__).resolve().parents[1]
    tree = tmp_path_factory.mktemp("fork-updater")
    for name in ("updater_main.py", "src/update/updater_engine.py", "src/update/artifacts.py"):
        target = tree / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / name).read_text(encoding="utf8").encode("utf8"))
    patch = root / "patches/fork-updater.patch"
    subprocess.run(
        ["git", "apply", "--no-index", "-"], cwd=tree, check=True,
        input=patch.read_text(encoding="utf8").encode("utf8"),
    )
    return tree
