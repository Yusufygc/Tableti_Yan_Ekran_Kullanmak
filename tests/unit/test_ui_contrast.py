"""Arayüz kontrastı (WCAG AA >= 4.5:1), QML yerleşim/erişilebilirlik ve CLI argüman testleri."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtGui import QAccessible

import main
from src.services.project_service import ProjectService
from src.ui.controller_app import THEME_COLORS, ControllerWindow

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _srgb_channel_luminance(value_255: int) -> float:
    s = value_255 / 255.0
    return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_color: str) -> float:
    cleaned = hex_color.lstrip("#")
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    return (
        0.2126 * _srgb_channel_luminance(r)
        + 0.7152 * _srgb_channel_luminance(g)
        + 0.0722 * _srgb_channel_luminance(b)
    )


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    lum1 = _relative_luminance(fg_hex)
    lum2 = _relative_luminance(bg_hex)
    brightest = max(lum1, lum2)
    darkest = min(lum1, lum2)
    return (brightest + 0.05) / (darkest + 0.05)


def test_theme_colors_meet_wcag_aa_contrast() -> None:
    for pair_name, (fg, bg) in THEME_COLORS.items():
        ratio = contrast_ratio(fg, bg)
        assert ratio >= 4.5, f"'{pair_name}' ({fg} / {bg}) kontrast oranı yetersiz: {ratio:.2f}:1 (< 4.5:1)"


def test_tablet_html_accessibility_and_offline_readiness() -> None:
    html_path = PROJECT_ROOT / "src" / "ui" / "client_assets" / "index.html"
    content = html_path.read_text(encoding="utf-8")

    # Erişilebilirlik öznitelikleri ve klavye odak halkası kontrolü
    assert 'aria-label="3. Ekran Kontrolleri"' in content
    assert 'id="orientBtn"' in content
    assert ":focus-visible" in content
    assert 'tabindex="0"' in content

    # Dış ağ / CDN bağımlılığı olmamalı (%100 yerel USB çalışması)
    assert "http://" not in content and "https://" not in content


def test_main_cli_arg_parsing() -> None:
    args = main.parse_args(["--cli", "--monitor", "3", "--mode", "reading", "--no-touch"])
    assert args.cli is True
    assert args.monitor == 3
    assert args.mode == "reading"
    assert args.no_touch is True


def test_qml_layout_viewmodel_bridge_and_accessibility() -> None:
    """
    proje-altyapi-rehberi.md Bölüm 4.5:
    - QML ekransız çizimle yüklenir, kart boyutları ve üst üste binmeme doğrulanır.
    - ViewModel <-> QML veri köprüsü doğrulanır.
    - QAccessible.setActive(True) + queryAccessibleInterface ile Accessible.name doğrulanır.
    """
    QAccessible.setActive(True)
    svc = ProjectService()
    win = ControllerWindow(service=svc)
    try:
        assert not win._timer.isActive()
        roots = win.engine.rootObjects()
        assert len(roots) == 1
        root_obj = roots[0]
        win.app.processEvents()

        # 1. Ana ekran (primaryScreen) ortalama kontrolü
        primary = win.app.primaryScreen()
        if primary is not None:
            avail = primary.availableGeometry()
            win_x = int(root_obj.property("x"))
            win_y = int(root_obj.property("y"))
            win_w = int(root_obj.property("width"))
            win_h = int(root_obj.property("height"))
            assert win_x >= avail.x()
            assert win_y >= avail.y()
            assert win_x + win_w <= avail.x() + avail.width()
            assert win_y + win_h <= avail.y() + avail.height()

        # 2. Kartların boyut ve farklı monitör/pencere boyutlarında (dar, normal, geniş) yerleşim kontrolü
        display_card = root_obj.findChild(QObject, "displayCard")
        options_card = root_obj.findChild(QObject, "optionsCard")
        action_card = root_obj.findChild(QObject, "actionCard")
        assert display_card is not None and options_card is not None and action_card is not None

        for test_w, test_h in ((640, 540), (860, 660), (1600, 1000)):
            root_obj.setProperty("width", test_w)
            root_obj.setProperty("height", test_h)
            win.app.processEvents()

            for card in (display_card, options_card, action_card):
                c_w = float(card.property("width"))
                c_h = float(card.property("height"))
                assert 300 < c_w <= 1020, f"Kart genişliği sınır dışı ({test_w}x{test_h}): {c_w}"
                assert c_h > 80, f"Kart yüksekliği yetersiz ({test_w}x{test_h}): {c_h}"

            y1 = float(display_card.property("y"))
            h1 = float(display_card.property("height"))
            y2 = float(options_card.property("y"))
            h2 = float(options_card.property("height"))
            y3 = float(action_card.property("y"))
            assert y2 >= y1 + h1, f"displayCard ve optionsCard çakıştı ({test_w}x{test_h})"
            assert y3 >= y2 + h2, f"optionsCard ve actionCard çakıştı ({test_w}x{test_h})"

        # 3. Erişilebilirlik (QAccessible) ve Klavye Odak (activeFocusOnTab) Kontrolü
        interactive_names = [
            "refreshMonitorsButton",
            "extendDisplaysButton",
            "installVddButton",
            "toggleOrientationButton",
            "modeAutoButton",
            "modeReadingButton",
            "modeVideoButton",
            "touchToggleButton",
            "setupTunnelButton",
            "toggleStreamButton",
            "previewBrowserButton",
        ]
        for obj_name in interactive_names:
            item = root_obj.findChild(QObject, obj_name)
            assert item is not None, f"QML öğesi bulunamadı: {obj_name}"
            assert bool(item.property("activeFocusOnTab")) is True, f"{obj_name} Tab ile odaklanabilmeli"
            iface = QAccessible.queryAccessibleInterface(item)
            assert iface is not None, f"{obj_name} için QAccessibleInterface alınamadı"
            acc_name = iface.text(QAccessible.Text.Name)
            assert acc_name and len(acc_name.strip()) > 0, f"{obj_name} Accessible.name boş olmamalı"

        # 4. ViewModel <-> ProjectService veri köprüsü kontrolü
        win.view_model.setMode("video")
        win.view_model.setTouchEnabled(False)
        win.app.processEvents()
        assert svc.settings.mode == "video"
        assert svc.settings.touch_enabled is False

        # 5. Sanal ekran aktif/pasif durumunun installVddButton metnine yansıması
        vdd_btn = root_obj.findChild(QObject, "installVddButton")
        assert vdd_btn is not None
        assert vdd_btn.property("text") == "3. Sanal Ekranı Kur (VDD)"
        win.view_model._is_virtual_display_active = True
        win.view_model.topologyChanged.emit()
        win.app.processEvents()
        assert vdd_btn.property("text") == "3. Sanal Ekranı Kapat (VDD)"
        win.view_model._is_virtual_display_active = False
        win.view_model.topologyChanged.emit()
        win.app.processEvents()
    finally:
        win._on_quit()


def test_controller_viewmodel_shutdown_disables_active_virtual_display(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src.core import adb_manager, display_manager
    from src.ui.controller_app import ControllerViewModel

    disabled_calls: list[str] = []
    adb_stops: list[bool] = []
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: True)
    monkeypatch.setattr(display_manager, "is_virtual_display_installed", lambda: True)
    monkeypatch.setattr(
        display_manager,
        "disconnect_virtual_display_windows",
        lambda **_kwargs: disabled_calls.append("closed") or True,
    )
    monkeypatch.setattr(adb_manager.AdbManager, "stop_server", lambda _self: adb_stops.append(True) or True)

    svc = ProjectService()
    vm = ControllerViewModel(service=svc)
    assert vm.isVirtualDisplayActive is True
    assert vm.isVirtualDisplayInstalled is True
    vm.shutdown()
    assert disabled_calls == ["closed"]
    assert adb_stops == [True]

    # Ekran aktif değil ama sürücü düğümü hâlâ yüklüyse de shutdown kaldırma ve adb stop çağırmalı
    disabled_calls.clear()
    adb_stops.clear()
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: False)
    monkeypatch.setattr(display_manager, "is_virtual_display_installed", lambda: True)
    vm.shutdown()
    assert disabled_calls == ["closed"]
    assert adb_stops == [True]


def test_controller_viewmodel_toggle_streaming_blocks_without_usb_tablet(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src.core import adb_manager
    from src.ui.controller_app import ControllerViewModel

    svc = ProjectService()
    vdd_calls: list[str] = []
    stream_calls: list[str] = []
    adb_stops: list[str] = []

    monkeypatch.setattr(
        svc,
        "setup_usb_tunnel",
        lambda serial=None: adb_manager.AdbTunnelStatus(
            success=False, adb_path="adb.exe", device_serial=None, port=8765, message="Tablet yok"
        ),
    )
    monkeypatch.setattr(svc, "ensure_virtual_display", lambda: vdd_calls.append("vdd") or True)
    monkeypatch.setattr(svc, "start_streaming", lambda: stream_calls.append("start") or "http://127.0.0.1:8765")
    monkeypatch.setattr(svc, "stop_adb_server", lambda: adb_stops.append("stopped") or True)

    vm = ControllerViewModel(service=svc)
    vm.toggleStreaming()
    for worker in list(vm._active_workers):
        worker.wait(3000)
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is not None:
        app.processEvents()

    assert vdd_calls == []
    assert stream_calls == []
    assert adb_stops == ["stopped"]
    assert "başlatılmadı" in vm.statusText


def test_two_screen_active_vdd_topology_message_and_close_button(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src.core import display_manager

    raw_two = [
        {"left": 0, "top": 0, "width": 4480, "height": 1600},
        {"left": 0, "top": 0, "width": 2560, "height": 1600},
        {"left": 2560, "top": 0, "width": 1920, "height": 1200},
    ]
    orig_list_monitors = display_manager.list_monitors
    monkeypatch.setattr(
        display_manager,
        "list_monitors",
        lambda raw_monitors=None: orig_list_monitors(raw_monitors=raw_two),
    )
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: True)
    monkeypatch.setattr(display_manager, "disconnect_virtual_display_windows", lambda **_kwargs: True)

    svc = ProjectService()
    win = ControllerWindow(service=svc)
    try:
        assert not win._timer.isActive()
        roots = win.engine.rootObjects()
        assert len(roots) == 1
        root_obj = roots[0]
        win.app.processEvents()

        assert win.view_model.isVirtualDisplayActive is True
        assert win.view_model.monitorsModel[1]["role"] == "Tablet / Sanal Ekran"
        assert "Sanal ekran (VDD) aktif!" in win.view_model.topologyMessage

        vdd_btn = root_obj.findChild(QObject, "installVddButton")
        assert vdd_btn is not None
        assert vdd_btn.property("text") == "3. Sanal Ekranı Kapat (VDD)"
    finally:
        win._on_quit()


def test_orientation_button_updates_with_portrait_topology(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src.core import display_manager

    state = {"portrait": False}
    orig_list_monitors = display_manager.list_monitors

    def fake_list_monitors(raw_monitors=None):  # type: ignore[no-untyped-def]
        w, h = (1200, 1920) if state["portrait"] else (1920, 1200)
        raw_two = [
            {"left": 0, "top": 0, "width": 2560 + w, "height": max(1600, h)},
            {"left": 0, "top": 0, "width": 2560, "height": 1600},
            {"left": 2560, "top": 0, "width": w, "height": h},
        ]
        return orig_list_monitors(raw_monitors=raw_monitors or raw_two)

    def fake_set_orient(portrait: bool, target_monitor=None, user32=None) -> bool:  # type: ignore[no-untyped-def]
        state["portrait"] = portrait
        return True

    monkeypatch.setattr(display_manager, "list_monitors", fake_list_monitors)
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: True)
    monkeypatch.setattr(display_manager, "set_display_orientation_windows", fake_set_orient)

    svc = ProjectService()
    win = ControllerWindow(service=svc)
    try:
        assert not win._timer.isActive()
        roots = win.engine.rootObjects()
        root_obj = roots[0]
        orient_btn = root_obj.findChild(QObject, "toggleOrientationButton")
        assert orient_btn is not None
        win.app.processEvents()
        assert win.view_model.isPortrait is False
        assert "Yatay" in str(orient_btn.property("text"))

        assert svc.set_monitor_orientation(portrait=True) is True
        win.view_model.refreshTopology()
        win.app.processEvents()
        assert win.view_model.isPortrait is True
        assert "Dikey" in str(orient_btn.property("text"))
    finally:
        win._on_quit()
