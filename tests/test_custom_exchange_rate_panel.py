import time
from concurrent.futures import Future
from copy import deepcopy
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QToolTip

from src.poetore.exchange_catalog import (
    divination_card_icon_path,
    exchange_catalog_by_id,
)
from src.poetore.exchange_icon_cache import ExchangeIconCache, IconResult
from src.poetore.exchange_rate_cache import ExchangeRateValueCache
from src.poetore.exchange_rate_settings import (
    CHAOS_ORB_ID,
    DIVINE_ORB_ID,
    EXALTED_ORB_ID,
    ExchangeRatePairStore,
    RatePair,
)
from src.poetore.official_exchange import (
    DirectPairPrice,
    ExchangeSyncState,
    SyncCheckResult,
)
from src.ui.app_theme import POETORE_THEME
from src.ui.custom_exchange_rate_panel import (
    RATE_CHECK_INTERVAL_MSEC,
    SYNC_FAILURE_MESSAGES,
    CustomExchangeRatePanel,
    format_display_rate,
)
from src.ui.dialog_theme import UI_METRICS
from src.utils.poe_version_data import POE1, POE2
from tests.test_theme_painter_audit import inspect_paint


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class FakeIconCache:
    def __init__(self, path):
        self.path = path

    def request(self, _kind, _url=None, _filename=None):
        future = Future()
        future.set_result(IconResult(self.path, "placeholder", "svg"))
        return future


class FakeService:
    def __init__(self, results=None, ids=()):
        self.results = results or {}
        self.ids = frozenset(ids)
        self.state = ExchangeSyncState(POE1, "League", None, 0, None, False, False)
        self.queued = []
        self.direct_calls = []

    def direct_pair(self, _version, _league, left, right):
        self.direct_calls.append((left, right))
        return self.results.get(
            (left, right), DirectPairPrice("unavailable", left, right, None, None)
        )

    def sync_state(self, *_args):
        return self.state

    def exchange_item_ids(self, *_args):
        return self.ids

    def queue_sync(self, version, league, *, on_checked):
        self.queued.append((version, league, on_checked))
        return True


def make_panel(
    qapp, tmp_path, *, pairs=None, service=None, version=POE1, icon_cache=None,
):
    default_right = EXALTED_ORB_ID if version == POE2 else CHAOS_ORB_ID
    pairs = pairs if pairs is not None else [RatePair(DIVINE_ORB_ID, default_right)]
    config = {"poetore": {"exchange_rate_pairs": {
        POE1: [pair.to_config() for pair in pairs] if version == POE1 else [],
        POE2: [pair.to_config() for pair in pairs] if version == POE2 else [],
    }}}
    saved = []
    store = ExchangeRatePairStore(config, lambda value: saved.append(deepcopy(value)))
    icon = divination_card_icon_path()
    panel = CustomExchangeRatePanel(
        None,
        poe_version=version,
        store=store,
        league_getter=lambda: "League",
        service=service or FakeService(),
        value_cache=ExchangeRateValueCache(tmp_path / "rates.json"),
        icon_cache=icon_cache or FakeIconCache(icon),
        on_manage=lambda: None,
    )
    panel.resize(800, 600)
    panel.show()
    qapp.processEvents()
    return panel, store, saved


def assert_refresh_status(panel, *lines, league="League", checking=False):
    button = panel.refresh_button
    description = "\n".join((f"リーグ　{league}", *lines))
    action = "交換レートの更新" if checking else "クリックで交換レートを今すぐ更新"
    assert button.toolTip() == (
        f"{action}\n\n{description}\n\n"
        "公式サイトの取引データを自動で取り込みます。\n"
        "データは1時間分ずつ、集計後に公開されます。"
    )
    assert button.accessibleDescription() == description


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (174.36, "174.4"),
        (12.345, "12.3"),
        (1.25, "1.3"),
        (1.04, "1"),
        (0.99994, "0.9999"),
        (0.005735260, "0.005735"),
        (12345, "12,345"),
        (1.5000, "1.5"),
        (372.5, "372.5"),
        (372.8, "372.8"),
    ],
)
def test_rates_use_one_decimal_at_or_above_one_and_significant_digits_below_one(
    value,
    expected,
):
    assert format_display_rate(value) == expected


