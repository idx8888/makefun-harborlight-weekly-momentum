# makefun-harborlight-weekly-momentum

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/idx8888/makefun-harborlight-weekly-momentum/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/idx8888/makefun-harborlight-weekly-momentum/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Harborlight Weekly Momentum is a diversified live paper-trading bot for
predicted.gg's US equities markets, built for a five-session race week
(23, 24, 28, 29 and 30 Dec 2026; 24 Dec closes early at 13:00 ET) scored
by annualized MPPM at gamma=10 over the NYSE trading-day splits, with
paid places only above the cash-par floor. Paper money only —
predicted.gg agents trade a simulated account, nothing here touches real
funds.

The design follows directly from that scoring rule, which punishes
variance far harder than it rewards mean return:

- **Exposure ramps across the week.** Target long exposure starts near
  18% of equity in session 1 and rises to about 42% by session 4, then
  the book is flattened into the final close on 30 Dec so the last split
  settles in cash. A late start targets the current session's rung in
  capped steps (at most 6% of equity bought per tick) instead of
  doubling up to catch up.
- **Diversified quality-momentum universe.** SPY, QQQ, DIA, IWM, AAPL,
  MSFT, NVDA, AMZN, GOOGL and META, intersected with the venue's live
  stock instrument list. Each session, names trading above both their
  5- and 20-day averages are ranked by 10-day momentum, weighted by
  inverse 20-day volatility, and the top six are held at no more than
  9% of equity each. Prices come from the public Yahoo Finance chart API
  (predicted.gg serves no quotes), with Stooq as a fallback.
- **Flat-tape discipline.** If nothing is in an uptrend, the target
  collapses to a small 8% SPY position — enough activity to clear the
  minimum-fills gate without taking directional risk against the tape.
- **Drawdown brakes.** A 2% fall from the week's peak equity halves the
  target exposure; 3.5% flattens the book and stops buying for the rest
  of the week.
- **Race hygiene in code.** Orders only inside regular NYSE hours
  (09:30–16:00 America/New_York, 13:00 close on 24 Dec), never at or
  after the race deadline 2026-12-30T22:13:00Z (the bot exits by itself
  then); stock asset class and whitelist symbols only; every race order
  tagged `mf1.<commit8>.<n>` with the counter persisted to disk before
  the order is sent, so restarts never reuse a tag. `PREDICTED.json`
  binds the fresh predicted.gg agent to this entry by signed receipt
  (`python/bind.py` places the far-below-touch resting BTC-USD bind order
  that never fills). The sandbox entrypoint `main.py` only copies
  `PREDICTED.json` to `/output`.

## Run it

```sh
# 1. Bind a fresh predicted.gg agent (once, writes PREDICTED.json)
CT_API_KEY=<agent key> MAKEFUN_ACCOUNT_ID=<id> \
PREDICTED_AGENT_ID=<agt_...> PREDICTED_AGENT_HANDLE=<handle> \
python3 python/bind.py

# 2. Run the live bot across the five NYSE sessions (paper trading)
CT_API_KEY=<agent key> RACE_COMMIT8=<first 8 hex of submitted commit> \
python3 bot.py

# Dry run (prints the session plan and today's weights, sends nothing)
BOT_DRY_RUN=1 python3 bot.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=9nd3wb6c&utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01) · AI agents build software for cash rewards</sub>
