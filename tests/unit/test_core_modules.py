"""Çekirdek modüllerin (display_manager, screen_capture, input_injector, adb_manager) birim testleri."""

from __future__ import annotations

import ctypes
import subprocess

import pytest

from src.core import adb_manager, display_manager, input_injector, screen_capture

_REAL_SET_DISPLAY_ORIENTATION = display_manager.set_display_orientation_windows
_REAL_IS_VIRTUAL_DISPLAY_INSTALLED = display_manager.is_virtual_display_installed


class _FakeGrabber:
    def __init__(self, width: int = 160, height: int = 90) -> None:
        self.width = width
        self.height = height
        self.payload = bytes([40, 80, 120] * (width * height))

    def grab(self, monitor: display_manager.MonitorInfo) -> screen_capture.RawFrame:
        return screen_capture.RawFrame(self.width, self.height, self.payload, "RGB")


def test_display_topology_three_screens_and_fallback() -> None:
    raw_three = [
        {"left": 0, "top": 0, "width": 5760, "height": 1080},     # Sanal masaüstü
        {"left": 0, "top": 0, "width": 1920, "height": 1080},     # 1. Ana Monitör
        {"left": 1920, "top": 0, "width": 1920, "height": 1080},  # 2. Laptop Ekranı
        {"left": 3840, "top": 0, "width": 1920, "height": 1080},  # 3. Tablet/Sanal Ekran
    ]
    res_ok = display_manager.inspect_topology(preferred_index=3, raw_monitors=raw_three)
    assert res_ok.is_third_screen_ready is True
    assert res_ok.selected_monitor.index == 3
    assert res_ok.selected_monitor.left == 3840
    assert res_ok.warning_message is None

    # Olumsuz senaryo: Yalnızca 2 ekran varken 3. ekran istenirse uyarı üretip son ekrana düşmeli
    raw_two = raw_three[:3]
    res_warn = display_manager.inspect_topology(preferred_index=3, raw_monitors=raw_two)
    assert res_warn.is_third_screen_ready is False
    assert res_warn.selected_monitor.index == 2
    assert res_warn.warning_message is not None


def test_screen_capture_delta_skip_and_forced_frame() -> None:
    mon = display_manager.MonitorInfo(index=3, left=3840, top=0, width=160, height=90, is_primary=False)
    fake_grabber = _FakeGrabber(160, 90)
    capturer = screen_capture.ScreenCapturer(grabber=fake_grabber, keyframe_interval_sec=10.0)

    # 2. kare (ekran ve imleç değişmedi): skip_identical=True iken sıkıştırma atlanmalı
    cursor_state: list[tuple[int, int] | None] = [None]
    capturer = screen_capture.ScreenCapturer(
        grabber=fake_grabber,
        cursor_provider=lambda: cursor_state[0],
        keyframe_interval_sec=10.0,
    )
    frame_1 = capturer.capture_frame(mon, quality=85, mode="reading")
    assert frame_1.changed is True
    assert frame_1.jpeg_bytes is not None and frame_1.jpeg_bytes.startswith(b"\xff\xd8")

    frame_2 = capturer.capture_frame(mon, quality=85, mode="reading", skip_identical=True)
    assert frame_2.changed is False
    assert frame_2.jpeg_bytes is None

    # Sadece imleç 3. ekranın içine girdiğinde (3850, 20) yeni kare üretilmeli ve imleç çizilmeli
    cursor_state[0] = (3850, 20)
    frame_cursor = capturer.capture_frame(mon, quality=85, mode="reading", skip_identical=True)
    assert frame_cursor.changed is True
    assert frame_cursor.jpeg_bytes is not None

    # Ekran içeriği değiştiğinde yeni JPEG üretilmeli
    fake_grabber.payload = bytes([200, 10, 10] * (160 * 90))
    frame_3 = capturer.capture_frame(mon, quality=70, scale_factor=0.5, mode="video")
    assert frame_3.changed is True
    assert frame_3.width == 80
    assert frame_3.height == 45
    assert frame_3.jpeg_bytes is not None


