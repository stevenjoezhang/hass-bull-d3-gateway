"""Small data models shared by config flow and runtime."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class D3Device:
    """One PID 309 device returned by MosHome."""

    iot_id: str
    device_name: str
    label: str
    family_id: str
    family_name: str = ""