def test_rate_rows_align_equals_in_shared_columns(qapp, tmp_path):
    ids = list(exchange_catalog_by_id(POE1))[:4]
    pairs = [RatePair(ids[0], ids[2]), RatePair(ids[1], ids[3]), RatePair(ids[2], ids[0])]
    results = {}
    for pair, price in zip(pairs, (152.5, 0.0012341, None), strict=True):
        left, right = pair.left_item_id, pair.right_item_id
        status = "no_trades" if price is None else "available"
        results[left, right] = DirectPairPrice(status, left, right, price, 720)
    panel, *_ = make_panel(qapp, tmp_path, pairs=pairs, service=FakeService(results))
    try:
        for width in (800, 360, 800):
            panel.resize(width, panel.height())
            qapp.processEvents()
            for column in ("LeftName", "Value", "RightName"):
                labels = [
                    row.findChild(QLabel, f"customRate{column}{index}")
                    for index, row in enumerate(panel.row_widgets)
                ]
                assert len({(label.mapTo(panel, QPoint()).x(), label.width()) for label in labels}) == 1
            prefix_starts = []
            for index, expected in enumerate(("1 ＝ 152.5", "1 ＝ 0.001234", "取引データなし")):
                value = panel.row_widgets[index].findChild(QLabel, f"customRateValue{index}")
                assert value.text() == expected
                assert value.toolTip() == ""
                bounds = []
                assert not inspect_paint(value, (expected,), centered=index != 0, text_bounds=bounds)
                if expected.startswith("1 ＝ "):
                    (text_rect,) = bounds
                    prefix_starts.append(value.mapTo(panel, text_rect.topLeft()).x())
            assert prefix_starts[0] == prefix_starts[1]
        cached = panel.value_cache.get(
            POE1,
            "League",
            pairs[1].left_item_id,
            pairs[1].right_item_id,
        )
        assert cached is not None
        assert cached.price == 0.0012341
    finally:
        panel.stop()
        panel.close()


def test_locked_optional_value_cache_does_not_break_rate_rendering(
    qapp, tmp_path, capsys,
):
    pair = RatePair(DIVINE_ORB_ID, CHAOS_ORB_ID)
    service = FakeService({
        (pair.left_item_id, pair.right_item_id): DirectPairPrice(
            "available", pair.left_item_id, pair.right_item_id, 203.9, 720,
        ),
    })

    with (
        patch(
            "src.poetore.exchange_rate_cache.os.replace",
            side_effect=PermissionError(13, "locked", tmp_path / "rates.json"),
        ),
        patch("src.poetore.exchange_rate_cache.time.sleep"),
    ):
        panel, *_ = make_panel(qapp, tmp_path, pairs=[pair], service=service)

    try:
        value = panel.findChild(QLabel, "customRateValue0")
        assert value.text() == "1 ＝ 203.9"
        assert "レートキャッシュの保存を見送りました" in capsys.readouterr().err
    finally:
        panel.stop()
        panel.close()


@pytest.mark.parametrize("count", (0, 1, 6, 7, 10, 19, 20))
def test_zero_through_twenty_rows_have_one_management_entry(
    qapp, tmp_path, count,
):
    ids = list(exchange_catalog_by_id(POE1))
    pairs = [RatePair(ids[index], ids[index + 10]) for index in range(count)]
    panel, *_ = make_panel(qapp, tmp_path, pairs=pairs)
    try:
        assert len(panel.row_widgets) == count
        actions = [button for button in panel.findChildren(QPushButton) if not button.property("rateDelete")]
        assert set(actions) == {panel.manage_button, panel.refresh_button, panel.collapse_button}
        assert len(panel.findChildren(QPushButton)) == count + 3
        assert panel.manage_button.isVisible()
        assert panel.manage_button.text() == ""
        assert not panel.manage_button.icon().isNull()
        assert panel.manage_button.toolTip() and panel.manage_button.accessibleName()
        assert panel.card.isVisible() == bool(count)
    finally:
        panel.stop()
        panel.close()


