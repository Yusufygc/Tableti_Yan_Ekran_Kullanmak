"""StreamServer (loopback güvenliği, WebSocket protokolü) ve ProjectService birim testleri."""

from __future__ import annotations

import asyncio
import json

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer
import pytest

from src.core import app_settings, display_manager, input_injector, screen_capture
from src.services import project_service, stream_server


class _FakeGrabber:
    def __init__(self) -> None:
        self.counter = 0

    def grab(self, monitor: display_manager.MonitorInfo) -> screen_capture.RawFrame:
        self.counter += 1
        color = (self.counter * 37) % 255
        return screen_capture.RawFrame(64, 36, bytes([color, 100, 180] * (64 * 36)), "RGB")


def _fake_topology(preferred_index: int = 3) -> display_manager.DisplayTopologyResult:
    vd = display_manager.VirtualDesktopGeometry(left=0, top=0, width=5760, height=1080)
    mon_3 = display_manager.MonitorInfo(
        index=preferred_index, left=3840, top=0, width=1920, height=1080, is_primary=False
    )
    return display_manager.DisplayTopologyResult(
        virtual_desktop=vd,
        monitors=(mon_3,),
        selected_monitor=mon_3,
        is_third_screen_ready=True,
        warning_message=None,
    )


def test_validate_loopback_host_blocks_external_interfaces() -> None:
    assert stream_server.validate_loopback_host("127.0.0.1") == "127.0.0.1"
    assert stream_server.validate_loopback_host("localhost") == "localhost"

    # Olumsuz senaryo: dış ağa (0.0.0.0 veya LAN IP) açılmaya çalışılırsa ValueError fırlatmalı
    with pytest.raises(ValueError, match="Güvenlik ihlali"):
        stream_server.validate_loopback_host("0.0.0.0")
    with pytest.raises(ValueError, match="Güvenlik ihlali"):
        stream_server.validate_loopback_host("192.168.1.10")


def test_stream_server_http_and_websocket_flow() -> None:
    async def _run() -> None:
        emitted: list[input_injector.MouseCommand] = []
        cfg = app_settings.AppSettings(monitor_index=3, host="127.0.0.1", port=8765, target_fps=60)
        srv = stream_server.StreamServer(
            settings=cfg,
            capturer=screen_capture.ScreenCapturer(grabber=_FakeGrabber()),
            injector=input_injector.TouchInputInjector(sender=emitted.append, enabled=True),
            topology_provider=_fake_topology,
        )
        app = srv.create_app()

        async with TestServer(app) as test_srv:
            async with TestClient(test_srv) as client:
                # 1. Ana sayfa (index.html) kontrolü
                resp_index = await client.get("/")
                assert resp_index.status == 200
                html = await resp_index.text()
                assert "screenCanvas" in html

                # 2. Durum (/status) uç noktası kontrolü
                resp_status = await client.get("/status")
                assert resp_status.status == 200
                status_json = await resp_status.json()
                assert status_json["monitor_index"] == 3
                assert status_json["is_third_screen_ready"] is True

                # 3. WebSocket bağlantısı: meta + binary JPEG + touch + ping/pong + config
                async with client.ws_connect("/ws") as ws:
                    first_msg = await ws.receive(timeout=2.0)
                    assert first_msg.type == WSMsgType.TEXT
                    meta = json.loads(first_msg.data)
                    assert meta["type"] == "meta"
                    assert meta["monitor_index"] == 3

                    # Binary JPEG karesini bekle
                    got_binary = False
                    for _ in range(5):
                        msg = await ws.receive(timeout=2.0)
                        if msg.type == WSMsgType.BINARY:
                            assert msg.data.startswith(b"\xff\xd8")
                            got_binary = True
                            break
                    assert got_binary, "WebSocket üzerinden binary JPEG karesi gelmeli"

                    # Dokunmatik olay gönder
                    await ws.send_str(json.dumps({"type": "touch", "event": "tap", "x": 0.5, "y": 0.5}))
                    await ws.send_str(json.dumps({"type": "ping", "ts": 12345}))
                    await ws.send_str(json.dumps({"type": "config", "mode": "video", "touch_enabled": False}))

                    got_pong = False
                    for _ in range(10):
                        msg = await ws.receive(timeout=2.0)
                        if msg.type == WSMsgType.TEXT:
                            payload = json.loads(msg.data)
                            if payload.get("type") == "pong" and payload.get("ts") == 12345:
                                got_pong = True
                                break
                    assert got_pong, "Ping mesajına pong yanıtı dönmeli"
                    assert len(emitted) == 2
                    assert srv.settings.mode == "video"
                    assert srv.injector.enabled is False

    asyncio.run(_run())


