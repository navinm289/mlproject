"""Top-level package for mlproject."""

from typing import Any

__all__ = ["read_sas_with_metadata"]


def __getattr__(name: str) -> Any:
    # Imported lazily so subpackages such as ``mlproject.tradingbot`` work
    # without pyspark installed.
    if name == "read_sas_with_metadata":
        from .pyspark_sas import read_sas_with_metadata

        return read_sas_with_metadata
    raise AttributeError(f"module 'mlproject' has no attribute {name!r}")
