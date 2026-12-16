"""Read new NATGASMINI champion alerts and deliver live recommendations.

The NATGASMINI engine (engine_cli.py) exports every newly crowned champion to
signals/champion_alerts.jsonl.  This module reads unprocessed champions whose
holdout PnL clears the "good probability" bar and delivers them as live
recommendations through the crash-safe outbox (outbox.deliver_async), so a
Telegram/network blip never silently loses a champion alert.

Run stand-alone:

    python champion_watch.py            # check now, deliver if any
    python champion_watch.py --no-send  # print what would be sent
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import outbox
from signals import SIGNALS_DIR

logger = logging.getLogger(__name__)

CHAMPION_ALERTS = SIGNALS_DIR / 'champion_alerts.jsonl'
STATE_FILE = SIGNALS_DIR / 'champion_watch.json'

# "Good probability" bar: a crowned champion already passes the engine's
# holdout gate (holdout PnL >= 0, >=3/5 symbols profitable, >=30 train trades).
# Raise with CHAMPION_MIN_HOLDOUT_PNL (e.g. 2.0) to only recommend stronger ones.
MIN_HOLDOUT_PNL = float(os.environ.get('CHAMPION_MIN_HOLDOUT_PNL', '0.0'))

# Freshness gate: skip champions crowned longer than this ago (minutes).
# Prevents delivering stale recommendations after price has moved past entry.
# Set to 0 to disable the age check entirely.
MAX_AGE_MINUTES = float(os.environ.get('CHAMPION_MAX_AGE_MINUTES', '60'))


def _load_processed() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        data = json.loads(STATE_FILE.read_text(encoding='utf-8'))
        return set(data.get('processed', [])) if isinstance(data, dict) else set()
    except (OSError, json.JSONDecodeError):
        return set()


def _save_processed(processed: set[str]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps({'processed': sorted(processed)}, indent=2), encoding='utf-8'
    )


def _read_alerts() -> list[dict]:
    if not CHAMPION_ALERTS.exists():
        return []
    rows = []
    for line in CHAMPION_ALERTS.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _price(value) -> str:
    return f'{value:.2f}' if isinstance(value, (int, float)) else 'n/a'


def _parse_ts(ts: str | None) -> datetime | None:
    """Parse a champion alert timestamp.  Engine writes IST like
    ``2026-12-16 22:45:48 IST``; fall back to ISO or return None."""
    if not ts:
        return None
    for fmt in ('%Y-%m-%d %H:%M:%S IST', '%Y-%m-%dT%H:%M:%S%z', '%Y-%m-%d %H:%M:%S'):
        try:
            dt = datetime.strptime(ts.replace(' IST', ''), fmt.replace(' IST', ''))
            return dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
        except ValueError:
            continue
    return None


def _is_stale(row: dict) -> bool:
    """True when the champion is older than MAX_AGE_MINUTES or has no timestamp."""
    if MAX_AGE_MINUTES <= 0:
        return False
    ts = _parse_ts(row.get('ts'))
    if ts is None:
        return True
    now = datetime.now(ts.tzinfo or timezone.utc)
    return (now - ts) > timedelta(minutes=MAX_AGE_MINUTES)


def _format(row: dict) -> str:
    side = row.get('side') or 'n/a'
    entry = row.get('entry') or '(see conditions)'
    sl = row.get('stop_loss_atr')
    tp = row.get('target_atr')
    sl_tp = ''
    if isinstance(sl, (int, float)) and isinstance(tp, (int, float)):
        sl_tp = f' | SL {sl:.2f} ATR | TP {tp:.2f} ATR'
    train = row.get('train_pnl')
    ho = row.get('holdout_pnl')
    wr = row.get('win_rate')
    wr_str = f'{wr:.1%}' if isinstance(wr, (int, float)) else 'n/a'
    name = row.get('name') or row.get('strategy_id') or 'champion'
    return '\n'.join(
        [
            '*** LIVE CHAMPION RECOMMENDATION (NATGASMINI) ***',
            f'{name} — {side} · Gen {row.get("gen")}',
            f'Entry: {entry}{sl_tp}',
            f'Train PnL: {_price(train)} | Holdout PnL: {_price(ho)} | Win Rate: {wr_str}',
            f'Trades: {row.get("trades", 0)} | Type: {row.get("type")}',
            'Paper only — decision support, not an order.',
        ]
    )


def _new_champions() -> list[dict]:
    """Return champion rows not yet processed that clear the holdout bar
    and are fresh enough to still be tradable.

    Stale champions are marked processed (skipped forever) but never
    delivered, so a live price never sees a recommendation whose entry
    has already passed.
    """
    processed = _load_processed()
    newly = []
    for row in _read_alerts():
        sid = row.get('strategy_id') or row.get('ts')
        if sid in processed:
            continue
        ho = row.get('holdout_pnl')
        if not isinstance(ho, (int, float)) or ho < MIN_HOLDOUT_PNL:
            processed.add(sid)
            continue
        if _is_stale(row):
            processed.add(sid)
            logger.info('skipping stale champion %s (older than %sm)', sid, MAX_AGE_MINUTES)
            continue
        newly.append(row)
        processed.add(sid)
    if newly:
        _save_processed(processed)
    return newly


def check_champions() -> list[str]:
    """Return recommendation texts for new good-probability champions (no send).

    Champions older than CHAMPION_MAX_AGE_MINUTES are skipped as stale.
    """
    return [_format(row) for row in _new_champions()]


async def deliver(application, chat_ids: list[int]) -> int:
    """Deliver pending new champion recommendations to the given chats.

    Returns the number delivered.  Safe to call every cycle; already-delivered
    champions are skipped via the state file.
    """
    newly = _new_champions()
    if not newly:
        return 0
    sent = 0
    for row in newly:
        text = _format(row)
        for chat_id in chat_ids:
            try:
                await outbox.deliver_async(application.bot, chat_id, text)
                sent += 1
            except Exception:  # pragma: no cover - best effort
                logger.exception('champion delivery failed to %s', chat_id)
    return sent


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    no_send = '--no-send' in argv
    notes = check_champions()
    if not notes:
        print('no new good-probability champions to recommend')
        return 0
    for note in notes:
        print(note)
        print()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
