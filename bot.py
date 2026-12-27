"""Meridian Favorite Harvest — live bot for predicted-predictions-week-01.

Strategy (favorite harvest, shaped for MPPM gamma=10):
  Buy binary prediction contracts (YES or NO, whichever side is the
  favorite) priced 0.88-0.97 on Polymarket-venue markets listed by
  predicted.gg, preferring resolution within 72 hours. Each position is
  0.4% of equity, at most 20 positions, gross exposure at most 8% of
  equity, one position per event, never averaging into a held contract.
  Exit at >= 0.995 (harvest), at entry - 0.15 (cut), or flatten anything
  still worth > 0.02 two hours before the race deadline. A -1.5% UTC-day
  equity drop halts new entries (exits keep running). If fills lag the
  10-fill gate late in the week, the band widens to 0.80-0.97 at 0.3%
  clips until participation is safe.

Market data: predicted.gg serves no quote endpoints ("each bot supplies
its own market data"), so prices come from Polymarket's public gamma API
(outcomePrices / endDate / liquidity), matched to predicted.gg contracts
by exact question text. Exits read predicted.gg's own position marks.

Env:
  CT_API_KEY     predicted.gg agent API key (required)
  RACE_CONFIG    path to race-config.json {"commit8": "...", "armed": bool}
  BOT_STATE_DIR  directory for state + log (default: alongside this file)
  BOT_ONCE       "1" runs a single cycle then exits (dry-run / checks)

No race order is placed until the config is armed with the submitted
commit's first 8 hex chars; every order carries client_order_id
mf1.<commit8>.<n> with a persistent counter. Stdlib only.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
GAMMA = "https://gamma-api.polymarket.com"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

DEADLINE = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc)
FLATTEN_FROM = DEADLINE - timedelta(hours=2)
PARTICIPATION_FROM = datetime(2026, 12, 30, 0, 0, tzinfo=timezone.utc)

BAND_LO, BAND_HI = 0.88, 0.97
BAND_LO_WIDE = 0.80
CLIP_FRAC, CLIP_FRAC_WIDE = 0.004, 0.003
MAX_POSITIONS = 20
GROSS_CAP_FRAC = 0.08
MAX_NEW_PER_CYCLE = 4
MIN_LIQUIDITY = 15000.0
TAKE_PROFIT_MARK = 0.995
CUT_DROP = 0.15
DAILY_HALT_DROP = 0.015
CYCLE_SECONDS = 300


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} {msg}", flush=True)


class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:240]}")
        self.status = status
        self.body = body


def _curl_json(method: str, url: str, key: str,
               payload: dict | None) -> tuple[int, Any]:
    """predicted.gg transport via curl: some proxies truncate large
    chunked responses to urllib (observed on /v1/instruments) while
    curl reads them cleanly. The bearer key goes through a pipe fd
    config, never argv. Raises ApiError on HTTP >= 400."""
    read_fd, write_fd = os.pipe()
    config = (f'header = "Authorization: Bearer {key}"\n'
              'header = "Accept: application/json"\n'
              f'header = "User-Agent: {UA}"\n')
    if payload is not None:
        config += 'header = "Content-Type: application/json"\n'
    os.write(write_fd, config.encode())
    os.close(write_fd)
    args = ["curl", "-sS", "-m", "30", "-K", f"/dev/fd/{read_fd}",
            "-X", method, "-w", "\n%{http_code}"]
    stdin = None
    if payload is not None:
        args += ["--data-binary", "@-"]
        stdin = json.dumps(payload).encode()
    args.append(url)
    try:
        proc = subprocess.run(args, input=stdin, capture_output=True,
                              timeout=40, pass_fds=(read_fd,))
    finally:
        os.close(read_fd)
    if proc.returncode != 0:
        raise RuntimeError(f"curl rc={proc.returncode}: "
                           f"{proc.stderr.decode(errors='replace')[:160]}")
    body, _, code = proc.stdout.rpartition(b"\n")
    status = int(code or 0)
    text = body.decode(errors="replace")
    if status >= 400:
        raise ApiError(status, text)
    return status, json.loads(text) if text else {}


def http_json(method: str, url: str, key: str | None = None,
              payload: dict | None = None, retries: int = 5) -> tuple[int, Any]:
    """JSON HTTP with retry on connection drops and 429/503 backoff.
    predicted.gg calls prefer the curl transport when available.
    POSTs are only retried by callers that pass an idempotent body."""
    if key and url.startswith(API) and shutil.which("curl"):
        last = None
        for attempt in range(retries):
            try:
                return _curl_json(method, url, key, payload)
            except ApiError as exc:
                if exc.status in (429, 503) and attempt < retries - 1:
                    wait = min(60, 5 * (2 ** attempt))
                    log(f"backoff {exc.status} on {method} {url.split('?')[0]}: sleep {wait}s")
                    time.sleep(wait)
                    continue
                raise
            except Exception as exc:
                last = RuntimeError(f"{method} {url.split('?')[0]}: {exc}")
                if attempt < retries - 1:
                    time.sleep(2 * (attempt + 1))
        raise last if last else RuntimeError("http_json failed")
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": UA}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = f"Bearer {key}"
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode()
                return resp.status, json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")
            if exc.code in (429, 503) and attempt < retries - 1:
                wait = min(60, 5 * (2 ** attempt))
                log(f"backoff {exc.code} on {method} {url.split('?')[0]}: sleep {wait}s")
                time.sleep(wait)
                continue
            raise ApiError(exc.code, body) from None
        except Exception as exc:  # IncompleteRead, RemoteDisconnected, timeouts
            last = RuntimeError(f"{method} {url.split('?')[0]}: {exc}")
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise last if last else RuntimeError("http_json failed")


def parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def norm_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def slug_guess(symbol: str) -> str:
    base = re.sub(r"_(YES|NO)$", "", symbol.rsplit(".", 1)[0])
    return base.lower().replace("_", "-")


class Bot:
    def __init__(self) -> None:
        self.key = os.environ["CT_API_KEY"]
        self.config_path = Path(os.environ.get("RACE_CONFIG", "race-config.json"))
        state_dir = Path(os.environ.get("BOT_STATE_DIR", Path(__file__).resolve().parent))
        state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = state_dir / "bot-state.json"
        self.state = self._load_state()
        self.instruments: list[dict] = []
        self.instruments_at = 0.0

    # -- state ---------------------------------------------------------
    def _load_state(self) -> dict:
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"counter": 0, "entries": {}, "slug_cache": {},
                "day": None, "day_start_equity": None}

    def _save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def config(self) -> dict:
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    # -- predicted.gg reads ---------------------------------------------
    def account_equity(self) -> float:
        _, doc = http_json("GET", f"{API}/v1/account", key=self.key)
        return float(doc.get("equity") or 0)

    def positions(self) -> dict[str, dict]:
        _, doc = http_json("GET", f"{API}/v1/positions", key=self.key)
        items = doc.get("items") or [] if isinstance(doc, dict) else doc
        out = {}
        for p in items or []:
            if (isinstance(p, dict) and p.get("asset_class") == "prediction"
                    and float(p.get("qty") or 0) > 0):
                out[p["symbol"]] = p
        return out

    def fills_count(self) -> int:
        _, doc = http_json("GET", f"{API}/v1/fills?limit=500", key=self.key)
        items = doc.get("items") or [] if isinstance(doc, dict) else doc
        return sum(1 for f in items or []
                   if isinstance(f, dict) and f.get("asset_class") == "prediction")

    def refresh_instruments(self) -> None:
        if self.instruments and time.time() - self.instruments_at < 1800:
            return
        items: list[dict] = []
        cursor = None
        for _ in range(10):
            url = f"{API}/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
            if cursor:
                url += "&cursor=" + urllib.parse.quote(cursor)
            _, doc = http_json("GET", url, key=self.key, retries=5)
            items.extend(doc.get("items") or [])
            if not doc.get("has_more"):
                break
            cursor = doc.get("next_cursor")
        self.instruments = [i for i in items
                            if i.get("venue") == "POLYMARKET" and i.get("tradable")
                            and not i.get("close_only")]
        self.instruments_at = time.time()

    # -- Polymarket gamma matching ---------------------------------------
    def gamma_markets(self, slugs: list[str]) -> dict[str, dict]:
        found: dict[str, dict] = {}
        for i in range(0, len(slugs), 40):
            query = "&".join("slug=" + urllib.parse.quote(s) for s in slugs[i:i + 40])
            try:
                _, doc = http_json("GET", f"{GAMMA}/markets?{query}")
            except Exception as exc:
                log(f"gamma batch failed: {exc}")
                continue
            for m in doc if isinstance(doc, list) else []:
                if isinstance(m, dict) and m.get("slug"):
                    found[m["slug"]] = m
        return found

    def resolve_slug(self, name: str) -> str:
        """Find the gamma slug whose market question matches exactly."""
        query = urllib.parse.quote(name)
        try:
            _, doc = http_json(
                "GET", f"{GAMMA}/public-search?q={query}&limit_per_type=5")
        except Exception as exc:
            log(f"gamma search failed for {name!r}: {exc}")
            return ""
        target = norm_text(name)
        for event in doc.get("events", []) if isinstance(doc, dict) else []:
            for m in event.get("markets", []) or []:
                if norm_text(str(m.get("question", ""))) == target:
                    return str(m.get("slug", ""))
        return ""

    def priced_contracts(self) -> list[dict]:
        """Open contracts joined to gamma prices by exact question match."""
        events: dict[str, dict] = {}
        for inst in self.instruments:
            ev = events.setdefault(inst.get("event_id") or inst["symbol"],
                                   {"name": inst.get("name", ""), "legs": []})
            ev["legs"].append(inst)

        cache: dict = self.state.setdefault("slug_cache", {})
        slug_by_event: dict[str, str] = {}
        for event_id, ev in events.items():
            slug = cache.get(event_id)
            if slug is None:
                slug = slug_guess(ev["legs"][0]["symbol"])
            if slug:
                slug_by_event[event_id] = slug

        markets = self.gamma_markets(sorted(set(slug_by_event.values())))
        priced: list[dict] = []
        unresolved: list[tuple[str, dict]] = []
        for event_id, ev in events.items():
            market = markets.get(slug_by_event.get(event_id, ""))
            if market is None or norm_text(str(market.get("question", ""))) != norm_text(ev["name"]):
                if cache.get(event_id) is None:
                    unresolved.append((event_id, ev))
                continue
            cache[event_id] = market["slug"]
            priced.extend(self._legs_with_price(ev, market))

        # Resolve a few hashed-symbol markets per cycle via search; the
        # cache makes this a one-time cost per event.
        resolved = 0
        for event_id, ev in unresolved:
            if resolved >= 12:
                break
            slug = self.resolve_slug(ev["name"])
            cache[event_id] = slug
            resolved += 1
            if slug:
                market = self.gamma_markets([slug]).get(slug)
                if market and norm_text(str(market.get("question", ""))) == norm_text(ev["name"]):
                    priced.extend(self._legs_with_price(ev, market))
        if unresolved:
            self._save_state()
        return priced

    @staticmethod
    def _legs_with_price(ev: dict, market: dict) -> list[dict]:
        try:
            outcomes = [str(o).lower() for o in json.loads(market.get("outcomes") or "[]")]
            prices = [float(p) for p in json.loads(market.get("outcomePrices") or "[]")]
        except (ValueError, TypeError):
            return []
        if outcomes != ["yes", "no"] or len(prices) != 2:
            return []
        if market.get("closed") or not market.get("acceptingOrders", True):
            return []
        end = parse_ts(market.get("endDate"))
        try:
            liquidity = float(market.get("liquidity") or 0)
        except (TypeError, ValueError):
            liquidity = 0.0
        out = []
        for leg in ev["legs"]:
            side = str(leg.get("outcome_side", "")).lower()
            if side not in ("yes", "no"):
                continue
            out.append({
                "symbol": leg["symbol"], "event_id": leg.get("event_id"),
                "name": ev["name"], "side": side,
                "price": prices[0] if side == "yes" else prices[1],
                "end": end, "liquidity": liquidity,
                "min_qty": float(leg.get("min_qty") or 5),
            })
        return out

    # -- orders -----------------------------------------------------------
    def next_tag(self, commit8: str) -> str:
        self.state["counter"] = int(self.state.get("counter", 0)) + 1
        self._save_state()
        return f"mf1.{commit8}.{self.state['counter']}"

    def place(self, commit8: str, symbol: str, side: str, qty: float,
              ref_price: float) -> dict | None:
        """Market order first (venue accepts them for prediction); on a
        type/tif rejection fall back to a limit through the reference
        price; halve the clip on volume-cap rejections (max 3 halvings)."""
        clip = qty
        for attempt in range(4):
            body = {
                "client_order_id": self.next_tag(commit8),
                "symbol": symbol, "asset_class": "prediction",
                "side": side, "type": "market",
                "qty": f"{clip:.2f}".rstrip("0").rstrip("."),
                "time_in_force": "gtc",
            }
            try:
                status, doc = http_json("POST", f"{API}/v1/orders",
                                        key=self.key, payload=body, retries=2)
                order = doc.get("order", {}) if isinstance(doc, dict) else {}
                log(f"order {body['client_order_id']} {side} {symbol} qty={body['qty']} "
                    f"-> HTTP {status} {order.get('status')} id={order.get('id')} "
                    f"filled={order.get('filled_qty')} avg={order.get('avg_fill_price')}")
                return order
            except ApiError as exc:
                msg = exc.body.lower()
                if "volume" in msg or "cap" in msg or exc.status == 422 and "qty" in msg:
                    if attempt < 3 and clip / 2 >= 5:
                        clip = math.floor(clip / 2)
                        log(f"clip rejected {side} {symbol}: {exc}; halving to {clip}")
                        continue
                if side == "buy":
                    limit = min(0.985, round(ref_price + 0.01, 3))
                else:
                    limit = max(0.001, round(ref_price - 0.01, 3))
                body.update({"type": "limit", "limit_price": f"{limit:.3f}",
                             "client_order_id": self.next_tag(commit8)})
                try:
                    status, doc = http_json("POST", f"{API}/v1/orders",
                                            key=self.key, payload=body, retries=2)
                    order = doc.get("order", {}) if isinstance(doc, dict) else {}
                    log(f"limit fallback {body['client_order_id']} {side} {symbol} "
                        f"@{limit} -> HTTP {status} {order.get('status')} id={order.get('id')}")
                    return order
                except Exception as exc2:
                    log(f"order FAILED {side} {symbol}: {exc} / fallback: {exc2}")
                    return None
            except Exception as exc:
                log(f"order FAILED {side} {symbol}: {exc}")
                return None
        return None

    # -- cycle -------------------------------------------------------------
    def cycle(self) -> None:
        cfg = self.config()
        commit8 = str(cfg.get("commit8", "")).strip()
        armed = bool(cfg.get("armed")) and len(commit8) == 8
        now = datetime.now(timezone.utc)

        equity = self.account_equity()
        positions = self.positions()
        fills = self.fills_count()
        self.refresh_instruments()
        priced = self.priced_contracts()

        # UTC-day halt bookkeeping
        day = now.strftime("%Y-%m-%d")
        if self.state.get("day") != day:
            self.state["day"] = day
            self.state["day_start_equity"] = equity
            self._save_state()
        day_start = float(self.state.get("day_start_equity") or equity)
        halted = equity < day_start * (1 - DAILY_HALT_DROP)

        # Participation sleeve: if fills lag on 30 Dec, widen the band
        # and latch it wide until fills reach 14 (gate is 10).
        if now >= PARTICIPATION_FROM and fills < 12:
            self.state["wide_latched"] = True
        if fills >= 14:
            self.state["wide_latched"] = False
        wide = bool(self.state.get("wide_latched"))
        band_lo = BAND_LO_WIDE if wide else BAND_LO
        clip_frac = CLIP_FRAC_WIDE if wide else CLIP_FRAC

        favorites = [c for c in priced
                     if band_lo <= c["price"] <= BAND_HI
                     and c["liquidity"] >= MIN_LIQUIDITY
                     and (c["end"] is None or c["end"] > now + timedelta(hours=1))]
        favorites.sort(key=lambda c: (
            0 if (c["end"] and c["end"] <= now + timedelta(hours=72)) else 1,
            -c["price"]))
        top = ", ".join(f"{c['symbol']}@{c['price']:.3f}" for c in favorites[:5])

        if not armed:
            log(f"monitor only (armed={armed} commit8='{commit8}') equity={equity:.2f} "
                f"positions={len(positions)} fills={fills} "
                f"instruments={len(self.instruments)} priced={len(priced)} "
                f"favorites={len(favorites)} [{top}] halted={halted}")
            return

        # Exits first, on predicted.gg's own marks. Refine stored entry
        # prices from the venue's avg_cost (the gamma estimate recorded
        # at order time can differ from the actual fill), and prune
        # entries whose contracts resolved or were closed elsewhere.
        entries: dict = self.state.setdefault("entries", {})
        for symbol, pos in positions.items():
            avg_cost = pos.get("avg_cost")
            if symbol in entries and avg_cost:
                entries[symbol]["entry"] = float(avg_cost)
        for symbol in list(entries):
            if symbol not in positions:
                entries.pop(symbol, None)
        self._save_state()
        for symbol, pos in list(positions.items()):
            qty = float(pos.get("qty") or 0)
            mark = float(pos.get("mark_price") or 0)
            entry = float(entries.get(symbol, {}).get("entry")
                          or pos.get("avg_cost") or mark)
            reason = None
            if mark >= TAKE_PROFIT_MARK:
                reason = "harvest"
            elif mark <= entry - CUT_DROP:
                reason = "cut"
            elif now >= FLATTEN_FROM and mark > 0.02:
                reason = "flatten"
            if reason:
                log(f"exit {reason} {symbol} qty={qty} mark={mark:.3f} entry={entry:.3f}")
                if self.place(commit8, symbol, "sell", qty, mark):
                    entries.pop(symbol, None)
                    self._save_state()
                    positions.pop(symbol, None)

        if halted:
            log(f"daily halt: equity={equity:.2f} day_start={day_start:.2f}; no new entries")
            return
        if now >= FLATTEN_FROM:
            log(f"flatten window: equity={equity:.2f} positions={len(positions)} fills={fills}")
            return

        held_events = {p.get("event_id") for p in positions.values()}
        pending: dict = self.state.setdefault("pending", {})
        for sym, ts in list(pending.items()):
            placed = parse_ts(ts)
            if sym in positions or placed is None or now - placed > timedelta(hours=1):
                pending.pop(sym, None)
        gross = sum(float(p.get("market_value") or 0) for p in positions.values())
        opened = 0
        for cand in favorites:
            if opened >= MAX_NEW_PER_CYCLE or len(positions) >= MAX_POSITIONS:
                break
            if (cand["symbol"] in positions or cand["symbol"] in pending
                    or cand["event_id"] in held_events):
                continue
            notional = equity * clip_frac
            if gross + notional > equity * GROSS_CAP_FRAC:
                break
            qty = math.floor(notional / cand["price"])
            if qty < max(5, cand["min_qty"]):
                continue
            log(f"entry {cand['symbol']} price={cand['price']:.3f} qty={qty} "
                f"end={cand['end']} liq={cand['liquidity']:.0f} fills={fills}")
            order = self.place(commit8, cand["symbol"], "buy", qty, cand["price"])
            if order is None:
                continue
            if float(order.get("filled_qty") or 0) <= 0:
                # Resting limit fallback: not a position yet. Park the
                # symbol for an hour so cycles do not stack duplicates.
                pending[cand["symbol"]] = now.isoformat()
                held_events.add(cand["event_id"])
                self._save_state()
                log(f"pending (unfilled) {cand['symbol']}; parked 1h")
                continue
            avg = order.get("avg_fill_price")
            entries[cand["symbol"]] = {
                "entry": float(avg) if avg else cand["price"],
                "event_id": cand["event_id"], "ts": now.isoformat(),
            }
            self._save_state()
            held_events.add(cand["event_id"])
            positions[cand["symbol"]] = {"qty": qty, "event_id": cand["event_id"]}
            gross += notional
            opened += 1

        log(f"cycle done equity={equity:.2f} positions={len(positions)} fills={fills} "
            f"instruments={len(self.instruments)} priced={len(priced)} "
            f"favorites={len(favorites)} opened={opened} halted={halted} band_lo={band_lo}")

    def run(self) -> int:
        once = os.environ.get("BOT_ONCE") == "1"
        while True:
            try:
                self.cycle()
            except Exception as exc:
                log(f"cycle error: {type(exc).__name__}: {exc}")
            if once:
                return 0
            time.sleep(CYCLE_SECONDS)


if __name__ == "__main__":
    raise SystemExit(Bot().run())
