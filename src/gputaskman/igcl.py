"""Read-only Intel Graphics Control Library telemetry from the installed Windows driver.

ABI and units: https://intel.github.io/drivers.gpu.control-library/Control/api.html
"""
from __future__ import annotations

import ctypes
import math
import os

from .dxgi import Adapter
from .telemetry import DeviceTelemetry


class _Init(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("version", ctypes.c_uint8),
                ("app_version", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("supported_version", ctypes.c_uint32), ("app_id", ctypes.c_uint8 * 16)]


class _Luid(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_int32)]


class _Properties(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("version", ctypes.c_uint8), ("device_id", ctypes.c_void_p),
                ("device_id_size", ctypes.c_uint32), ("device_type", ctypes.c_uint32),
                ("supported", ctypes.c_uint32), ("driver_version", ctypes.c_uint64),
                ("firmware", ctypes.c_uint64 * 3), ("vendor", ctypes.c_uint32),
                ("device", ctypes.c_uint32), ("revision", ctypes.c_uint32),
                ("eus", ctypes.c_uint32), ("subslices", ctypes.c_uint32), ("slices", ctypes.c_uint32),
                ("name", ctypes.c_char * 100), ("flags", ctypes.c_uint32), ("frequency", ctypes.c_uint32),
                ("subsystem", ctypes.c_uint16), ("subsystem_vendor", ctypes.c_uint16),
                ("bdf", ctypes.c_uint8 * 3), ("xe_cores", ctypes.c_uint32), ("reserved", ctypes.c_char * 108)]


class _Value(ctypes.Union):
    _fields_ = [("i8", ctypes.c_int8), ("u8", ctypes.c_uint8), ("i16", ctypes.c_int16),
                ("u16", ctypes.c_uint16), ("i32", ctypes.c_int32), ("u32", ctypes.c_uint32),
                ("i64", ctypes.c_int64), ("u64", ctypes.c_uint64),
                ("f32", ctypes.c_float), ("f64", ctypes.c_double)]


class _Item(ctypes.Structure):
    _fields_ = [("supported", ctypes.c_bool), ("units", ctypes.c_uint32),
                ("type", ctypes.c_uint32), ("value", _Value)]


class _Psu(ctypes.Structure):
    _fields_ = [("supported", ctypes.c_bool), ("kind", ctypes.c_uint32),
                ("energy", _Item), ("voltage", _Item)]


class _Telemetry(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("version", ctypes.c_uint8),
                ("timestamp", _Item), ("gpu_energy", _Item), ("gpu_voltage", _Item),
                ("gpu_clock", _Item), ("gpu_temperature", _Item), ("global_activity", _Item),
                ("render_activity", _Item), ("media_activity", _Item),
                ("gpu_limits", ctypes.c_bool * 5), ("vram_energy", _Item), ("vram_voltage", _Item),
                ("vram_clock", _Item), ("vram_effective_clock", _Item), ("vram_read", _Item),
                ("vram_write", _Item), ("vram_temperature", _Item), ("vram_limits", ctypes.c_bool * 5),
                ("card_energy", _Item), ("psu", _Psu * 5), ("fans", _Item * 5),
                ("gpu_vr_temp", _Item), ("vram_vr_temp", _Item), ("sa_vr_temp", _Item),
                ("effective_clock", _Item), ("overvoltage_percent", _Item), ("power_percent", _Item),
                ("temperature_percent", _Item), ("read_bandwidth", _Item), ("write_bandwidth", _Item)]


_VALUE_FIELDS = ("i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64", "f32", "f64")


def _number(item: _Item, units: int) -> float | None:
    if not item.supported or item.units != units or item.type >= len(_VALUE_FIELDS):
        return None
    value = float(getattr(item.value, _VALUE_FIELDS[item.type]))
    return value if math.isfinite(value) else None


