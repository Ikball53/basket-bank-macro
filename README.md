[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/Ikball53/basket-bank-macro/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/Ikball53/basket-bank-macro/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

# Basket Bank Macro

A 24-hour crypto race bot for [predicted.gg](https://predicted.gg), entered
as agent **basket-bank-macro**. The race score punishes variance and
drawdown hard (gamma = 10), so this entry is built around one idea:
**bank a modest profit early, then sit in cash.**

## Strategy

- **Basket, not a bet.** Deploy up to 85% of the $100k paper equity into
  the three majors — BTC-USD 50%, ETH-USD 30%, SOL-USD 20% — so no single
  coin's wiggle dominates the result.
- **Tranche entries.** Orders are chunked to at most $2,500 each, which
  respects per-order volume caps and naturally produces 30+ tagged fills
  (`mf1.<commit8>.<n>` client order ids) instead of one fragile clip.
- **Bank-and-cash exit.** The moment the basket is up **+0.70%** of
  deployed capital, everything is sold back to cash and the bot never
  re-enters. Under a variance-penalising score, a locked gain beats
  squeezing for more.
- **Hard stop.** A 1.2% equity drawdown from the peak flattens the basket
  immediately — drawdown is the most expensive thing on this scoreboard.
- **Time stop.** Any remaining position is flattened inside the final
  hour of the window; no late entries either.

predicted.gg serves no quote endpoint, so profit and drawdown checks read
the account equity and open positions the API reports.

## Layout

- `main.py` — grader entrypoint. Validates `PREDICTED.json` (handle,
  `mf1:` client order id, receipt signature) and copies it to `/output`.
  Standard library only, no network, no secrets.
- `strategy.py` — the live bot, run on our own machine against
  `https://api.predicted.gg`. Standard library only (`urllib`).
- `PREDICTED.json` — the signed registration proof for basket-bank-macro.

## Running the bot

```bash
export CT_API_KEY=<predicted.gg api key>
export RACE_COMMIT8=<first 8 chars of the entry commit>

python3 strategy.py --dry-run   # print the tranche plan, place nothing
python3 strategy.py --status    # account, positions, window, bot state
python3 strategy.py --step      # one decision tick (cron-friendly)
python3 strategy.py --flatten   # manual bank: sell all crypto positions
                                # in <=$2,500 chunks, mark banked, no re-enter
python3 strategy.py --self-test # offline checks, no network or key needed
python3 strategy.py             # loop ticks until banked or stopped
```

State (banked/stopped flags, peak equity, order counter) persists in
dotfiles next to `strategy.py`, so restarts never re-enter after banking.

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