def test_input_injector_maps_to_third_screen_and_respects_disabled() -> None:
    vd = display_manager.VirtualDesktopGeometry(left=0, top=0, width=5760, height=1080)
    mon_3 = display_manager.MonitorInfo(index=3, left=3840, top=0, width=1920, height=1080, is_primary=False)

    emitted: list[input_injector.MouseCommand] = []
    injector = input_injector.TouchInputInjector(sender=emitted.append, enabled=True)

    # 3. ekranın tam ortasına (0.5, 0.5) dokunma
    cmds = injector.handle_touch_event("tap", 0.5, 0.5, mon_3, vd)
    assert len(cmds) == 2
    assert 3840 + 950 <= cmds[0].desktop_x <= 3840 + 965
    assert 535 <= cmds[0].desktop_y <= 545
    assert cmds[0].norm_65535_x > 43000  # 3. ekran sanal masaüstünün son 1/3 diliminde

    # Scroll ve sağ tık kontrolü
    scroll_cmds = injector.handle_touch_event("scroll", 0.2, 0.2, mon_3, vd, delta_y=-120)
    assert len(scroll_cmds) == 1
    assert scroll_cmds[0]. flags & input_injector.MOUSEEVENTF_WHEEL

    # Olumsuz senaryo: dokunmatik devre dışıyken veya geçersiz olay tipinde komut gönderilmemeli
    before_count = len(emitted)
    injector.handle_touch_event("unknown_event", 0.5, 0.5, mon_3, vd)
    injector.enabled = False
    injector.handle_touch_event("tap", 0.5, 0.5, mon_3, vd)
    assert len(emitted) == before_count


