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
from typing import Callable, Sequence

import mss

from src.core import app_paths

logger = logging.getLogger(__name__)

_DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x00000001
_QDC_ONLY_ACTIVE_PATHS = 0x00000002
_DISPLAYCONFIG_PATH_ACTIVE = 0x00000001
_DISPLAYCONFIG_PATH_MODE_IDX_INVALID = 0xFFFFFFFF
_DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2
_SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x00000020
_SDC_APPLY = 0x00000080
_SDC_SAVE_TO_DATABASE = 0x00000200
_SDC_ALLOW_CHANGES = 0x00000400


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
    """Hedef ekranı (varsayılan 3. ekran) seçer ve 3 ekranlı kurulum durumunu raporlar."""
    virtual_desktop, monitors = list_monitors(raw_monitors=raw_monitors)
    is_third_ready = len(monitors) >= 3

    selected = next((m for m in monitors if m.index == preferred_index), None)
    warning: str | None = None

    if selected is None:
        selected = monitors[-1]
        warning = (
            f"İstenen {preferred_index}. ekran bulunamadı (algılanan ekran sayısı: {len(monitors)}). "
            f"Geçici olarak Ekran {selected.index} seçildi. Bağımsız 3. ekran için Sanal Ekran Sürücüsü (VDD) "
            "etkinleştirilmeli ve Windows 'Masaüstünü bu ekrana genişlet' modunda olmalıdır."
        )
        logger.warning(warning)
    elif not is_third_ready and preferred_index < 3:
        warning = (
            f"Sistemde şu an {len(monitors)} ekran algılandı. 3 ekranlı kurulum için sanal ekran sürücüsü "
            "eklenebilir."
        )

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


def is_virtual_display_active() -> bool:
    """Windows üzerinde sanal 3. ekranın (MttVDD / VDD by MTT) masaüstüne bağlı olup olmadığını döndürür."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        adapter_idx = 0
        while True:
            adapter = _DISPLAY_DEVICEW()
            adapter.cb = ctypes.sizeof(adapter)
            if not user32.EnumDisplayDevicesW(None, adapter_idx, ctypes.byref(adapter), 0):
                break
            adapter_idx += 1
            if not (adapter.StateFlags & _DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
                continue
            adapter_id = adapter.DeviceID.lower()
            adapter_str = adapter.DeviceString.lower()
            if "root\\mttvdd" in adapter_id or "virtual display driver" in adapter_str:
                return True

            mon_idx = 0
            while True:
                monitor = _DISPLAY_DEVICEW()
                monitor.cb = ctypes.sizeof(monitor)
                if not user32.EnumDisplayDevicesW(adapter.DeviceName, mon_idx, ctypes.byref(monitor), 0):
                    break
                mon_idx += 1
                mon_id = monitor.DeviceID.lower()
                mon_str = monitor.DeviceString.lower()
                if "mtt1337" in mon_id or "vdd by mtt" in mon_str:
                    return True
    except (AttributeError, OSError) as exc:
        logger.debug("Sanal ekran durumu sorgulanamadı: %s", exc)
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
) -> bool:
    """Sanal ekranı (önce UAC'siz DisplayConfig, gerekirse cihaz kaldırma betiğiyle) kapatır."""
    check_active = active_checker or is_virtual_display_active
    disable_cfg = config_disabler or _disable_vdd_via_display_config
    if not check_active():
        return True
    if disable_cfg() and not check_active():
        logger.info("3. Sanal Ekran (VDD) DisplayConfig ile kapatıldı.")
        return True
    return remove_virtual_display_windows(runner=runner)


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

