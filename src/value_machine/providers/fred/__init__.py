"""FRED provider: macro series from the St. Louis Fed (FRED).

Reports a series' level, change and historical position; it does not call the regime.
Units are not comparable across series (percent, index, thousands of persons), and
FRED's keyless endpoint does not give them, so without an API key they read UNKNOWN
rather than being assumed. Data are released late and revised afterwards: "latest"
is weeks old by construction, and backtesting against today's vintage of a revised
series is look-ahead bias.
"""
