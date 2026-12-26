"""Where the CSV files live. Defaults to ~/.quick-commerce, override with QCOM_HOME."""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd


def home() -> Path:
    return Path(os.environ.get("QCOM_HOME", Path.home() / ".quick-commerce")).expanduser()


def path(name: str) -> Path:
    return home() / name


def save(df: pd.DataFrame, name: str) -> Path:
    home().mkdir(parents=True, exist_ok=True)
    p = path(name)
    df.to_csv(p, index=False)
    return p