def test_refresh_button_sits_next_to_manage_button_in_title_row(qapp, tmp_path):
    panel, *_ = make_panel(qapp, tmp_path)
    try:
        title_row = panel.layout().itemAt(0).layout()
        manage = panel.manage_button
        refresh = panel.refresh_button
        assert title_row.indexOf(refresh) == title_row.indexOf(manage) + 1
        assert refresh.y() == manage.y()
        assert refresh.size() == manage.size()
        assert refresh.x() - manage.geometry().right() - 1 == UI_METRICS.inline_gap
        content = panel.scroll_area.widget().layout()
        assert content.count() == 1
        assert content.itemAt(0).widget() is panel.card
    finally:
        panel.stop()
        panel.close()


def test_rate_list_temporarily_collapses_but_management_stays_available(
    qapp, tmp_path,
):
    ids = list(exchange_catalog_by_id(POE1))
    pairs = [RatePair(ids[index], ids[index + 10]) for index in range(10)]
    panel, *_ = make_panel(qapp, tmp_path, pairs=pairs)
    try:
        assert "10件" in panel.display_mode_label.text()
        assert panel.collapse_button.text() == "一覧を隠す"
        assert panel.scroll_area.isVisibleTo(panel)
        assert panel.card.isVisibleTo(panel)

        panel.collapse_button.click()
        qapp.processEvents()

        assert panel.collapse_button.text() == "一覧を表示"
        assert panel.collapse_button.accessibleName() == "交換レート一覧を展開"
        assert panel.scroll_area.isHidden()
        assert not panel.card.isVisibleTo(panel)
        assert panel.manage_button.isVisibleTo(panel)

        panel.collapse_button.click()
        qapp.processEvents()

        assert panel.collapse_button.text() == "一覧を隠す"
        assert panel.scroll_area.isVisibleTo(panel)
        assert panel.card.isVisibleTo(panel)
    finally:
        panel.stop()
        panel.close()


def test_one_row_height_does_not_depend_on_unsettled_parent_layout_hint(
    qapp, tmp_path,
):
    panel, *_ = make_panel(qapp, tmp_path)
    try:
        with patch.object(panel.rows_layout, "sizeHint", return_value=QSize()):
            panel.render_rows()
            qapp.processEvents()

        assert panel.scroll_area.height() >= 88
        assert panel.row_widgets[0].height() >= 38
        assert panel.manage_button.isVisible()
    finally:
        panel.stop()
        panel.close()


def test_available_no_trade_unconfirmed_and_unavailable_are_distinct(qapp, tmp_path):
    ids = list(exchange_catalog_by_id(POE1))[:8]
    pairs = [RatePair(ids[index], ids[index + 4]) for index in range(4)]
    statuses = ("available", "no_trades", "unconfirmed", "unavailable")
    results = {
        (pair.left_item_id, pair.right_item_id): DirectPairPrice(
            status,
            pair.left_item_id,
            pair.right_item_id,
            2.5 if status == "available" else None,
            720,
        )
        for pair, status in zip(pairs, statuses, strict=True)
    }
    panel, *_ = make_panel(qapp, tmp_path, pairs=pairs, service=FakeService(results))
    try:
        values = [
            panel.findChild(QLabel, f"customRateValue{index}").text()
            for index in range(4)
        ]
        assert values == [
            "1 ＝ 2.5", "取引データなし", "価格未確定",
            "最新データを取得できません",
        ]
        assert all(
            panel.findChild(QLabel, f"customRateValue{index}").alignment()
            == Qt.AlignCenter
            for index in range(4)
        )
    finally:
        panel.stop()
        panel.close()


def test_base_currency_quote_keeps_fractional_direct_rate(qapp, tmp_path):
    pair = RatePair(DIVINE_ORB_ID, CHAOS_ORB_ID)
    result = DirectPairPrice(
        "available", DIVINE_ORB_ID, CHAOS_ORB_ID, 372.5, 720
    )
    panel, *_ = make_panel(
        qapp,
        tmp_path,
        pairs=[pair],
        service=FakeService({(DIVINE_ORB_ID, CHAOS_ORB_ID): result}),
    )
    try:
        assert panel.findChild(QLabel, "customRateValue0").text() == "1 ＝ 372.5"
    finally:
        panel.stop()
        panel.close()


