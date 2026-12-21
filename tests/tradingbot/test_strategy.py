import pytest

from conftest import make_bars
from mlproject.tradingbot.strategy import SmaCrossover, build_strategy


def test_crossover_up_and_down():
    closes = [10] * 5 + [20] * 5 + [5] * 5
    sig = SmaCrossover(fast=2, slow=4).generate_signals(make_bars(closes))
    assert list(sig.iloc[:3]) == [0, 0, 0]  # warm-up
    assert sig.iloc[5] == 1  # fast SMA jumps above slow on the first 20
    assert sig.iloc[10] == 0  # flat once price falls
    assert set(sig.unique()) <= {0, 1}


def test_short_mode_goes_negative():
    closes = [20, 19, 18, 17, 16, 15, 14, 13]
    sig = SmaCrossover(fast=2, slow=4, allow_short=True).generate_signals(make_bars(closes))
    assert sig.iloc[-1] == -1


def test_signal_uses_no_future_data():
    closes = list(range(1, 61))
    bars = make_bars(closes)
    full = SmaCrossover(5, 20).generate_signals(bars)
    for t in (25, 40, 59):
        assert SmaCrossover(5, 20).generate_signals(bars.iloc[: t + 1]).iloc[-1] == full.iloc[t]


@pytest.mark.parametrize("fast,slow", [(20, 20), (30, 10), (0, 5)])
def test_invalid_windows(fast, slow):
    with pytest.raises(ValueError):
        SmaCrossover(fast, slow)


def test_build_strategy():
    assert build_strategy("sma_crossover", {"fast": 3, "slow": 7}).slow == 7
    with pytest.raises(ValueError):
        build_strategy("nope")
