# EMA-VWAP

Watches **SPY on 3-minute candles** and posts a Discord card each time the
**EMA(9)** crosses the **session VWAP**:

| Event | Signal |
|---|---|
| EMA crosses **below** VWAP | **PUTS** |
| EMA crosses **above** VWAP | **CALLS** |

**Phase 1 is identification only.** No orders are placed and no contract is
picked: the card names a direction. Phase 2 adds entries plus the scaling,
trims and trailing stop from
[options-scanner](https://github.com/willmcdonald21/options-scanner).

## Indicators

They match TradingView's built-ins, so the cards line up with the chart:

| | Setting |
|---|---|
| EMA | length 9, source close. Seeded with the SMA of the first 9 bars, then runs **continuously across days** |
| VWAP | anchor **Session**, source **(O+H+L+C)/4**, offset 0. Restarts at 09:30 ET each day |

To compare with TradingView, open SPY at 3m with extended hours **off**, then add
EMA 9 and VWAP (Anchor Session, Source ohlc4). With extended hours on, set
`strategy.rth_only: false`.

## When a signal fires

**On the bar close** (`strategy.confirm_on: close`, the default). Each 3-minute
bar is judged once, as soon as it completes: if the EMA closed on the other side
of VWAP from the previous bar, the card goes out a few seconds after the close.
The bar still forming never counts, so the EMA hugging VWAP inside a bar is
silent. This is exactly how `--replay` and TradingView's
`ta.crossover`/`ta.crossunder` mark crosses, so live and replay agree.

```
PUTS — SPY
EMA(9) crossed below VWAP · on the 3-min bar close (10:42 ET)
Price      EMA        VWAP       Time
601.18     601.22     601.25     10:42:04 ET
```

- **Why not intrabar?** `confirm_on: intrabar` fires on every update of the
  forming bar, up to 3 minutes sooner, but whipsaws: on 2026-12-23 it posted 12
  alerts in 8 minutes while the bar closes showed no cross at all.
  `min_seconds_between_signals` damps it a little (intrabar only).
- **A cross missed while the feed was down is not posted late.** It updates the
  side quietly; only a cross on the bar that just closed alerts.
- **Regular hours only** (09:30–16:00 ET, early closes respected).
- **No signal at startup.** The first reading only records which side the EMA is
  on, so a restart mid-day doesn't announce an old cross.
- **Touching VWAP is not a cross.** An exact tie keeps the previous side.

Signal cards go to the signals channel and nothing else does. To a separate
critical channel (`CRITICAL_WEBHOOK_URL`, one-line cards) the bot posts when it starts (with the
current side), when it stops, and
when the feed has a problem: Gateway disconnected, no bars for 60s in market
hours, no market-data permission, or another IBKR login taking the data (error
165/10197: sign out of the phone app or laptop, or give it a second username). A silent feed would look exactly like a day
with no crosses. With `OWNER_USER_ID` set, problems during market hours ping you.

**It heals itself.** IBKR sometimes cancels the bar stream while the Gateway
connection stays up (error 10182, or 1101 "data lost"), for instance overnight
or when another login takes the market data. The bot treats that, and any 60s
without a bar update in market hours, as a dead subscription: it drops the
connection and resubscribes every 30s until bars flow again. Staleness counts
from 09:30, so the quiet pre-market is not a false alarm.

## Setup

Runs next to IB Gateway, the same as options-scanner. It only reads bars.

```bash
python3.11 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp .env.example .env      # SIGNALS_WEBHOOK_URL, CRITICAL_WEBHOOK_URL, optional OWNER_USER_ID
```

- **Client id 13.** IDs already in use: warrior_bot 11, options-scanner 12, its scripts 111/161, the probe 19.
  Config refuses the taken ones.
- **Market data.** SPY bars need a **US stock** real-time subscription. The OPRA
  subscription covers options only. Without it IBKR returns error 354 or 162,
  and the bot posts a "No market data" card.

## Run

```bash
.venv/bin/python -m ema_vwap.main --check              # config, Gateway, bars, webhook (posts nothing)
.venv/bin/python -m ema_vwap.main --replay 2026-12-09  # that day's crosses, judged on bar closes
.venv/bin/python -m ema_vwap.main --replay 2026-12-09 --bars   # ...plus EMA/VWAP on every bar
.venv/bin/python -m ema_vwap.main --evaluate --days 20  # score recent alerts as 0DTE scalps
.venv/bin/python -m ema_vwap.main --no-post            # live, print instead of posting
.venv/bin/python -m ema_vwap.main                      # live, post to Discord
```

**Replay** is the way to check the math against TradingView. History has no
intrabar data, so replay marks crosses on bar closes, the way TradingView's
`ta.crossover`/`ta.crossunder` do. Live close mode judges the same way, so the
day's alerts should match `--replay` for that day.

**Evaluate** scores the bar-close alerts of the last N trading days as 0DTE
scalps. For each alert, entry is the signal bar's close. It prints the SPY move
in the alert's direction 6 and 15 minutes later (2 and 5 bars; 3-min bars can't
give exactly 5), and the best and worst move within 15 minutes, then a summary:
alerts per day, % right, average move. Windows stop at the session close. It is
read-only; while the live bot holds client 13, run it with a `--config` that
sets another free client id.

## Tests

```bash
.venv/bin/python -m pytest -q
```

Offline. Covered:
- the EMA seed and recursion
- VWAP volume-weighting and the daily reset
- the cross detector: no fire at startup, ties, both directions, whipsaw, the throttle
- a known price path with its crosses worked out by hand
- config validation and the card

## Layout

```
ema_vwap/
  indicators.py   PURE  ohlc4, EMA, session VWAP
  signals.py      PURE  readings, CrossDetector, crosses_at_close (replay)
  feed.py         IBKR bars: history + keepUpToDate forming bar
  notifier.py     Discord cards
  webhook.py      copied from options-scanner
  market_hours.py copied from options-scanner
  config.py       config.yaml + .env
  main.py         live loop, --check, --replay
```

Not financial advice.