def test_delete_reveals_on_row_hover_without_moving_columns(qapp, tmp_path):
    panel, store, saved = make_panel(qapp, tmp_path)
    try:
        row = panel.row_widgets[0]
        delete = row.findChild(QPushButton, "customRateDelete0")
        name = row.findChild(QLabel, "customRateLeftName0")
        value = row.findChild(QLabel, "customRateValue0")
        area = QRect(delete.mapTo(panel, QPoint()), delete.size())
        handle = panel.windowHandle()

        def move_to(widget):
            QTest.mouseMove(handle, widget.mapTo(panel, widget.rect().center()))
            qapp.processEvents()

        def delete_pixels():
            return panel.grab().toImage().copy(area)

        assert delete.toolTip() and delete.accessibleName()
        move_to(panel.manage_button)
        idle = delete_pixels()
        blank = idle.copy()
        blank.fill(idle.pixelColor(0, 0))
        assert idle == blank
        original_value_geometry = value.geometry()
        move_to(name)
        revealed = delete_pixels()
        assert revealed != idle
        move_to(value)
        assert delete_pixels() == revealed
        assert value.geometry() == original_value_geometry
        move_to(panel.manage_button)
        assert delete_pixels() == idle

        panel.manage_button.setFocus(Qt.TabFocusReason)
        QTest.keyClick(panel.manage_button, Qt.Key_Tab)
        assert panel.refresh_button.hasFocus()
        QTest.keyClick(panel.refresh_button, Qt.Key_Tab)
        assert delete.hasFocus()
        assert delete_pixels() != idle
        QTest.keyClick(delete, Qt.Key_Backtab)
        assert panel.refresh_button.hasFocus()
        assert delete_pixels() == idle

        move_to(delete)
        QTest.mouseClick(handle, Qt.LeftButton, Qt.NoModifier, area.center())
        assert store.pairs(POE1) == ()
        assert len(saved) == 1
        assert panel.manage_button.isVisible()
    finally:
        panel.stop()
        panel.close()


def test_removed_scarab_pair_is_not_rendered_or_queried(qapp, tmp_path):
    scarab_id = "Metadata/Items/Scarabs/Example"
    service = FakeService()
    panel, store, saved = make_panel(
        qapp,
        tmp_path,
        pairs=[RatePair(scarab_id, CHAOS_ORB_ID)],
        service=service,
    )
    try:
        assert store.pairs(POE1) == ()
        assert panel.row_widgets == []
        assert service.direct_calls == []
        assert saved == []
    finally:
        panel.stop()
        panel.close()


def test_refresh_progress_and_failure_without_cache(qapp, qtbot, tmp_path):
    service = FakeService()
    panel, *_ = make_panel(qapp, tmp_path, service=service)
    try:
        previous_row = panel.row_widgets[0]
        QTest.mouseClick(panel.refresh_button, Qt.LeftButton)
        assert len(service.queued) == 1
        assert service.queued[0][:2] == (POE1, "League")
        assert not previous_row.isVisible()
        assert_refresh_status(panel, "更新を確認中…", checking=True)
        loading_value = panel.row_widgets[0].findChild(QLabel, "customRateValue0")
        assert loading_value.text() == "最新データ取得中…"
        assert loading_value.toolTip() == ""
        assert "font-size: 12px" in loading_value.styleSheet()
        assert loading_value.sizeHint().width() <= loading_value.width()
        assert not panel.refresh_button.isEnabled()
        QTest.mouseClick(panel.refresh_button, Qt.LeftButton)
        assert len(service.queued) == 1

        panel.activateWindow()
        assert QTest.qWaitForWindowActive(panel)
        handle = panel.windowHandle()
        QTest.mouseMove(handle, panel.manage_button.geometry().center())
        button = panel.refresh_button
        QTest.mouseMove(handle, button.geometry().center())

        def tooltip_visible():
            popup = button.findChild(QLabel, "toolbarTooltip")
            return popup is not None and popup.isVisible()

        qtbot.waitUntil(
            tooltip_visible,
            timeout=2000,
        )
        popup = button.findChild(QLabel, "toolbarTooltip")
        assert popup.text() == button.toolTip()

        callback = service.queued[-1][2]
        callback(SyncCheckResult("failed", POE1, "League", None))
        qapp.processEvents()
        assert_refresh_status(
            panel,
            "取引データを取得できませんでした。",
            "しばらくしてから再度お試しください。",
        )
        assert popup.isVisible()
        assert popup.text() == button.toolTip()
        failed_value = panel.row_widgets[0].findChild(QLabel, "customRateValue0")
        assert failed_value.text() == "最新データを取得できません"
        assert failed_value.toolTip() == ""
        assert panel.refresh_button.isEnabled()
        assert panel.check_timer.interval() == RATE_CHECK_INTERVAL_MSEC
    finally:
        panel.stop()
        panel.close()


