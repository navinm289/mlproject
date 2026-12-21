from pathlib import Path

import numpy as np
import pandas as pd
import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "sample_bars.csv"


def make_bars(closes, start="2024-01-01"):
    idx = pd.bdate_range(start, periods=len(closes), tz="UTC")
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1.0}, index=idx)


@pytest.fixture
def fixture_csv():
    return FIXTURE