class Igcl:
    def __init__(self, adapter: Adapter, index: int):
        self.dll = None
        self.context = ctypes.c_void_p()
        self.device = None
        self.index = index
        self.baseline: tuple[float, float] | None = None
        self.status = "Intel IGCL telemetry unavailable"
        try:
            path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "ControlLib.dll")
            self.dll = ctypes.CDLL(path)
            self.dll.ctlInit.argtypes = [ctypes.POINTER(_Init), ctypes.POINTER(ctypes.c_void_p)]
            self.dll.ctlClose.argtypes = [ctypes.c_void_p]
            self.dll.ctlEnumerateDevices.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
                                                      ctypes.POINTER(ctypes.c_void_p)]
            self.dll.ctlGetDeviceProperties.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Properties)]
            self.dll.ctlPowerTelemetryGet.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Telemetry)]
            for name in ("ctlInit", "ctlClose", "ctlEnumerateDevices", "ctlGetDeviceProperties",
                         "ctlPowerTelemetryGet"):
                getattr(self.dll, name).restype = ctypes.c_uint32
            init = _Init(size=ctypes.sizeof(_Init), app_version=1 << 16, flags=1)
            status = self.dll.ctlInit(ctypes.byref(init), ctypes.byref(self.context))
            if status != 0:
                self.status = f"Intel IGCL initialization unavailable (0x{status:08X})"
                return
            count = ctypes.c_uint32()
            status = self.dll.ctlEnumerateDevices(self.context, ctypes.byref(count), None)
            if status != 0 or not 0 < count.value <= 256:
                self.status = f"Intel IGCL adapter enumeration unavailable (0x{status:08X}, count {count.value})"
                return
            handles = (ctypes.c_void_p * count.value)()
            status = self.dll.ctlEnumerateDevices(self.context, ctypes.byref(count), handles)
            if status != 0 or count.value > len(handles):
                self.status = f"Intel IGCL adapter enumeration failed (0x{status:08X})"
                return
            matches = []
            for handle in handles[:count.value]:
                luid = _Luid()
                props = _Properties(size=ctypes.sizeof(_Properties), device_id=ctypes.addressof(luid),
                                    device_id_size=ctypes.sizeof(luid))
                status = self.dll.ctlGetDeviceProperties(handle, ctypes.byref(props))
                if status != 0:
                    self.status = f"Intel IGCL adapter identity unavailable (0x{status:08X})"
                    return
                if props.device_id_size != ctypes.sizeof(luid):
                    self.status = "Intel IGCL returned an invalid adapter LUID size"
                    return
                key = ((luid.high & 0xffffffff) << 32) | luid.low
                if handle and key == adapter.luid and props.vendor == adapter.vendor_id and props.device_type == 1:
                    matches.append(handle)
            if len(matches) != 1:
                self.status = "Intel IGCL could not uniquely match the selected adapter LUID"
                return
            self.device = matches[0]
            self.sample()  # energy counters require two samples
        except (OSError, AttributeError) as error:
            self.status = f"Intel IGCL telemetry unavailable ({error})"
        finally:
            if self.device is None:
                self.close()

    def sample(self) -> DeviceTelemetry | None:
        if self.device is None:
            return None
        data = _Telemetry(size=ctypes.sizeof(_Telemetry))
        try:
            status = self.dll.ctlPowerTelemetryGet(self.device, ctypes.byref(data))
        except (OSError, AttributeError) as error:
            self.baseline = None
            self.status = f"Intel IGCL telemetry query unavailable ({error})"
            return None
        if status != 0:
            self.baseline = None
            self.status = f"Intel IGCL telemetry query failed (0x{status:08X})"
            return None
        clock, temp = _number(data.gpu_clock, 0), _number(data.gpu_temperature, 5)
        if clock is not None and clock < 0:
            clock = None
        timestamp, energy = _number(data.timestamp, 7), _number(data.gpu_energy, 6)
        power = None
        if timestamp is not None and energy is not None and timestamp >= 0 and energy >= 0:
            if self.baseline:
                old_time, old_energy = self.baseline
                if timestamp > old_time and energy >= old_energy:
                    power = (energy - old_energy) / (timestamp - old_time)
                    if not math.isfinite(power):
                        power = None
                if timestamp != old_time:
                    self.baseline = (timestamp, energy)
            else:
                self.baseline = (timestamp, energy)
        else:
            self.baseline = None
        missing = []
        if clock is None:
            missing.append("GT clock unavailable")
        if temp is None:
            missing.append("GPU temperature unavailable")
        if power is None:
            missing.append("GPU-chip power needs a later sample" if self.baseline else "GPU-chip power unavailable")
        self.status = "Intel IGCL: " + ", ".join(missing) if missing else ""
        return DeviceTelemetry(index=self.index, source="Intel IGCL", sm_clock=clock, temp=temp, power_w=power,
                               power_kind="GPU chip" if power is not None else "")

    def close(self) -> None:
        self.device = None
        if self.dll is not None and self.context.value:
            context, self.context = self.context, ctypes.c_void_p()
            self.dll.ctlClose(context)
