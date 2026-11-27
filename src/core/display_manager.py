"""Çoklu ekran (1: Ana Monitör, 2: Laptop, 3: Tablet/Sanal Ekran) tespit ve yönetim modülü."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Sequence

import mss

from src.core import app_paths

logger = logging.getLogger(__name__)
_last_topology_warning: str | None = None

_DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x00000001
_QDC_ONLY_ACTIVE_PATHS = 0x00000002
_DISPLAYCONFIG_PATH_ACTIVE = 0x00000001
_DISPLAYCONFIG_PATH_MODE_IDX_INVALID = 0xFFFFFFFF
_DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2
_SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x00000020
_SDC_APPLY = 0x00000080
_SDC_SAVE_TO_DATABASE = 0x00000200
_SDC_ALLOW_CHANGES = 0x00000400

_ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
_DM_DISPLAYORIENTATION = 0x00000080
_DM_PELSWIDTH = 0x00080000
_DM_PELSHEIGHT = 0x00100000
_DMDO_DEFAULT = 0
_DMDO_90 = 1
_CDS_UPDATEREGISTRY = 0x00000001
_DISP_CHANGE_SUCCESSFUL = 0


class _POINTL(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPosition", _POINTL),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]


class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("rotation", wintypes.UINT),
        ("scaling", wintypes.UINT),
        ("refreshRate", _DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", wintypes.UINT),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    _fields_ = [("pad", ctypes.c_uint64 * 8)]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.UINT),
        ("size", wintypes.UINT),
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
    ]


class _DISPLAYCONFIG_TARGET_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("flags", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("edidManufactureId", wintypes.USHORT),
        ("edidProductCodeId", wintypes.USHORT),
        ("connectorInstance", wintypes.UINT),
        ("monitorFriendlyDeviceName", wintypes.WCHAR * 64),
        ("monitorDevicePath", wintypes.WCHAR * 128),
    ]


@dataclass(frozen=True)
class MonitorInfo:
    """Tek bir ekranın sanal masaüstü koordinatları ve meta verisi."""

    index: int
    left: int
    top: int
    width: int
    height: int
    is_primary: bool

    @property
    def is_portrait(self) -> bool:
        return self.height > self.width

    @property
    def orientation(self) -> str:
        return "portrait" if self.is_portrait else "landscape"

    @property
    def label(self) -> str:
        role = "Ana Ekran" if self.is_primary else f"{self.index}. Ekran"
        return f"Ekran {self.index} ({role}) - {self.width}x{self.height} @ ({self.left},{self.top})"


@dataclass(frozen=True)
class VirtualDesktopGeometry:
    """Tüm ekranları kapsayan birleşik sanal masaüstü alanı."""

    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True)
class DisplayTopologyResult:
    """Mevcut ekran dizilimi ve 3. ekran hazırlık durumu."""

    virtual_desktop: VirtualDesktopGeometry
    monitors: tuple[MonitorInfo, ...]
    selected_monitor: MonitorInfo
    is_third_screen_ready: bool
    warning_message: str | None = None


def list_monitors(raw_monitors: Sequence[dict[str, int]] | None = None) -> tuple[VirtualDesktopGeometry, list[MonitorInfo]]:
    """MSS ekran listesini ayrıştırarak sanal masaüstü ve fiziksel/sanal ekranları döndürür."""
    if raw_monitors is None:
        with mss.MSS() as sct:
            raw_monitors = list(sct.monitors)

    if not raw_monitors:
        fallback_vd = VirtualDesktopGeometry(left=0, top=0, width=1920, height=1080)
        fallback_mon = MonitorInfo(index=1, left=0, top=0, width=1920, height=1080, is_primary=True)
        return fallback_vd, [fallback_mon]

    vd_raw = raw_monitors[0]
    virtual_desktop = VirtualDesktopGeometry(
        left=int(vd_raw["left"]),
        top=int(vd_raw["top"]),
        width=max(1, int(vd_raw["width"])),
        height=max(1, int(vd_raw["height"])),
    )

    monitors: list[MonitorInfo] = []
    for idx, mon in enumerate(raw_monitors[1:], start=1):
        left = int(mon["left"])
        top = int(mon["top"])
        is_primary = left == 0 and top == 0
        monitors.append(
            MonitorInfo(
                index=idx,
                left=left,
                top=top,
                width=max(1, int(mon["width"])),
                height=max(1, int(mon["height"])),
                is_primary=is_primary,
            )
        )

    if not monitors:
        monitors.append(
            MonitorInfo(
                index=1,
                left=virtual_desktop.left,
                top=virtual_desktop.top,
                width=virtual_desktop.width,
                height=virtual_desktop.height,
                is_primary=True,
            )
        )

    return virtual_desktop, monitors


def inspect_topology(
    preferred_index: int = 3,
    raw_monitors: Sequence[dict[str, int]] | None = None,
) -> DisplayTopologyResult:
    """Hedef ekranı (varsayılan 3. ekran; 2 ekranda aktif VDD) seçer ve ekran durumunu raporlar."""
    virtual_desktop, monitors = list_monitors(raw_monitors=raw_monitors)
    is_third_ready = len(monitors) >= 3
    vdd_mon = find_virtual_display_monitor(monitors)

    selected = next((m for m in monitors if m.index == preferred_index), None)
    warning: str | None = None

    if selected is None:
        if vdd_mon is not None:
            selected = vdd_mon
        else:
            selected = monitors[-1]
            warning = (
                f"İstenen {preferred_index}. ekran bulunamadı (algılanan ekran sayısı: {len(monitors)}). "
                f"Geçici olarak Ekran {selected.index} seçildi. Bağımsız 3. ekran için Sanal Ekran Sürücüsü (VDD) "
                "etkinleştirilmeli ve Windows 'Masaüstünü bu ekrana genişlet' modunda olmalıdır."
            )
    elif not is_third_ready and preferred_index < 3 and not is_virtual_display_active():
        warning = (
            f"Sistemde şu an {len(monitors)} ekran algılandı. 3 ekranlı kurulum için sanal ekran sürücüsü "
            "eklenebilir."
        )

    global _last_topology_warning
    if warning != _last_topology_warning:
        if warning is not None:
            logger.warning(warning)
        _last_topology_warning = warning

    return DisplayTopologyResult(
        virtual_desktop=virtual_desktop,
        monitors=tuple(monitors),
        selected_monitor=selected,
        is_third_screen_ready=is_third_ready,
        warning_message=warning,
    )


def _run_display_switch(
    mode_flag: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Windows DisplaySwitch.exe aracını belirtilen kip bayrağıyla çalıştırır."""
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    display_switch = Path(sys_root) / "System32" / "DisplaySwitch.exe"
    if not display_switch.exists():
        logger.warning("DisplaySwitch.exe bulunamadı: %s", display_switch)
        return False

    try:
        proc = runner(
            [str(display_switch), mode_flag],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("DisplaySwitch %s çalıştırılamadı: %s", mode_flag, exc)
        return False


def extend_displays_windows(
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Windows yerleşik DisplaySwitch.exe aracıyla ekranları 'Uzalt (Extend)' moduna geçirir."""
    return _run_display_switch("/extend", runner=runner)


def install_virtual_display_windows(
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Proje kökündeki 3_ekran_kur.bat betiğini (UAC yönetici onayıyla) çalıştırarak 3. sanal ekranı kurar."""
    script_path = app_paths.resource_root() / "3_ekran_kur.bat"
    if not script_path.is_file():
        logger.warning("3_ekran_kur.bat bulunamadı: %s", script_path)
        return False
    try:
        proc = runner(
            ["cmd.exe", "/c", str(script_path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Sanal ekran kurulum betiği çalıştırılamadı: %s", exc)
        return False


def _win32_user32(user32: Any | None = None) -> Any | None:
    if user32 is not None:
        return user32
    if sys.platform != "win32":
        return None
    return ctypes.windll.user32


def find_virtual_display_device_name(
    user32: Any | None = None,
    include_detached: bool = False,
) -> str | None:
    """Masaüstüne bağlı (veya `include_detached=True` ise ayrılmış) VDD by MTT cihaz adını döndürür."""
    api = _win32_user32(user32)
    if api is None:
        return None
    try:
        adapter_idx = 0
        while True:
            adapter = _DISPLAY_DEVICEW()
            adapter.cb = ctypes.sizeof(adapter)
            if not api.EnumDisplayDevicesW(None, adapter_idx, ctypes.byref(adapter), 0):
                break
            adapter_idx += 1
            if not include_detached and not (adapter.StateFlags & _DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
                continue
            adapter_id = adapter.DeviceID.lower()
            adapter_str = adapter.DeviceString.lower()
            if "root\\mttvdd" in adapter_id or "virtual display driver" in adapter_str:
                return str(adapter.DeviceName)

            mon_idx = 0
            while True:
                monitor = _DISPLAY_DEVICEW()
                monitor.cb = ctypes.sizeof(monitor)
                if not api.EnumDisplayDevicesW(adapter.DeviceName, mon_idx, ctypes.byref(monitor), 0):
                    break
                mon_idx += 1
                mon_id = monitor.DeviceID.lower()
                mon_str = monitor.DeviceString.lower()
                if "mtt1337" in mon_id or "vdd by mtt" in mon_str:
                    return str(adapter.DeviceName)
    except (AttributeError, OSError) as exc:
        logger.debug("Sanal ekran cihaz adı sorgulanamadı: %s", exc)
    return None


def _read_current_devmode(api: Any, dev_name: str) -> _DEVMODEW | None:
    dm = _DEVMODEW()
    dm.dmSize = ctypes.sizeof(dm)
    if not api.EnumDisplaySettingsW(dev_name, _ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
        return None
    return dm


def get_virtual_display_rect(user32: Any | None = None) -> tuple[int, int, int, int] | None:
    """Aktif VDD sanal ekranının masaüstü koordinatlarını (left, top, width, height) döndürür."""
    api = _win32_user32(user32)
    if api is None:
        return None
    dev_name = find_virtual_display_device_name(user32=api)
    if not dev_name:
        return None
    try:
        dm = _read_current_devmode(api, dev_name)
        if dm is not None:
            return (
                int(dm.dmPosition.x),
                int(dm.dmPosition.y),
                max(1, int(dm.dmPelsWidth)),
                max(1, int(dm.dmPelsHeight)),
            )
    except (AttributeError, OSError) as exc:
        logger.debug("Sanal ekran koordinatları alınamadı: %s", exc)
    return None


def find_virtual_display_monitor(monitors: Sequence[MonitorInfo]) -> MonitorInfo | None:
    """Aktif sanal ekranı (VDD) monitör listesi içinde koordinat veya son-ekran varsayımıyla bulur."""
    if not monitors or not is_virtual_display_active():
        return None
    rect = get_virtual_display_rect()
    if rect is not None:
        v_left, v_top, _v_w, _v_h = rect
        matched = next((m for m in monitors if m.left == v_left and m.top == v_top), None)
        if matched is not None:
            return matched
    if len(monitors) >= 2:
        return monitors[-1]
    return None


def is_virtual_display_active() -> bool:
    """Windows üzerinde sanal ekranın (MttVDD / VDD by MTT) masaüstüne bağlı olup olmadığını döndürür."""
    return find_virtual_display_device_name() is not None


def is_virtual_display_installed(user32: Any | None = None) -> bool:
    """Sanal ekran sürücü düğümünün (bağlı veya masaüstünden ayrılmış) Windows'ta yüklü olup olmadığını döndürür."""
    return find_virtual_display_device_name(user32=user32, include_detached=True) is not None


def _find_display_device_by_pos(api: Any, left: int, top: int) -> str | None:
    """Belirtilen (left, top) masaüstü konumundaki bağlı ekranın Windows cihaz adını bulur."""
    adapter_idx = 0
    while True:
        adapter = _DISPLAY_DEVICEW()
        adapter.cb = ctypes.sizeof(adapter)
        if not api.EnumDisplayDevicesW(None, adapter_idx, ctypes.byref(adapter), 0):
            break
        adapter_idx += 1
        if not (adapter.StateFlags & _DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
            continue
        dm = _read_current_devmode(api, adapter.DeviceName)
        if dm is not None and int(dm.dmPosition.x) == left and int(dm.dmPosition.y) == top:
            return str(adapter.DeviceName)
    return None


def _apply_display_settings(
    api: Any,
    dev_name: str,
    dm: _DEVMODEW,
    width: int,
    height: int,
    orientation: int,
) -> bool:
    dm.dmFields = _DM_PELSWIDTH | _DM_PELSHEIGHT | _DM_DISPLAYORIENTATION
    dm.dmPelsWidth = width
    dm.dmPelsHeight = height
    dm.dmDisplayOrientation = orientation
    for flags in (_CDS_UPDATEREGISTRY, 0):
        res = api.ChangeDisplaySettingsExW(dev_name, ctypes.byref(dm), None, flags, None)
        if res == _DISP_CHANGE_SUCCESSFUL:
            return True
    return False


def set_display_orientation_windows(
    portrait: bool,
    target_monitor: MonitorInfo | None = None,
    user32: Any | None = None,
) -> bool:
    """Sanal ekranı (veya ikincil hedef ekranı) Yatay (1920x1200) / Dikey (1200x1920) arasında döndürür."""
    api = _win32_user32(user32)
    if api is None:
        return False
    try:
        dev_name = find_virtual_display_device_name(user32=api)
        if dev_name is None and target_monitor is not None and not target_monitor.is_primary:
            dev_name = _find_display_device_by_pos(api, target_monitor.left, target_monitor.top)
        if not dev_name:
            logger.warning("Yön değiştirilecek sanal veya ikincil ekran bulunamadı (ana ekran korunur).")
            return False

        dm = _read_current_devmode(api, dev_name)
        if dm is None:
            logger.warning("Ekran ayarları okunamadı: %s", dev_name)
            return False

        cur_w = int(dm.dmPelsWidth)
        cur_h = int(dm.dmPelsHeight)
        if cur_w <= 0 or cur_h <= 0:
            return False

        if (portrait and cur_h > cur_w) or (not portrait and cur_w >= cur_h):
            return True

        target_w = min(cur_w, cur_h) if portrait else max(cur_w, cur_h)
        target_h = max(cur_w, cur_h) if portrait else min(cur_w, cur_h)

        # 1. Doğal çözünürlük kipi (vdd_settings.xml içinde 1200x1920 ve 1920x1200 tanımlı)
        if _apply_display_settings(api, dev_name, dm, target_w, target_h, _DMDO_DEFAULT):
            return True

        # 2. Yedek: fiziksel ikincil monitörlerde Windows döndürme kipi (DMDO_90)
        dm_rot = _read_current_devmode(api, dev_name) or dm
        rot_flag = _DMDO_90 if portrait else _DMDO_DEFAULT
        if _apply_display_settings(api, dev_name, dm_rot, target_w, target_h, rot_flag):
            return True

        logger.warning("Ekran yönü değiştirilemedi (%s -> %dx%d)", dev_name, target_w, target_h)
        return False
    except (AttributeError, OSError) as exc:
        logger.warning("Ekran yönü değiştirme hatası: %s", exc)
        return False


def _disable_vdd_via_display_config() -> bool:
    """Aktif ekran yollarından VDD by MTT sanal ekranını UAC istemeden devre dışı bırakır."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        num_paths = wintypes.UINT()
        num_modes = wintypes.UINT()
        res = user32.GetDisplayConfigBufferSizes(
            _QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
        )
        if res != 0 or num_paths.value == 0:
            logger.warning("GetDisplayConfigBufferSizes başarısız (kod=%s)", res)
            return False

        paths = (_DISPLAYCONFIG_PATH_INFO * num_paths.value)()
        modes = (_DISPLAYCONFIG_MODE_INFO * max(1, num_modes.value))()
        res = user32.QueryDisplayConfig(
            _QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(num_paths),
            paths,
            ctypes.byref(num_modes),
            modes,
            None,
        )
        if res != 0:
            logger.warning("QueryDisplayConfig başarısız (kod=%s)", res)
            return False

        found_vdd = False
        for idx in range(num_paths.value):
            path = paths[idx]
            tgt = _DISPLAYCONFIG_TARGET_DEVICE_NAME()
            tgt.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME
            tgt.header.size = ctypes.sizeof(tgt)
            tgt.header.adapterId = path.targetInfo.adapterId
            tgt.header.id = path.targetInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(tgt)) != 0:
                continue
            friendly = tgt.monitorFriendlyDeviceName.lower()
            dev_path = tgt.monitorDevicePath.lower()
            if "vdd by mtt" in friendly or "mtt1337" in dev_path:
                found_vdd = True
                path.flags &= ~_DISPLAYCONFIG_PATH_ACTIVE
                path.sourceInfo.modeInfoIdx = _DISPLAYCONFIG_PATH_MODE_IDX_INVALID
                path.targetInfo.modeInfoIdx = _DISPLAYCONFIG_PATH_MODE_IDX_INVALID

        if not found_vdd:
            return False

        remaining_active = sum(1 for idx in range(num_paths.value) if paths[idx].flags & _DISPLAYCONFIG_PATH_ACTIVE)
        if remaining_active == 0:
            logger.warning("Tek aktif ekran sanal ekran olduğu için DisplayConfig üzerinden kapatılmadı.")
            return False

        flags = (
            _SDC_APPLY
            | _SDC_USE_SUPPLIED_DISPLAY_CONFIG
            | _SDC_ALLOW_CHANGES
            | _SDC_SAVE_TO_DATABASE
        )
        res = user32.SetDisplayConfig(num_paths.value, paths, num_modes.value, modes, flags)
        if res != 0:
            flags_no_save = _SDC_APPLY | _SDC_USE_SUPPLIED_DISPLAY_CONFIG | _SDC_ALLOW_CHANGES
            res = user32.SetDisplayConfig(num_paths.value, paths, num_modes.value, modes, flags_no_save)
        if res != 0:
            logger.warning("SetDisplayConfig VDD devre dışı bırakılamadı (kod=%s)", res)
            if remaining_active == 1 and _run_display_switch("/internal") and not is_virtual_display_active():
                return True
            return False
        return True
    except (AttributeError, OSError) as exc:
        logger.warning("DisplayConfig üzerinden sanal ekran kapatılamadı: %s", exc)
        return False


def remove_virtual_display_windows(
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Proje kökündeki 3_ekran_kaldir.bat betiğini çalıştırarak Root\\MttVDD cihaz düğümünü kaldırır."""
    script_path = app_paths.resource_root() / "3_ekran_kaldir.bat"
    if not script_path.is_file():
        logger.warning("3_ekran_kaldir.bat bulunamadı: %s", script_path)
        return False
    try:
        proc = runner(
            ["cmd.exe", "/c", str(script_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Sanal ekran kaldırma betiği çalıştırılamadı: %s", exc)
        return False


def disconnect_virtual_display_windows(
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    active_checker: Callable[[], bool] | None = None,
    config_disabler: Callable[[], bool] | None = None,
    installed_checker: Callable[[], bool] | None = None,
) -> bool:
    """Seçenek A: önce sanal ekran cihaz düğümünü tamamen kaldırır, kaldırılamazsa DisplayConfig ile pasifleştirir."""
    check_active = active_checker or is_virtual_display_active
    check_installed = installed_checker or (is_virtual_display_installed if active_checker is None else active_checker)
    disable_cfg = config_disabler or _disable_vdd_via_display_config
    if not check_active() and not check_installed():
        return True
    if remove_virtual_display_windows(runner=runner) and not check_active():
        logger.info("3. Sanal Ekran (VDD) cihaz düğümü sistemden tamamen kaldırıldı.")
        return True
    if check_active() and disable_cfg() and not check_active():
        logger.info("3. Sanal Ekran (VDD) DisplayConfig ile pasifleştirildi.")
        return True
    return False


def ensure_virtual_display_windows(
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    active_checker: Callable[[], bool] | None = None,
) -> bool:
    """Sanal 3. ekran kapalıysa önce uzatmayı dener, hâlâ yoksa kurulum betiğini çalıştırır."""
    check_active = active_checker or is_virtual_display_active
    if check_active():
        return True
    extend_displays_windows(runner=runner)
    if check_active():
        return True
    return install_virtual_display_windows(runner=runner)

