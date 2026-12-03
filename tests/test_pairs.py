import numpy as np
import pandas as pd

from binancetrade.research.pairs import estimate_beta, generate_signals, spread_stats


def test_pair_beta_and_signal_rules():
    rng = np.random.default_rng(7)
    b = pd.Series(np.exp(np.cumsum(rng.normal(0, 0.01, 200))))
    a = pd.Series(2.0 * b**1.1 * np.exp(rng.normal(0, 0.006, 200)))
    beta = estimate_beta(np.log(a), np.log(b))
    assert beta > 0
    _, z = spread_stats(a, b, lookback=20)
    pos = generate_signals(z, entry_z=1.5, exit_z=0.0, stop_z=4.0, max_hold=30)
    assert set(pos.unique()).issubset({-1.0, 0.0, 1.0})
    assert len(pos) == len(z)