def test_initial_rate_tooltip_is_only_on_refresh_button(qapp, tmp_path):
    panel, *_ = make_panel(qapp, tmp_path)
    try:
        assert not panel.card.toolTip()
        assert not panel.refresh_button.text()
        assert not panel.refresh_button.icon().isNull()
        assert panel.refresh_button.accessibleName() == "公式取引データを再取得"
        assert_refresh_status(panel, "取引データはまだ取得していません。")
    finally:
        panel.stop()
        panel.close()


@pytest.mark.parametrize(
    ("status", "manual", "status_lines"),
    [
        ("updated", True, ()),
        ("no_new_data", False, ()),
        ("no_new_data", True, ("新しいデータはまだ公開されていません。",)),
        ("failed", True, (
            "取引データを取得できませんでした。",
            "しばらくしてから再度お試しください。",
        )),
    ],
)
def test_refresh_status_with_hourly_data(qapp, tmp_path, status, manual, status_lines):
    service = FakeService()
    panel, *_ = make_panel(qapp, tmp_path, service=service)
    try:
        panel.refresh(manual=manual)
        assert not panel.refresh_button.isEnabled()
        end_hour = 1795064400  # 2026-11-19 05:00 UTC
        service.state = ExchangeSyncState(POE1, "League", end_hour, end_hour, 0, False, True)
        _, _, on_checked = service.queued[-1]
        on_checked(SyncCheckResult(status, POE1, "League", end_hour))
        qapp.processEvents()
        assert_refresh_status(
            panel, *status_lines, "取得済みデータは11月19日 14時台まで（日本時間）"
        )
        assert panel.refresh_button.isEnabled()
    finally:
        panel.stop()
        panel.close()


def test_pending_new_league_status_explains_automatic_retry(qapp, tmp_path):
    service = FakeService()
    panel, *_ = make_panel(qapp, tmp_path, service=service)
    try:
        panel.refresh()
        callback = service.queued[-1][2]
        callback(SyncCheckResult("no_market_data", POE1, "League", 720))
        qapp.processEvents()
        assert_refresh_status(panel, "このリーグにはまだ取引データがありません。")
        panel.render_rows()
        assert_refresh_status(panel, "このリーグにはまだ取引データがありません。")
        assert panel.check_timer.isActive()
    finally:
        panel.stop()
        panel.close()


@pytest.mark.parametrize("reason", tuple(SYNC_FAILURE_MESSAGES))
def test_failed_sync_shows_safe_specific_reason(qapp, tmp_path, reason):
    service = FakeService()
    panel, *_ = make_panel(qapp, tmp_path, service=service)
    try:
        panel.refresh()
        callback = service.queued[-1][2]
        callback(SyncCheckResult(
            "failed", POE1, "League", None,
            error_type="PrivateImplementationError",
            failure_reason=reason,
        ))
        qapp.processEvents()
        assert SYNC_FAILURE_MESSAGES[reason] in panel.refresh_button.accessibleDescription()
        assert SYNC_FAILURE_MESSAGES[reason] in panel.refresh_button.toolTip()
        assert "PrivateImplementationError" not in panel.refresh_button.toolTip()
    finally:
        panel.stop()
        panel.close()


def test_status_when_showing_saved_rates_before_and_after_failed_refresh(qapp, tmp_path):
    service = FakeService()
    panel, *_ = make_panel(qapp, tmp_path, service=service)
    try:
        panel.value_cache.put(
            POE1, "League", DIVINE_ORB_ID, CHAOS_ORB_ID, 372.5, 720,
            confirmed_at=time.time() - 2.5 * 3600,
        )
        panel.render_rows()
        cached_lines = (
            "保存済みのレートを表示しています。",
            "最後に保存したレートは2時間前に確認しました。",
        )
        assert_refresh_status(panel, *cached_lines)

        panel.refresh()
        service.queued[-1][2](SyncCheckResult("failed", POE1, "League", None))
        qapp.processEvents()
        assert_refresh_status(
            panel,
            "取引データを取得できませんでした。",
            "しばらくしてから再度お試しください。",
            *cached_lines,
        )
        label = panel.row_widgets[0].findChild(QLabel, "customRateValue0")
        assert label.text() == "1 ＝ 372.5"
        assert panel.refresh_button.isEnabled()
    finally:
        panel.stop()
        panel.close()


