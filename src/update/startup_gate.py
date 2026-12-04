"""両起動モードで共通利用する起動時アップデート確認。"""

import logging

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox

from src import version
from src.ui.update_dialogs import (
    UpdateAvailableDialog,
    UpdateProgressDialog,
    show_update_message,
)
from src.update.qt_controller import CHECK_TIMEOUT_MS, UpdateController
from src.update.release_client import ReleaseInfo, get_test_release_tag, is_auto_update_supported
from src.utils.config_manager import ConfigManager

DOWNLOAD_INACTIVITY_TIMEOUT_MS = 60_000


def _disconnect(signal, slot) -> None:
    try:
        signal.disconnect(slot)
    except (RuntimeError, TypeError):
        pass


UPDATE_CHECK_INTERVAL_MS = 60 * 60 * 1000
logger = logging.getLogger(__name__)


def shared_update_controller() -> UpdateController:
    """起動時ゲートと両モードで使うアプリ内共通の更新コントローラー。"""
    app = QCoreApplication.instance()
    controller = getattr(app, "_shared_update_controller", None)
    if controller is None:
        controller = UpdateController(app)
        if app is not None:
            app._shared_update_controller = controller
    return controller


def record_update_check_result(config: dict, release: ReleaseInfo | None) -> None:
    """確認に成功した時点の更新情報を保存する。"""
    version = release.version if release is not None else ""
    if config.get("notified_update_version", "") == version:
        return
    try:
        ConfigManager.save_config({**config, "notified_update_version": version})
    except Exception:
        logger.warning("更新通知のバージョンを保存できませんでした。", exc_info=True)
        return
    config["notified_update_version"] = version


def _run_update_gate(
    config: dict, parent=None, manual: bool = False, *, controller=None,
) -> bool:
    """更新確認を完了し、通常起動を続ける場合はTrueを返す。"""
    join_running_check = controller is not None
    if controller is None:
        controller = UpdateController(parent)
    notified_version = config.get("notified_update_version")
    check_loop = QEventLoop()
    result = None
    check_watchdog = QTimer()
    check_watchdog.setSingleShot(True)

    def on_finished(release, _manual):
        nonlocal result
        result = release, None
        check_loop.quit()

    def on_failed(message, _manual):
        nonlocal result
        result = None, message
        check_loop.quit()

    def on_check_timeout():
        on_failed("更新確認がタイムアウトしました。", manual)

    controller.check_finished.connect(on_finished)
    controller.check_failed.connect(on_failed)
    check_watchdog.timeout.connect(on_check_timeout)
    try:
        if not (join_running_check and controller.checking):
            if controller.check(manual) is False:
                on_failed("別の更新確認処理が実行中です。", manual)
        if result is None:
            check_watchdog.start(CHECK_TIMEOUT_MS)
            check_loop.exec()
    finally:
        check_watchdog.stop()
        _disconnect(controller.check_finished, on_finished)
        _disconnect(controller.check_failed, on_failed)

    if result is None:
        return True
    release, error = result
    if error is None:
        record_update_check_result(config, release)
    if release is None:
        if manual:
            if error is not None:
                show_update_message(
                    parent,
                    QMessageBox.Warning,
                    "アップデート",
                    f"更新を確認できませんでした。\n{error}",
                )
            else:
                show_update_message(
                    parent,
                    QMessageBox.Information,
                    "アップデート",
                    "最新バージョンです。",
                )
        return True
    if not manual and notified_version == release.version:
        return True

    return offer_update(release, parent, controller)


def offer_update(release: ReleaseInfo, parent, controller: UpdateController) -> bool:
    """確認済みリリースの更新画面を開き、通常起動を続ける場合はTrueを返す。"""
    supported = is_auto_update_supported()
    dialog = UpdateAvailableDialog(release, supported, parent)
    if not dialog.exec():
        return True
    if not supported:
        QDesktopServices.openUrl(QUrl(release.page_url))
        return True

    progress = UpdateProgressDialog(release.version, parent)
    progress.cancel_requested.connect(controller.cancel_download)
    download_loop = QEventLoop()
    download_result = {"archive": None, "error": None, "cancelled": False}
    download_active = True
    download_watchdog = QTimer()
    download_watchdog.setSingleShot(True)

    def on_progress(done, total):
        if not download_active:
            return
        progress.set_progress(done, total)
        download_watchdog.start(DOWNLOAD_INACTIVITY_TIMEOUT_MS)

    def on_ready(archive, _release):
        if not download_active:
            return
        download_result["archive"] = archive
        download_loop.quit()

    def on_download_failed(message):
        if not download_active:
            return
        download_result["error"] = message
        download_loop.quit()

    def on_cancelled():
        if not download_active:
            return
        if download_result["error"] is None:
            download_result["cancelled"] = True
        download_loop.quit()

    def on_download_timeout():
        if not download_active:
            return
        download_result["error"] = (
            "ダウンロードが一定時間進まなかったため中止しました。"
        )
        download_loop.quit()
        controller.cancel_download()

    def start_download():
        if not controller.download(release):
            download_result["error"] = "別のダウンロード処理が実行中です。"
            download_loop.quit()
            return
        download_watchdog.start(DOWNLOAD_INACTIVITY_TIMEOUT_MS)

    controller.download_progress.connect(on_progress)
    controller.download_ready.connect(on_ready)
    controller.download_failed.connect(on_download_failed)
    controller.download_cancelled.connect(on_cancelled)
    download_watchdog.timeout.connect(on_download_timeout)
    try:
        progress.show()
        QTimer.singleShot(0, start_download)
        download_loop.exec()
    finally:
        download_active = False
        download_watchdog.stop()
        _disconnect(controller.download_progress, on_progress)
        _disconnect(controller.download_ready, on_ready)
        _disconnect(controller.download_failed, on_download_failed)
        _disconnect(controller.download_cancelled, on_cancelled)
        _disconnect(progress.cancel_requested, controller.cancel_download)
        progress.close()

    if download_result["cancelled"]:
        return True
    if download_result["error"] or download_result["archive"] is None:
        error = download_result["error"] or "更新ファイルを取得できませんでした。"
        show_update_message(
            parent,
            QMessageBox.Warning,
            "アップデート",
            f"更新をダウンロードできませんでした。\n{error}",
        )
        return True

    answer = show_update_message(
        parent,
        QMessageBox.Question,
        "アップデートを適用",
        f"v{release.version} の検証が完了しました。\n"
        "アプリを終了して更新しますか？",
        QMessageBox.Yes | QMessageBox.No,
        QMessageBox.Yes,
    )
    if answer != QMessageBox.Yes:
        return True
    try:
        controller.launch_updater(download_result["archive"])
    except Exception as exc:
        show_update_message(
            parent,
            QMessageBox.Critical,
            "アップデート",
            str(exc),
        )
        return True
    return False


def run_startup_update_gate(config: dict, parent=None) -> bool:
    """起動時の自動更新確認を行う。"""
    if version.IS_FORK and not get_test_release_tag():
        return True
    return _run_update_gate(config, parent, controller=shared_update_controller())


def run_manual_update_check(
    config: dict, parent=None, *, controller: UpdateController | None = None,
) -> bool:
    """ユーザー操作による更新確認を行い、同じ版の再通知も許可する。"""
    return _run_update_gate(config, parent, manual=True, controller=controller)
