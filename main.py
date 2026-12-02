"""BTC scalp bot for make.fun btc-race-4h-20261201-1000.

Strategy (long-only, one asset CBBTC on 1-minute bars, $1,000 paper USDC):
a "core + scale" trend rider. A core position (80% of equity) rides the
hourly trend: it is entered on an EMA(6) cross above EMA(24) or on a
confirmed uptrend (60-minute return >= +20 bps with price above the fast
EMA), and it is exited only lazily, on a 90 bps trailing drawdown from the
peak since entry or a 150 bps hard stop, so short chop does not whipsaw it
out of the drift. While the core is held, the bot scales around it with
small $110 trades that both harvest chop and keep the trade count up: it
trims $101 on a rip (unrealised gain >= +15 bps) and adds $100 on a dip
(5-minute return <= -8 bps with the last minute turning up), capped at 85%
of equity. Entries need a minimum volatility (mean absolute 1-minute move
>= 3 bps over 30 bars) so the bot stays out of dead-flat chop, and a
one-bar cooldown separates decisions.

Fills land at the next bar's open, one bar later, and a full round trip
costs roughly 15-20 bps (4 bps fee each way, 2 bps slippage each way, plus
constant-product impact), so the small scale trades are sized at $100: big
enough to clear the $100 minimum notional, small enough that their impact
stays near 1-2 bps.

Deterministic: pure functions of the bars and the account the harness
sends. No network, no wall clock, no environment reads, no files, no
randomness. Only the Python standard library is used.
"""

import json
import math
import sys

SYMBOL = "CBBTC"

# --- strategy constants (tuned on the frozen 24 h dev window) -------------
EMA_FAST = 6
EMA_SLOW = 24
EMA_LONG = 120
WARMUP_BARS = 30          # bars of history before the first trade
MIN_VOL_BPS = 3.0         # min mean |1-min move| over 30 bars to trade
MIN_RET60_BPS = 20.0      # 60-min return that confirms an uptrend
MIN_DIST_LONG_BPS = -10.0  # price vs EMA(120): not far below the long trend
CORE_FRAC = 0.80          # core position as a share of equity
MAX_WEIGHT = 0.85         # position cap as a share of equity
SCALE_USD = 100.0         # size of each scale-in trade (>= $100 min)
SELL_USD = 101.0          # size of each trim sale (a $1 margin over the $100 min)
TRAIL_BPS = 90.0          # trailing drawdown from peak that exits the core
HARD_SL_BPS = 150.0       # hard stop vs average cost
TRIM_PNL_BPS = 15.0       # unrealised gain that triggers a trim
DIP_BPS = 8.0             # 5-min dip that triggers a scale-in
COOLDOWN_BARS = 1
MAX_SLIPPAGE_BPS = 100


def ema_update(prev, price, period):
    """One exponential-moving-average step (None seeds at the price)."""
    if prev is None:
        return price
    alpha = 2.0 / (period + 1)
    return price * alpha + prev * (1.0 - alpha)