def test_project_service_facade_preferences_and_snapshot() -> None:
    svc = project_service.ProjectService(
        capturer=screen_capture.ScreenCapturer(grabber=_FakeGrabber()),
        injector=input_injector.TouchInputInjector(sender=lambda _cmd: None, enabled=True),
    )
    updated = svc.update_preferences(monitor_index=2, mode="video", touch_enabled=False, scale_factor=0.75)
    assert updated.monitor_index == 2
    assert updated.mode == "video"
    assert updated.touch_enabled is False
    assert updated.scale_factor == 0.75

    snap = svc.get_snapshot()
    assert snap.is_running is False
    assert snap.mode == "video"
    assert snap.touch_enabled is False


def test_project_service_reapplies_mode_preset_over_stale_saved_values() -> None:
    # Eski sürümden kalan kayıtlı değerler (küçültülmüş ölçek, düşük kalite) yeni ön ayarı ezmemeli
    stale = app_settings.AppSettings(mode="auto", jpeg_quality=72, scale_factor=2 / 3, target_fps=30)
    app_settings.save_settings(stale)

    svc = project_service.ProjectService(
        capturer=screen_capture.ScreenCapturer(grabber=_FakeGrabber()),
        injector=input_injector.TouchInputInjector(sender=lambda _cmd: None, enabled=True),
    )
    preset_quality, preset_fps, preset_scale = app_settings.MODE_PRESETS["auto"]
    assert svc.settings.mode == "auto"
    assert (svc.settings.jpeg_quality, svc.settings.target_fps, svc.settings.scale_factor) == (
        preset_quality,
        preset_fps,
        preset_scale,
    )


def test_stream_server_idle_timeout_fires_and_cancels_on_reconnect() -> None:
    async def _run() -> None:
        timeouts: list[int] = []
        cfg = app_settings.AppSettings(monitor_index=3, host="127.0.0.1", port=8765, target_fps=60)
        srv = stream_server.StreamServer(
            settings=cfg,
            capturer=screen_capture.ScreenCapturer(grabber=_FakeGrabber()),
            injector=input_injector.TouchInputInjector(sender=lambda _cmd: None, enabled=True),
            topology_provider=_fake_topology,
            on_idle_timeout=lambda: timeouts.append(1),
            idle_disconnect_sec=0.06,
        )

        async with TestServer(srv.create_app()) as test_srv, TestClient(test_srv) as client:
            # İstemci ayrılıp süresi içinde yeniden bağlanırsa zaman aşımı iptal edilmeli
            ws1 = await client.ws_connect("/ws")
            await ws1.receive(timeout=2.0)
            await ws1.close()
            await asyncio.sleep(0.01)

            ws2 = await client.ws_connect("/ws")
            await ws2.receive(timeout=2.0)
            await asyncio.sleep(0.10)
            assert timeouts == []

            # Son istemci tamamen ayrıldıktan sonra idle_disconnect_sec sonunda tetiklenmeli
            await ws2.close()
            for _ in range(20):
                if timeouts:
                    break
                await asyncio.sleep(0.02)
            assert len(timeouts) == 1

    asyncio.run(_run())