def test_outdated_check_cannot_replace_refresh_tooltip_for_current_league(qapp, tmp_path):
    service = FakeService()
    panel, *_ = make_panel(qapp, tmp_path, service=service)
    try:
        panel.refresh()
        panel.league_getter = lambda: "Other League"
        panel.refresh()
        service.queued[0][2](SyncCheckResult("failed", POE1, "League", None))
        qapp.processEvents()
        assert_refresh_status(panel, "更新を確認中…", league="Other League", checking=True)
        assert not panel.refresh_button.isEnabled()

        service.queued[1][2](SyncCheckResult("no_market_data", POE1, "Other League", 720))
        qapp.processEvents()
        assert_refresh_status(
            panel, "このリーグにはまだ取引データがありません。", league="Other League"
        )
        assert panel.refresh_button.isEnabled()
    finally:
        panel.stop()
        panel.close()


def test_tooltips_use_high_contrast_dark_theme(qapp, tmp_path):
    panel, *_ = make_panel(qapp, tmp_path)
    try:
        style = panel.styleSheet()
        assert "QToolTip" in style
        assert f"color: {POETORE_THEME.text}" in style
        assert f"background-color: {POETORE_THEME.background}" in style
        assert "border: 1px solid" in style
    finally:
        panel.stop()
        panel.close()


def test_row_tooltips_only_reveal_elided_text(qapp, tmp_path):
    panel, *_ = make_panel(qapp, tmp_path)
    try:
        row = panel.row_widgets[0]
        for label in row.findChildren(QLabel):
            assert label.toolTip() == ""

        label = row.findChild(QLabel, "customRateLeftName0")
        assert label.accessibleName() == label.text()
        assert label._display_text(label.width()) == label.text()
        pos = label.rect().center()
        qapp.sendEvent(label, QHelpEvent(QEvent.ToolTip, pos, label.mapToGlobal(pos)))
        assert not QToolTip.isVisible()

        label.setFixedWidth(label.fontMetrics().horizontalAdvance("…") + 1)
        assert label._display_text(label.width()).endswith("…")
        pos = label.rect().center()
        qapp.sendEvent(label, QHelpEvent(QEvent.ToolTip, pos, label.mapToGlobal(pos)))
        assert QToolTip.isVisible()
        assert QToolTip.text() == label.text()
    finally:
        QToolTip.hideText()
        panel.stop()
        panel.close()


def test_names_use_heading_accent_and_cached_icons_render(qapp, tmp_path):
    panel, *_ = make_panel(qapp, tmp_path)
    try:
        qapp.processEvents()
        for side in ("Left", "Right"):
            name = panel.findChild(QLabel, f"customRate{side}Name0")
            assert POETORE_THEME.accent in name.styleSheet()
        icon_labels = [
            label
            for label in panel.findChildren(QLabel)
            if label.objectName().startswith("customRateIcon-")
        ]
        assert len(icon_labels) == 2
        assert all(label.pixmap() is not None and not label.pixmap().isNull()
                   for label in icon_labels)
    finally:
        panel.stop()
        panel.close()


def test_message_in_a_bottle_uses_bundled_icon_in_main_rate_row(qapp, tmp_path):
    item_id = "Metadata/Items/Deepwater/DeepwaterBottledItem"
    cache = ExchangeIconCache(
        tmp_path / "icons",
        fetcher=lambda _url: (_ for _ in ()).throw(
            AssertionError("bundled icon must not fetch")
        ),
    )
    panel, *_ = make_panel(
        qapp,
        tmp_path,
        pairs=[RatePair(item_id, CHAOS_ORB_ID)],
        icon_cache=cache,
    )
    try:
        qapp.processEvents()
        qapp.processEvents()
        icon = panel.findChild(QLabel, f"customRateIcon-left-{item_id}")
        assert icon is not None
        assert icon.pixmap() is not None and not icon.pixmap().isNull()
    finally:
        panel.stop()
        panel.close()
        cache.close()