class Bot:
    """Holds the strategy state; one Bot per run."""

    def __init__(self, hello):
        self.hello = hello
        self.capital_units = int(hello["capital"]["quote_units"])
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.warmup_bars = int(hello.get("warmup_bars", 0))
        sym = hello["symbols"][0]
        self.price_scale = int(sym["price_scale"])
        self.qty_scale = int(sym["qty_scale"])
        self.seq = -1
        self.cash = self.capital_units
        self.equity = self.capital_units
        self.qty = 0            # held quantity, raw units at qty_scale
        self.cost_units = 0     # cost of the held position, quote units
        self.closes = []        # close prices in USD (floats)
        self.rets = []          # 1-min log returns in bps (floats)
        self.ema_fast = None
        self.ema_slow = None
        self.ema_long = None
        self.peak_since_entry = 0.0
        self.cooldown = 0
        self.order_no = 0

    # -- account / market helpers -------------------------------------------
    def price_usd(self, bar):
        return int(bar["c"]) / (10 ** self.price_scale)

    def qty_to_usd(self, qty_raw, price):
        return qty_raw / (10 ** self.qty_scale) * price

    def usd_to_qty(self, usd, price):
        return int(round(usd * (10 ** self.qty_scale) / price))

    def usd_to_quote_units(self, usd):
        return int(round(usd * (10 ** self.quote_scale)))

    def avg_cost_usd(self):
        """Average fill price of the held position, in USD."""
        if self.qty <= 0:
            return 0.0
        cost_usd = self.cost_units / (10 ** self.quote_scale)
        qty_btc = self.qty / (10 ** self.qty_scale)
        return cost_usd / qty_btc

    def apply_account(self, account):
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.qty = 0
        self.cost_units = 0
        for pos in account["positions"]:
            if pos["symbol"] == SYMBOL:
                self.qty = int(pos["qty"])
                self.cost_units = int(pos["cost_quote_units"])
        if self.qty <= 0:
            self.peak_since_entry = 0.0

    def next_client_id(self):
        self.order_no += 1
        return "o%d" % self.order_no

    # -- per-batch decision --------------------------------------------------
    def decide(self, batch):
        """Return the list of orders for this batch (0 or 1 order)."""
        bar = None
        for candidate in batch.get("bars", []):
            if candidate.get("symbol") == SYMBOL:
                bar = candidate
                break
        if bar is None:
            return []
        price = self.price_usd(bar)
        prev_fast = self.ema_fast
        prev_slow = self.ema_slow
        self.ema_fast = ema_update(self.ema_fast, price, EMA_FAST)
        self.ema_slow = ema_update(self.ema_slow, price, EMA_SLOW)
        self.ema_long = ema_update(self.ema_long, price, EMA_LONG)
        if self.closes:
            self.rets.append(math.log(price / self.closes[-1]) * 10000.0)
        self.closes.append(price)
        if self.qty > 0 and price > self.peak_since_entry:
            self.peak_since_entry = price
        if self.cooldown > 0:
            self.cooldown -= 1

        seq = int(batch["seq"])
        if seq < self.warmup_bars or len(self.closes) <= WARMUP_BARS:
            return []
        if len(self.rets) < 10:
            return []

        equity_usd = self.equity / (10 ** self.quote_scale)
        cash_usd = self.cash / (10 ** self.quote_scale)
        pos_usd = self.qty_to_usd(self.qty, price)

        window = self.rets[-30:]
        vol_bps = sum(abs(r) for r in window) / len(window)
        ret1 = self.rets[-1]
        ret5 = math.log(price / self.closes[-6]) * 10000.0 if len(self.closes) >= 6 else 0.0
        ret60 = math.log(price / self.closes[-61]) * 10000.0 if len(self.closes) >= 61 else 0.0
        dist_long_bps = (price - self.ema_long) / price * 10000.0
        cross_up = (prev_fast is not None and prev_slow is not None
                    and prev_fast <= prev_slow and self.ema_fast > self.ema_slow)
        trend_up = ret60 >= MIN_RET60_BPS and dist_long_bps >= MIN_DIST_LONG_BPS

        if self.qty <= 0:
            if vol_bps < MIN_VOL_BPS:
                return []
            if cross_up or (trend_up and self.ema_fast > self.ema_slow and ret1 >= 0):
                size = min(equity_usd * CORE_FRAC, cash_usd)
                if size >= 100.0:
                    self.cooldown = COOLDOWN_BARS
                    return [self.buy_order(size)]
            return []

        # Holding a position.
        cost = self.avg_cost_usd()
        pnl_bps = (price - cost) / cost * 10000.0 if cost > 0 else 0.0
        trail_bps = ((self.peak_since_entry - price) / price * 10000.0
                     if self.peak_since_entry > 0 else 0.0)
        if self.cooldown > 0:
            return []
        # Full exit: wide trailing stop, or hard stop. (An EMA cross-down
        # alone does NOT exit: in testing it whipsawed the core out of the
        # drift and back in higher, so the cross exit stays disabled.)
        if trail_bps >= TRAIL_BPS or pnl_bps <= -HARD_SL_BPS:
            self.cooldown = COOLDOWN_BARS
            return [self.sell_order(self.qty)]
        # Trim on a rip, keeping at least $230 of position behind.
        if pnl_bps >= TRIM_PNL_BPS and ret5 >= 0.0 and pos_usd > SELL_USD + 120.0:
            trim_qty = self.usd_to_qty(SELL_USD, price)
            if 0 < trim_qty < self.qty:
                self.cooldown = COOLDOWN_BARS
                return [self.sell_order(trim_qty)]
        # Scale in on a dip that is turning up, up to the weight cap.
        if ret5 <= -DIP_BPS and ret1 >= 0 and pos_usd < equity_usd * MAX_WEIGHT:
            room = equity_usd * MAX_WEIGHT - pos_usd
            add = min(SCALE_USD, room, cash_usd)
            if add >= 100.0:
                self.cooldown = COOLDOWN_BARS
                return [self.buy_order(add)]
        return []

    def buy_order(self, usd):
        return {
            "side": "buy",
            "client_id": self.next_client_id(),
            "symbol": SYMBOL,
            "notional_quote_units": str(self.usd_to_quote_units(usd)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_order(self, qty_raw):
        return {
            "side": "sell",
            "client_id": self.next_client_id(),
            "symbol": SYMBOL,
            "qty": str(int(qty_raw)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            if msg.get("protocol") != "agent-fun/bars-replay/v1":
                raise SystemExit("unknown protocol")
            bot = Bot(msg)
        elif kind == "batch":
            bot.seq = int(msg["seq"])
            bot.apply_account(msg["account"])
            orders = bot.decide(msg)
            reply = json.dumps({"type": "reply", "seq": int(msg["seq"]),
                                "orders": orders}, separators=(",", ":"))
            out.write(reply + "\n")
            out.flush()
        elif kind == "done":
            return
        else:
            raise SystemExit("unknown message type: %r" % (kind,))


if __name__ == "__main__":
    main()
