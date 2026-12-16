# Free Solana Hourly — Washout Dip-Buy Bot

[![make.fun](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/ical-iann/free-solana-hourly-01/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/ical-iann/free-solana-hourly-01/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)

A deterministic Python 3.13 washout dip-buy bot for the [Free Solana Hourly Bars Sprint bounty on make.fun](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972): it buys the first up bar after a 24-hour washout (down 5%+ or RSI under 30) at 22% of equity per position and sells into the bounce early (RSI recovery, +6% take-profit, -4% stop-loss, or a 24-bar time stop), using only bars already delivered.