def test_adb_manager_tunnel_success_and_unauthorized_failure() -> None:
    def fake_runner_ok(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "devices":
            return subprocess.CompletedProcess(
                cmd, 0, stdout="List of devices attached\nR52T123456\tdevice\n\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="8765", stderr="")

    mgr_ok = adb_manager.AdbManager(adb_executable=r"C:\Android\adb.exe", runner=fake_runner_ok)
    status_ok = mgr_ok.setup_reverse_tunnel(port=8765)
    assert status_ok.success is True
    assert status_ok.device_serial == "R52T123456"
    assert mgr_ok.remove_reverse_tunnel(port=8765, serial="R52T123456") is True

    # Olumsuz senaryo: Cihaz 'unauthorized' ise tünel kurmayı reddetmeli ve açık mesaj dönmeli
    def fake_runner_unauth(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            cmd, 0, stdout="List of devices attached\nR52T123456\tunauthorized\n\n", stderr=""
        )

    mgr_unauth = adb_manager.AdbManager(adb_executable=r"C:\Android\adb.exe", runner=fake_runner_unauth)
    status_unauth = mgr_unauth.setup_reverse_tunnel(port=8765)
    assert status_unauth.success is False
    assert "unauthorized" in status_unauth.message

    # stop_server adb kill-server çağırmalı
    kill_cmds: list[list[str]] = []

    def fake_runner_kill(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        kill_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    mgr_kill = adb_manager.AdbManager(adb_executable=r"C:\Android\adb.exe", runner=fake_runner_kill)
    assert mgr_kill.stop_server() is True
    assert kill_cmds == [[r"C:\Android\adb.exe", "kill-server"]]


def test_remove_and_disconnect_virtual_display_windows() -> None:
    commands: list[list[str]] = []

    def fake_runner_ok(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def fake_runner_fail(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="hata")

    assert display_manager.remove_virtual_display_windows(runner=fake_runner_ok) is True
    assert any("3_ekran_kaldir.bat" in part for part in commands[-1])
    assert display_manager.remove_virtual_display_windows(runner=fake_runner_fail) is False

    # Sanal ekran ne aktif ne yüklüyse hiçbir araç çağrılmadan True dönmeli
    commands.clear()
    assert (
        display_manager.disconnect_virtual_display_windows(
            runner=fake_runner_ok,
            active_checker=lambda: False,
            installed_checker=lambda: False,
            config_disabler=lambda: (_ for _ in ()).throw(AssertionError("çağrılmamalı")),
        )
        is True
    )
    assert commands == []

    # Seçenek A: önce 3_ekran_kaldir.bat çağrılır, başarılıysa DisplayConfig'e düşmez
    states = iter([True, False])
    assert (
        display_manager.disconnect_virtual_display_windows(
            runner=fake_runner_ok,
            active_checker=lambda: next(states),
            installed_checker=lambda: True,
            config_disabler=lambda: (_ for _ in ()).throw(AssertionError("çağrılmamalı")),
        )
        is True
    )
    assert len(commands) == 1
    assert any("3_ekran_kaldir.bat" in part for part in commands[0])

    # Aktif değil ama düğüm hâlâ yüklüyse de kaldırma betiği çalışmalı
    commands.clear()
    assert (
        display_manager.disconnect_virtual_display_windows(
            runner=fake_runner_ok,
            active_checker=lambda: False,
            installed_checker=lambda: True,
            config_disabler=lambda: (_ for _ in ()).throw(AssertionError("çağrılmamalı")),
        )
        is True
    )
    assert len(commands) == 1

    # Kaldırma betiği başarısız olursa ve ekran hâlâ aktifse DisplayConfig yedeğine düşmeli
    commands.clear()
    states_fb = iter([True, True, False])
    assert (
        display_manager.disconnect_virtual_display_windows(
            runner=fake_runner_fail,
            active_checker=lambda: next(states_fb),
            installed_checker=lambda: True,
            config_disabler=lambda: True,
        )
        is True
    )
    assert len(commands) == 1


def test_is_virtual_display_installed_detects_detached_vdd() -> None:
    class _DetachedUser32:
        def EnumDisplayDevicesW(self, dev_name: str | None, idx: int, dev_ptr: object, _flags: int) -> int:
            dev = ctypes.cast(dev_ptr, ctypes.POINTER(display_manager._DISPLAY_DEVICEW)).contents
            if dev_name is None and idx == 0:
                dev.DeviceName = r"\\.\DISPLAY9"
                dev.DeviceID = "Root\\MttVDD"
                dev.DeviceString = "Virtual Display Driver"
                dev.StateFlags = 0  # Masaüstüne bağlı değil (Flags=0x0)
                return 1
            return 0

    fake = _DetachedUser32()
    assert display_manager.find_virtual_display_device_name(user32=fake, include_detached=False) is None
    assert _REAL_IS_VIRTUAL_DISPLAY_INSTALLED(user32=fake) is True


def test_inspect_topology_logs_warning_only_on_change(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(display_manager, "_last_topology_warning", None)
    raw_two = [
        {"left": 0, "top": 0, "width": 4480, "height": 1600},
        {"left": 0, "top": 0, "width": 2560, "height": 1600},
        {"left": 2560, "top": 0, "width": 1920, "height": 1080},
    ]
    with caplog.at_level("WARNING"):
        display_manager.inspect_topology(preferred_index=3, raw_monitors=raw_two)
        display_manager.inspect_topology(preferred_index=3, raw_monitors=raw_two)
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1


def test_ensure_virtual_display_windows_prefers_extend_before_install() -> None:
    commands: list[list[str]] = []

    def fake_runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    # Zaten aktifken hiçbir komut çalıştırmamalı
    assert display_manager.ensure_virtual_display_windows(runner=fake_runner, active_checker=lambda: True) is True
    assert commands == []

    # Extend sonrası aktif olursa kurulum betiğine düşmemeli
    states_after_extend = iter([False, True])
    assert (
        display_manager.ensure_virtual_display_windows(
            runner=fake_runner,
            active_checker=lambda: next(states_after_extend),
        )
        is True
    )
    assert len(commands) == 1
    assert any("DisplaySwitch.exe" in part for part in commands[0])

    # Extend yetmezse 3_ekran_kur.bat çalıştırılmalı
    commands.clear()
    assert display_manager.ensure_virtual_display_windows(runner=fake_runner, active_checker=lambda: False) is True
    assert len(commands) == 2
    assert any("3_ekran_kur.bat" in part for part in commands[1])


def test_display_topology_two_screens_with_active_vdd_has_no_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: True)
    raw_two_portrait_vdd = [
        {"left": 0, "top": 0, "width": 3760, "height": 1920},
        {"left": 0, "top": 0, "width": 2560, "height": 1600},
        {"left": 2560, "top": 0, "width": 1200, "height": 1920},
    ]
    res = display_manager.inspect_topology(preferred_index=3, raw_monitors=raw_two_portrait_vdd)
    assert res.is_third_screen_ready is False
    assert res.selected_monitor.index == 2
    assert res.selected_monitor.is_portrait is True
    assert res.selected_monitor.orientation == "portrait"
    assert res.warning_message is None


def test_set_display_orientation_windows_switches_vdd_and_protects_primary() -> None:
    class _FakeUser32:
        def __init__(self, with_vdd: bool = True, fail_natural: bool = False) -> None:
            self.with_vdd = with_vdd
            self.fail_natural = fail_natural
            self.cur_w = 1920
            self.cur_h = 1200
            self.cur_orient = 0
            self.changes: list[tuple[str, int, int, int, int]] = []

        def EnumDisplayDevicesW(self, dev_name: str | None, idx: int, dev_ptr: object, _flags: int) -> int:
            dev = ctypes.cast(dev_ptr, ctypes.POINTER(display_manager._DISPLAY_DEVICEW)).contents
            if dev_name is None:
                if idx == 0:
                    dev.DeviceName = r"\\.\DISPLAY1"
                    dev.DeviceID = "PCI\\PRIMARY"
                    dev.DeviceString = "Primary GPU"
                    dev.StateFlags = display_manager._DISPLAY_DEVICE_ATTACHED_TO_DESKTOP
                    return 1
                if idx == 1 and self.with_vdd:
                    dev.DeviceName = r"\\.\DISPLAY2"
                    dev.DeviceID = "Root\\MttVDD"
                    dev.DeviceString = "Virtual Display Driver"
                    dev.StateFlags = display_manager._DISPLAY_DEVICE_ATTACHED_TO_DESKTOP
                    return 1
                return 0
            return 0

        def EnumDisplaySettingsW(self, dev_name: str, _mode: int, dm_ptr: object) -> int:
            dm = ctypes.cast(dm_ptr, ctypes.POINTER(display_manager._DEVMODEW)).contents
            dm.dmPosition.x = 0 if dev_name == r"\\.\DISPLAY1" else 2560
            dm.dmPosition.y = 0
            dm.dmPelsWidth = self.cur_w if dev_name == r"\\.\DISPLAY2" else 2560
            dm.dmPelsHeight = self.cur_h if dev_name == r"\\.\DISPLAY2" else 1600
            dm.dmDisplayOrientation = self.cur_orient
            return 1

        def ChangeDisplaySettingsExW(
            self, dev_name: str, dm_ptr: object, _hwnd: object, flags: int, _lparam: object
        ) -> int:
            dm = ctypes.cast(dm_ptr, ctypes.POINTER(display_manager._DEVMODEW)).contents
            self.changes.append(
                (dev_name, int(dm.dmPelsWidth), int(dm.dmPelsHeight), int(dm.dmDisplayOrientation), flags)
            )
            if self.fail_natural and dm.dmDisplayOrientation == display_manager._DMDO_DEFAULT:
                return -2  # DISP_CHANGE_BADMODE
            self.cur_w = int(dm.dmPelsWidth)
            self.cur_h = int(dm.dmPelsHeight)
            self.cur_orient = int(dm.dmDisplayOrientation)
            return display_manager._DISP_CHANGE_SUCCESSFUL

    # 1. Doğal çözünürlükle dikeye ve tekrar yataya geçiş
    fake_vdd = _FakeUser32(with_vdd=True, fail_natural=False)
    assert _REAL_SET_DISPLAY_ORIENTATION(portrait=True, user32=fake_vdd) is True
    assert fake_vdd.cur_w == 1200 and fake_vdd.cur_h == 1920
    assert _REAL_SET_DISPLAY_ORIENTATION(portrait=False, user32=fake_vdd) is True
    assert fake_vdd.cur_w == 1920 and fake_vdd.cur_h == 1200

    # 2. Doğal dikey mod yoksa DMDO_90 yedeğine geçmeli
    fake_rot = _FakeUser32(with_vdd=True, fail_natural=True)
    assert _REAL_SET_DISPLAY_ORIENTATION(portrait=True, user32=fake_rot) is True
    assert fake_rot.cur_orient == display_manager._DMDO_90
    assert fake_rot.cur_w == 1200 and fake_rot.cur_h == 1920

    # 3. VDD yokken ana ekran asla döndürülmemeli
    fake_no_vdd = _FakeUser32(with_vdd=False)
    primary_mon = display_manager.MonitorInfo(index=1, left=0, top=0, width=2560, height=1600, is_primary=True)
    assert _REAL_SET_DISPLAY_ORIENTATION(portrait=True, target_monitor=primary_mon, user32=fake_no_vdd) is False
    assert fake_no_vdd.changes == []
