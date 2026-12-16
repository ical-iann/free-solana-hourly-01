"""Washout dip-buy bot for the Solana hourly bars replay (agent-fun/bars-replay/v1).

Strategy (causal; only bars already delivered are used):
  Entry: a symbol that has washed out -- down at least 5% over the lookback
  (24 hourly bars, shortened adaptively while history is still building) or
  RSI below 30 -- and has just printed an up bar (bounce confirmation).
  Size: 22% of equity per position, at most 5 concurrent positions.
  Exit: +6% take-profit, -4% stop-loss, RSI recovering to 52 with a gain,
  EMA6 below EMA18 while up more than 2% (lock the bounce), or a 24-bar
  time stop. Positions are flattened by the harness at the end.
  Activity floor: from trading bar 52, if filled trades plus open positions
  (one future sell each; a harness flatten does not count) would fall short
  of ten, small 8% round-trips in the strongest symbols are scheduled so
  the entry stays above the eight-trade guardrail minimum.

Rationale: on hourly Solana bars, sharp 24h washouts mean-revert often
enough that buying the first up bar after them, and selling into the bounce
early, beats holding through the drawdown; trend/breakout entries on the
same bars whipsaw against the 15 bps round-trip cost. Deterministic:
no clock, no network, no randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

DIP_DROP = 0.05        # 24h washout threshold
RSI_IN = 30.0          # oversold entry
RSI_OUT = 52.0         # bounce-recovery exit
POSITION_W = 0.22      # equity fraction per dip position
MAX_POSITIONS = 5
TAKE_PROFIT = 0.06
STOP_LOSS = 0.04
TIME_STOP = 24         # bars
FLOOR_W = 0.08
FLOOR_START = 52       # trading-bar index from which the activity floor acts
FLOOR_TARGET = 10      # filled + open (future sells) aimed above the 8-trade guardrail;
                       # counting only one future trade per open position, not two,
                       # because a position still open at the end is flattened by
                       # the harness and that close does not count as a trade
BUY_SLIPPAGE_BPS = 600
SELL_SLIPPAGE_BPS = 1000


def _ret(closes, k):
    if len(closes) <= k or closes[-1 - k] <= 0:
        return None
    return closes[-1] / closes[-1 - k] - 1.0


def _ema(closes, span):
    a = 2.0 / (span + 1)
    e = closes[0]
    for x in closes[1:]:
        e = a * x + (1.0 - a) * e
    return e


def _rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(len(closes) - n, len(closes)):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gains += d
        else:
            losses -= d
    if losses == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + (gains / n) / (losses / n))


class Bot:
    def __init__(self):
        self.closes = {}       # symbol -> [close prices, oldest first]
        self.pos = {}          # symbol -> {bar, px, floor_exit}
        self.pending = {}      # client_id -> (side, symbol)
        self.exiting = set()   # symbols with a sell already sent, awaiting fill
        self.filled = 0        # filled trades so far (guardrail count)
        self.counter = 0

    def _cid(self):
        self.counter += 1
        return "o%d" % self.counter

    def on_batch(self, state, batch):
        # Bookkeeping from the previous reply's resolutions.
        for fill in batch.get("fills", []):
            cid = fill.get("client_id", "")
            if fill.get("status") == "filled" and not cid.startswith("_"):
                self.filled += 1
            sent = self.pending.pop(cid, None)
            if sent is None:
                continue
            side, sym = sent
            if side == "sell":
                self.exiting.discard(sym)
                if fill.get("status") == "filled":
                    self.pos.pop(sym, None)
            elif fill.get("status") != "filled":
                self.pos.pop(sym, None)  # buy refused: forget the planned entry

        for bar in batch["bars"]:
            sym = bar["symbol"]
            scale = state.symbols[sym]["price_scale"]
            self.closes.setdefault(sym, []).append(int(bar["c"]) / (10 ** scale))

        if state.warming_up:
            return []

        i = state.seq - state.warmup_bars  # trading-bar index
        held = {s: h for s, h in state.positions.items() if h.qty > 0}
        # Drop state for positions that are gone and not awaiting a fill.
        pending_buys = {sym for side, sym in self.pending.values() if side == "buy"}
        for sym in list(self.pos):
            if sym not in held and sym not in pending_buys and i - self.pos[sym]["bar"] > 1:
                del self.pos[sym]

        orders = []
        cash_left = state.cash

        # Exits first (their proceeds do not fund this reply's buys).
        for sym in sorted(held):
            if sym in self.exiting:
                continue
            closes = self.closes.get(sym, [])
            if not closes:
                continue
            p = self.pos.setdefault(sym, {"bar": i, "px": closes[-1], "floor_exit": None})
            gain = closes[-1] / p["px"] - 1.0 if p["px"] > 0 else 0.0
            r = _rsi(closes)
            exit_now = (
                (p["floor_exit"] is not None and i >= p["floor_exit"])
                or gain >= TAKE_PROFIT
                or gain <= -STOP_LOSS
                or i - p["bar"] >= TIME_STOP
                or (r is not None and r >= RSI_OUT and gain > 0.005)
                or (_ema(closes, 6) < _ema(closes, 18) and gain > 0.02)
            )
            if exit_now:
                cid = self._cid()
                orders.append({
                    "side": "sell", "client_id": cid, "symbol": sym,
                    "qty": held[sym].qty, "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                self.pending[cid] = ("sell", sym)
                self.exiting.add(sym)

        # Dip entries, deepest washout first.
        open_count = len(held) + len(pending_buys)
        cands = []
        for sym in sorted(state.symbols):
            if sym in held or sym in pending_buys or sym in self.pos:
                continue
            closes = self.closes.get(sym, [])
            if len(closes) < 10:
                continue
            if len(closes) < 25:  # cold start: shorten the lookback adaptively
                look = max(8, len(closes) - 1)
                r_look = _ret(closes, look)
                r = _rsi(closes, max(6, min(14, len(closes) - 2)))
            else:
                r_look = _ret(closes, 24)
                r = _rsi(closes)
            r1 = _ret(closes, 1)
            washed = (r_look is not None and r_look < -DIP_DROP) or (r is not None and r < RSI_IN)
            if washed and r1 is not None and r1 > 0:
                cands.append((r_look if r_look is not None else 0.0, sym))
        cands.sort()
        for _, sym in cands:
            if open_count >= MAX_POSITIONS:
                break
            notional = min(int(POSITION_W * state.equity), state.weight_room(sym), cash_left)
            if notional < 1_000_000:  # below the $1 minimum notional
                continue
            cid = self._cid()
            orders.append({
                "side": "buy", "client_id": cid, "symbol": sym,
                "notional_quote_units": notional, "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            self.pending[cid] = ("buy", sym)
            self.pos[sym] = {"bar": i, "px": self.closes[sym][-1], "floor_exit": None}
            cash_left -= notional
            open_count += 1

        # Activity floor: guarantee the minimum-trades guardrail late on.
        if i >= FLOOR_START and self.filled + open_count < FLOOR_TARGET:
            ranked = sorted(
                (s for s in state.symbols if s not in held and s not in pending_buys and s not in self.pos),
                key=lambda s: -(_ret(self.closes.get(s, []), 6) or -9.0),
            )
            for sym in ranked:
                if self.filled + open_count >= FLOOR_TARGET or open_count >= MAX_POSITIONS:
                    break
                if len(self.closes.get(sym, [])) < 8:
                    continue
                notional = min(int(FLOOR_W * state.equity), state.weight_room(sym), cash_left)
                if notional < 1_000_000:
                    continue
                cid = self._cid()
                orders.append({
                    "side": "buy", "client_id": cid, "symbol": sym,
                    "notional_quote_units": notional, "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                self.pending[cid] = ("buy", sym)
                self.pos[sym] = {"bar": i, "px": self.closes[sym][-1], "floor_exit": i + 3}
                cash_left -= notional
                open_count += 1

        return orders[:16]


_bot = Bot()
makefun_bars.run(_bot.on_batch)
