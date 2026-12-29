"""Highest memory use of the whole computer and its graphics card while something runs."""
import ctypes
import subprocess
import sys
import threading


def ram_used():
    """Memory in use in MB, or None where it cannot be read."""
    if sys.platform == "win32":
        class Status(ctypes.Structure):  # MEMORYSTATUSEX
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32), ("total", ctypes.c_uint64), ("free", ctypes.c_uint64), ("rest", ctypes.c_uint64 * 5)]
        status = Status(length=ctypes.sizeof(Status))
        return (status.total - status.free) / 2**20 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None
    try:
        with open("/proc/meminfo", encoding="ascii") as file:
            values = {line.split(":")[0]: int(line.split()[1]) for line in file}
        return (values["MemTotal"] - values["MemAvailable"]) / 1024
    except (OSError, KeyError, ValueError):
        return None


def vram_used():
    """Graphics memory in use in MB on the first NVIDIA card, or None without one."""
    try:
        answer = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10, check=True)
        return float(answer.stdout.splitlines()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


class PeakMemory:
    """with PeakMemory() as peak: ...  then peak.ram and peak.vram in MB, or None."""
    def __enter__(self):
        self.ram, self.vram, self.stop = ram_used(), vram_used(), threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)
        self.thread.start()
        return self

    def watch(self):
        while not self.stop.wait(0.5):
            self.look()

    def look(self):
        for name, value in (("ram", ram_used()), ("vram", vram_used() if self.vram is not None else None)):
            if value is not None:
                setattr(self, name, max(getattr(self, name) or 0, value))

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()
        self.look()
