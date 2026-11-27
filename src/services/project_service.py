"""Arayüz ve CLI için tüm alt sistemleri birleştiren tek cephe (Facade) servisi."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import threading

from src.core import adb_manager, app_settings, display_manager, input_injector, logging_config, screen_capture
from src.services import update_service
from src.services.stream_server import StreamServer
from src.services.update_service import InstallerBlockedError, UpdateError, UpdateInfo
from src.version import RELEASE_REPO, __version__

__all__ = ["InstallerBlockedError", "ProjectService", "ServiceRuntimeSnapshot", "UpdateError", "UpdateInfo"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ServiceRuntimeSnapshot:
    """Arayüzde gösterilecek anlık çalışma durumu özeti."""

    is_running: bool
    server_url: str
    connected_clients: int
    frames_sent: int
    selected_monitor: display_manager.MonitorInfo
    monitors: tuple[display_manager.MonitorInfo, ...]
    is_third_screen_ready: bool
    topology_warning: str | None
    mode: str
    touch_enabled: bool
    is_virtual_display_active: bool = False
    is_virtual_display_installed: bool = False
    is_portrait: bool = False


class ProjectService:
    """
    proje-altyapi-rehberi.md Bölüm 4.3 ve 11 uyarınca:
    Arayüz katmanı alt modülleri doğrudan çağırmaz, yalnızca ProjectService cephesini kullanır.
    """

    def __init__(
        self,
        adb_mgr: adb_manager.AdbManager | None = None,
        capturer: screen_capture.ScreenCapturer | None = None,
        injector: input_injector.TouchInputInjector | None = None,
    ) -> None:
        logging_config.setup_logging()
        self._settings = app_settings.load_settings()
        # Kalite/FPS/ölçek arayüzden ayarlanamaz; kayıtlı eski ön ayarlar (ör. küçültülmüş ölçek) yeni ön ayarı ezmesin.
        app_settings.apply_mode_preset(self._settings, self._settings.mode)
        self._adb = adb_mgr or adb_manager.AdbManager()
        self._capturer = capturer or screen_capture.ScreenCapturer()
        self._injector = injector or input_injector.TouchInputInjector(enabled=self._settings.touch_enabled)

        self._server: StreamServer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def settings(self) -> app_settings.AppSettings:
        return self._settings

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_topology(self) -> display_manager.DisplayTopologyResult:
        """Mevcut ekran dizilimini ve 3. ekran durumunu döndürür."""
        return display_manager.inspect_topology(preferred_index=self._settings.monitor_index)

    def extend_displays_on_windows(self) -> bool:
        """Windows ekranlarını 'Uzat (Extend)' kipine geçirir."""
        return display_manager.extend_displays_windows()

    def select_virtual_display_if_active(self) -> display_manager.MonitorInfo | None:
        """Aktif sanal ekran (VDD) varsa ekran sayısından (2 veya 3) bağımsız olarak onu seçer."""
        _, monitors = display_manager.list_monitors()
        vdd_mon = display_manager.find_virtual_display_monitor(monitors)
        if vdd_mon is not None and self._settings.monitor_index != vdd_mon.index:
            self._settings.monitor_index = vdd_mon.index
            app_settings.save_settings(self._settings)
            self._capturer.reset_delta_state()
            if self._server is not None:
                self._server.invalidate_topology_cache()
        return vdd_mon

    def install_virtual_display(self) -> bool:
        """Sanal ekran (VDD) sürücüsünü kurup etkinleştirir ve aktifse seçer."""
        ok = display_manager.install_virtual_display_windows()
        if ok:
            selected_vdd = self.select_virtual_display_if_active()
            if self._settings.orientation == "portrait":
                target = selected_vdd or self.get_topology().selected_monitor
                display_manager.set_display_orientation_windows(portrait=True, target_monitor=target)
        return ok

    def is_virtual_display_active(self) -> bool:
        """Sanal ekranın (VDD) şu an masaüstüne bağlı olup olmadığını döndürür."""
        return display_manager.is_virtual_display_active()

    def is_virtual_display_installed(self) -> bool:
        """Sanal ekran sürücü düğümünün (Root\\MttVDD) Windows'ta yüklü olup olmadığını döndürür."""
        return display_manager.is_virtual_display_installed()

    def remove_virtual_display(self) -> bool:
        """Sanal ekranı (VDD) tamamen kaldırır veya pasifleştirir."""
        return display_manager.disconnect_virtual_display_windows()

    def ensure_virtual_display(self) -> bool:
        """Sanal ekran kapalıysa etkinleştirir (gerekirse kurar), seçer ve kayıtlı yönü uygular."""
        ok = display_manager.ensure_virtual_display_windows()
        if ok:
            selected_vdd = self.select_virtual_display_if_active()
            if self._settings.orientation == "portrait":
                target = selected_vdd or self.get_topology().selected_monitor
                display_manager.set_display_orientation_windows(portrait=True, target_monitor=target)
        return ok

    def set_monitor_orientation(self, portrait: bool) -> bool:
        """Seçili ekranın (sanal veya ikincil) yönünü Yatay / Dikey olarak değiştirir."""
        topo = self.get_topology()
        ok = display_manager.set_display_orientation_windows(
            portrait=portrait,
            target_monitor=topo.selected_monitor,
        )
        self._settings.orientation = "portrait" if portrait else "landscape"
        app_settings.save_settings(self._settings)
        self._capturer.reset_delta_state()
        if self._server is not None:
            self._server.invalidate_topology_cache()
        return ok

    def list_usb_devices(self) -> list[adb_manager.AdbDevice]:
        """USB üzerinden bağlı Android cihazları döndürür."""
        return self._adb.list_devices()

    def setup_usb_tunnel(self, serial: str | None = None) -> adb_manager.AdbTunnelStatus:
        """USB üzerinden adb reverse tcp:<port> tcp:<port> tünelini kurar."""
        return self._adb.setup_reverse_tunnel(port=self._settings.port, serial=serial)

    def remove_usb_tunnel(self, serial: str | None = None) -> bool:
        """USB tünelini kaldırır."""
        return self._adb.remove_reverse_tunnel(port=self._settings.port, serial=serial)

    def stop_adb_server(self) -> bool:
        """Arka planda çalışan ADB sunucusunu kapatır."""
        return self._adb.stop_server()

    def open_on_tablet(self, serial: str | None = None) -> bool:
        """Tablette http://127.0.0.1:<port> ekranını otomatik açar."""
        url = f"http://{self._settings.host}:{self._settings.port}"
        return self._adb.open_url_on_device(url=url, serial=serial)

    def update_preferences(
        self,
        monitor_index: int | None = None,
        mode: str | None = None,
        touch_enabled: bool | None = None,
        target_fps: int | None = None,
        jpeg_quality: int | None = None,
        scale_factor: float | None = None,
    ) -> app_settings.AppSettings:
        """Kullanıcı tercihlerini günceller, diske kaydeder ve aktif sunucuya uygular."""
        if monitor_index is not None:
            self._settings.monitor_index = max(1, int(monitor_index))
        if mode is not None:
            app_settings.apply_mode_preset(self._settings, mode)  # açık kalite/FPS değerleri aşağıda üzerine yazar
        if touch_enabled is not None:
            self._settings.touch_enabled = bool(touch_enabled)
            self._injector.enabled = self._settings.touch_enabled
        if target_fps is not None:
            self._settings.target_fps = max(5, min(60, int(target_fps)))
        if jpeg_quality is not None:
            self._settings.jpeg_quality = max(30, min(95, int(jpeg_quality)))
        if scale_factor is not None:
            self._settings.scale_factor = max(0.25, min(1.0, float(scale_factor)))

        app_settings.save_settings(self._settings)
        self._capturer.reset_delta_state()
        return self._settings

    def start_streaming(self) -> str:
        """Arka plan iş parçacığında yerel WebSocket yayın sunucusunu başlatır."""
        with self._lock:
            if self.is_running:
                return f"http://{self._settings.host}:{self._settings.port}"

            ready_event = threading.Event()
            startup_error: list[BaseException] = []

            def _run_loop() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._server = StreamServer(
                    settings=self._settings,
                    capturer=self._capturer,
                    injector=self._injector,
                    on_idle_timeout=self._on_server_idle_timeout,
                    orientation_changer=self.set_monitor_orientation,
                )
                try:
                    loop.run_until_complete(self._server.start())
                    ready_event.set()
                    loop.run_forever()
                except BaseException as exc:
                    logger.error("Yayın sunucusu başlatılamadı: %s", exc)
                    startup_error.append(exc)
                    ready_event.set()
                finally:
                    if self._server is not None:
                        loop.run_until_complete(self._server.stop())
                    loop.close()

            self._thread = threading.Thread(target=_run_loop, name="TabScreenStreamThread", daemon=True)
            self._thread.start()
            ready_event.wait(timeout=5.0)

            if startup_error:
                raise RuntimeError(f"Sunucu başlatılamadı: {startup_error[0]}") from startup_error[0]

            return f"http://{self._settings.host}:{self._settings.port}"

    def _on_server_idle_timeout(self) -> None:
        """Tablet bağlantısı kesilip boşta kalınca yayın, sanal ekran ve ADB sunucusunu kapatır."""

        def _auto_cleanup() -> None:
            self.stop_streaming(disable_virtual_display=True)
            self.remove_usb_tunnel()
            self.stop_adb_server()

        threading.Thread(target=_auto_cleanup, name="TabScreenIdleCleanup", daemon=True).start()

    def stop_streaming(self, disable_virtual_display: bool = True) -> None:
        """Arka planda çalışan yayın sunucusunu güvenli şekilde durdurur ve sanal ekranı kapatır."""
        with self._lock:
            if self.is_running and self._loop is not None:
                self._loop.call_soon_threadsafe(self._loop.stop)
                if self._thread is not None:
                    self._thread.join(timeout=5.0)
            self._thread = None
            self._loop = None
            self._server = None
        if disable_virtual_display and (
            display_manager.is_virtual_display_active() or display_manager.is_virtual_display_installed()
        ):
            display_manager.disconnect_virtual_display_windows()

    # --- Uygulama içi güncelleme (arayüz yalnızca bu cepheyi kullanır) ---

    @property
    def current_version(self) -> str:
        return __version__

    @property
    def release_page_url(self) -> str:
        return f"https://github.com/{RELEASE_REPO}/releases/latest"

    def update_check_allowed(self) -> bool:
        """Açılış denetimi ayardan ve `TABSCREEN_NO_UPDATE_CHECK` ortam değişkeninden kapatılabilir."""
        return update_service.load_preferences().check_on_startup and not update_service.update_check_disabled_by_env()

    def set_update_check_on_startup(self, enabled: bool) -> None:
        prefs = update_service.load_preferences()
        prefs.check_on_startup = bool(enabled)
        update_service.save_preferences(prefs)

    def check_for_update(self, ignore_skipped: bool = False) -> UpdateInfo | None:
        """Yeni sürüm varsa özetini döndürür; ağ/doğrulama hatasında `UpdateError` fırlatır."""
        info = update_service.check_for_update(__version__)
        if info is None:
            return None
        if not ignore_skipped and update_service.load_preferences().skipped_version == info.version:
            return None
        return info

    def skip_update_version(self, version: str) -> None:
        prefs = update_service.load_preferences()
        prefs.skipped_version = version
        update_service.save_preferences(prefs)

    def download_update(self, info: UpdateInfo, progress: update_service.ProgressCallback | None = None) -> Path:
        return update_service.download_installer(info, progress=progress)

    def launch_update_installer(self, installer: Path) -> None:
        """Sessiz kurulumu başlatır; `InstallerBlockedError` Windows'un engellediğini belirtir."""
        update_service.launch_installer(installer, log_dir=installer.parent)

    def get_snapshot(self) -> ServiceRuntimeSnapshot:
        """Anlık çalışma durumunu arayüz için paketler."""
        topo = self.get_topology()
        clients = self._server.client_count if self._server else 0
        frames = self._server.frames_sent if self._server else 0
        return ServiceRuntimeSnapshot(
            is_running=self.is_running,
            server_url=f"http://{self._settings.host}:{self._settings.port}",
            connected_clients=clients,
            frames_sent=frames,
            selected_monitor=topo.selected_monitor,
            monitors=topo.monitors,
            is_third_screen_ready=topo.is_third_screen_ready,
            topology_warning=topo.warning_message,
            mode=self._settings.mode,
            touch_enabled=self._injector.enabled,
            is_virtual_display_active=self.is_virtual_display_active(),
            is_virtual_display_installed=self.is_virtual_display_installed(),
            is_portrait=topo.selected_monitor.is_portrait,
        )