def test_stream_server_idle_timeout_fires_when_no_client_ever_connects() -> None:
    async def _run() -> None:
        timeouts: list[int] = []
        cfg = app_settings.AppSettings(monitor_index=3, host="127.0.0.1", port=0, target_fps=60)
        srv = stream_server.StreamServer(
            settings=cfg,
            capturer=screen_capture.ScreenCapturer(grabber=_FakeGrabber()),
            injector=input_injector.TouchInputInjector(sender=lambda _cmd: None, enabled=True),
            topology_provider=_fake_topology,
            on_idle_timeout=lambda: timeouts.append(1),
            idle_disconnect_sec=0.05,
        )
        await srv.start()
        try:
            for _ in range(25):
                if timeouts:
                    break
                await asyncio.sleep(0.02)
            assert len(timeouts) == 1
        finally:
            await srv.stop()

    asyncio.run(_run())


def test_project_service_stop_streaming_disables_active_virtual_display(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: True)
    monkeypatch.setattr(display_manager, "is_virtual_display_installed", lambda: False)
    monkeypatch.setattr(
        display_manager,
        "disconnect_virtual_display_windows",
        lambda **_kwargs: calls.append("disabled") or True,
    )

    svc = project_service.ProjectService(
        capturer=screen_capture.ScreenCapturer(grabber=_FakeGrabber()),
        injector=input_injector.TouchInputInjector(sender=lambda _cmd: None, enabled=True),
    )

    svc.stop_streaming(disable_virtual_display=False)
    assert calls == []

    svc.stop_streaming()
    assert calls == ["disabled"]

    # Aktif değil ama sürücü düğümü hâlâ yüklüyken de kaldırma tetiklenmeli
    calls.clear()
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: False)
    monkeypatch.setattr(display_manager, "is_virtual_display_installed", lambda: True)
    svc.stop_streaming()
    assert calls == ["disabled"]


def test_stream_server_live_orientation_change_broadcasts_new_meta() -> None:
    class _DynamicGrabber:
        def __init__(self, state: dict[str, bool]) -> None:
            self.state = state
            self.counter = 0

        def grab(self, _monitor: display_manager.MonitorInfo) -> screen_capture.RawFrame:
            self.counter += 1
            w, h = (40, 64) if self.state["portrait"] else (64, 40)
            color = (self.counter * 37) % 255
            return screen_capture.RawFrame(w, h, bytes([color, 120, 200] * (w * h)), "RGB")

    async def _run() -> None:
        state = {"portrait": False}

        def dynamic_topology(preferred_index: int = 2) -> display_manager.DisplayTopologyResult:
            w, h = (1200, 1920) if state["portrait"] else (1920, 1200)
            vd = display_manager.VirtualDesktopGeometry(left=0, top=0, width=2560 + w, height=max(1600, h))
            mon = display_manager.MonitorInfo(
                index=preferred_index, left=2560, top=0, width=w, height=h, is_primary=False
            )
            return display_manager.DisplayTopologyResult(
                virtual_desktop=vd,
                monitors=(mon,),
                selected_monitor=mon,
                is_third_screen_ready=False,
                warning_message=None,
            )

        def change_orientation(portrait: bool) -> bool:
            state["portrait"] = portrait
            return True

        cfg = app_settings.AppSettings(monitor_index=2, host="127.0.0.1", port=8765, target_fps=60)
        srv = stream_server.StreamServer(
            settings=cfg,
            capturer=screen_capture.ScreenCapturer(grabber=_DynamicGrabber(state)),
            injector=input_injector.TouchInputInjector(sender=lambda _cmd: None, enabled=True),
            topology_provider=dynamic_topology,
            orientation_changer=change_orientation,
        )

        async with TestServer(srv.create_app()) as test_srv, TestClient(test_srv) as client:
            async with client.ws_connect("/ws") as ws:
                first = json.loads((await ws.receive(timeout=2.0)).data)
                assert first["width"] == 1920 and first["height"] == 1200
                assert first["orientation"] == "landscape"

                # Tablet HUD'dan dikey komutu gönderilince meta güncellenmeli
                await ws.send_str(json.dumps({"type": "config", "orientation": "portrait"}))
                got_portrait_meta = False
                for _ in range(15):
                    msg = await ws.receive(timeout=2.0)
                    if msg.type == WSMsgType.TEXT:
                        payload = json.loads(msg.data)
                        if payload.get("type") == "meta" and payload.get("orientation") == "portrait":
                            assert payload["width"] == 1200 and payload["height"] == 1920
                            got_portrait_meta = True
                            break
                assert got_portrait_meta, "Dikey komutundan sonra yeni meta gönderilmeli"
                assert srv.settings.orientation == "portrait"

                # Harici (Windows / masaüstü paneli) yön değişimi canlı yayında otomatik meta yaymalı
                state["portrait"] = False
                srv.invalidate_topology_cache()
                got_landscape_meta = False
                for _ in range(25):
                    msg = await ws.receive(timeout=2.0)
                    if msg.type == WSMsgType.TEXT:
                        payload = json.loads(msg.data)
                        if payload.get("type") == "meta" and payload.get("orientation") == "landscape":
                            assert payload["width"] == 1920 and payload["height"] == 1200
                            got_landscape_meta = True
                            break
                assert got_landscape_meta, "Harici çözünürlük değişimi otomatik meta tetiklemeli"

    asyncio.run(_run())


