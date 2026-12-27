# Meridian Favorite Harvest

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/ruri08219/meridian-favorite-harvest/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/ruri08219/meridian-favorite-harvest/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Entry for the make.fun bounty
[predicted-predictions-week-01](https://make.fun/bounty/predicted-predictions-week-01?ref=e2sxs7f4):
a live prediction-market algorithmic trading strategy racing on
predicted.gg's paper markets across the seven-day window
(26 Dec 2026 23:47 UTC to 2 Jan 2027 23:47 UTC), scored by annualized
MPPM at gamma = 10 over daily splits.

## Strategy

Favorite harvest, fully rules-based. MPPM(gamma = 10) punishes variance
hard, so the bot trades for a smooth equity curve: many small clips on
heavy favorites, strict caps, and mechanical exits.

- **Universe:** open binary prediction contracts on predicted.gg
  (`<MARKET>_YES.POLYMARKET` / `<MARKET>_NO.POLYMARKET`). predicted.gg
  serves no quote endpoints, so prices come from Polymarket's public
  gamma API (`outcomePrices`, `endDate`, `liquidity`), matched to
  contracts by exact question text; exits read predicted.gg's own
  position marks.
- **Entries:** buy whichever side is the favorite at 0.88–0.97,
  preferring contracts resolving within 72 hours, liquidity at least
  $15k. One position per event, never both sides, never averaging in.
- **Sizing:** 0.4% of equity per position, at most 20 positions, gross
  exposure at most 8% of equity, at most 4 new entries per 5-minute
  cycle. Every opening order is far below the 25%-of-equity cap.
- **Exits:** sell at a mark of 0.995 or better (harvest), cut at
  entry − 0.15, and flatten anything still worth more than 0.02 two
  hours before the deadline; the rest settles at resolution or mark.
- **Risk:** a −1.5% UTC-day equity drop halts new entries for the day
  (exits keep running).
- **Participation:** if fills lag the 10-fill gate on 30 Dec, the band
  widens to 0.80–0.97 at 0.3% clips until 14 fills are recorded.
- **Execution:** market orders (the venue accepts them for prediction
  contracts) with a limit-through fallback, volume-cap clips halved and
  retried, and every race order tagged `mf1.<commit8>.<n>`.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` byte-identical (stdlib only).
- `bot.py` — the live strategy (stdlib only). It places no order until
  armed via its race config with the submitted commit's first 8 hex
  characters; unarmed it only monitors and logs.
- `PREDICTED.json` — bind receipt tying the predicted.gg agent
  `meridian-favorite-harvest` to this entry.

## License

MIT — see `LICENSE`.