def test_project_service_selects_active_vdd_across_two_and_three_screen_setups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orig_list_monitors = display_manager.list_monitors
    screen_count = {"n": 2}
    orient_calls: list[bool] = []

    def fake_list_monitors(raw_monitors=None):  # type: ignore[no-untyped-def]
        if screen_count["n"] == 2:
            raw = [
                {"left": 0, "top": 0, "width": 4480, "height": 1600},
                {"left": 0, "top": 0, "width": 2560, "height": 1600},
                {"left": 2560, "top": 0, "width": 1920, "height": 1200},
            ]
        else:
            raw = [
                {"left": 0, "top": 0, "width": 7040, "height": 1600},
                {"left": 0, "top": 0, "width": 2560, "height": 1600},
                {"left": 2560, "top": 0, "width": 2560, "height": 1600},
                {"left": 5120, "top": 0, "width": 1920, "height": 1200},
            ]
        return orig_list_monitors(raw_monitors=raw_monitors or raw)

    monkeypatch.setattr(display_manager, "list_monitors", fake_list_monitors)
    monkeypatch.setattr(display_manager, "is_virtual_display_active", lambda: True)
    monkeypatch.setattr(display_manager, "get_virtual_display_rect", lambda: None)
    monkeypatch.setattr(display_manager, "ensure_virtual_display_windows", lambda **_kwargs: True)
    monkeypatch.setattr(
        display_manager,
        "set_display_orientation_windows",
        lambda portrait=False, **_kwargs: orient_calls.append(portrait) or True,
    )

    svc = project_service.ProjectService(
        capturer=screen_capture.ScreenCapturer(grabber=_FakeGrabber()),
        injector=input_injector.TouchInputInjector(sender=lambda _cmd: None, enabled=True),
    )
    svc.update_preferences(monitor_index=2)
    svc._settings.orientation = "portrait"

    # 3 ekrana geçildiğinde ensure_virtual_display aktif VDD'yi (3. ekran) seçip dikey yönü uygulamalı
    screen_count["n"] = 3
    assert svc.ensure_virtual_display() is True
    assert svc.settings.monitor_index == 3
    assert orient_calls == [True]

    # 2 ekrana dönüldüğünde select_virtual_display_if_active otomatik olarak 2. ekrana geçmeli
    screen_count["n"] = 2
    selected = svc.select_virtual_display_if_active()
    assert selected is not None and selected.index == 2
    assert svc.settings.monitor_index == 2
