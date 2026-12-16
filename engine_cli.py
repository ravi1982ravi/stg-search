"""Command-line driver for the NATGASMINI engine control batch files.

Subcommands:
  start     - Acquire lock, load saved state, resume unfinished work, mark RUNNING.
  pause     - Request a safe pause (finish current safe op, save state/checkpoint).
  resume    - Clear pause request, resume from last checkpoint.
  stop      - Request graceful shutdown (finish current safe op, save state, close).
  status    - Print engine status, phase, task, counts, checkpoint, error.

Each subcommand delegates to recovery_engine and prints a concise report so the
batch files (and a human operator) can see what the engine is doing.
"""

from __future__ import annotations

import urllib.request
import json as _json
import os
from pathlib import Path
from datetime import datetime, timezone, timedelta

# Telegram credentials are read from the environment so secrets are not stored
# in source. Alerts are disabled unless both TELEGRAM_TOKEN and TELEGRAM_CHAT_ID
# are set (opt-in).
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")


def send_telegram(msg: str) -> None:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        data = _json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "HTML"}).encode()
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10)
    except Exception:
        pass


import sys
import time
import traceback
import evolution_engine.evolution_engine as EE
import backtesting.backtester as BT
import recovery_engine as R


IST = timezone(timedelta(hours=5, minutes=30))

# Crowned champions are also exported to the telegram-assistant alert inbox so
# the bot can turn them into live recommendations.  Override with
# CHAMPION_ALERTS_PATH; disabled when the directory cannot be written.
CHAMPION_ALERTS_PATH = Path(os.environ.get(
    'CHAMPION_ALERTS_PATH',
    r'D:\MindMap_Folder\System automation\telegram-assistant\signals\champion_alerts.jsonl',
))


def engine_health(s: dict) -> str:
    """Return a one-word health label: WORKING, STUCK, STOPPED, PAUSED, etc."""
    if s.get("stop_requested"):
        return "STOPPING"
    if s.get("pause_requested"):
        return "PAUSED"
    status = s.get("engine_status", "STOPPED")
    if status != "RUNNING":
        return status.upper()
    last = s.get("last_progress_at")
    if not last:
        return "STARTING"
    try:
        dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_min = (datetime.now(timezone.utc) - dt).total_seconds() / 60.0
    except Exception:
        return "UNKNOWN"
    if age_min <= 10:
        return "WORKING"
    return "STUCK"


def now_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def cmd_run() -> int:
    task_id = f"RESEARCH-RUN-{R.now_iso().replace(':', '').replace('-', '')[:15]}"
    R.create_task(task_id, "RESEARCH", "Autonomous research loop: evolution + backtesting", "engine_cli.py cmd_run")
    R.start_task(task_id)
    R.clear_pause_stop()
    R.write_state({**R.read_state(), "engine_status": "RUNNING", "current_phase": "RESEARCH", "current_phase_started_at": R.now_iso(), "last_progress_at": None, "progress_timer": None, "progress_generation": 0})
    gen = R.read_state().get("research_generation", 0)
    from dataclasses import asdict
    best = None
    best_strategy = None
    best_trades = []
    best_summary = {}
    best_holdout_pnl = None
    best_holdout_trades = []
    last_report_date = datetime.now(IST).date()
    last_progress_store = datetime.now(IST)
    print(f"[{now_ist()}] Starting research loop (task: {task_id})")
    loaded = EE.load_population()
    print(f"[{now_ist()}] Loaded {loaded} strategies from persisted population")
    consecutive_errors = 0
    while not R.read_pause_stop_flags()["stop"]:
        try:
            now = datetime.now(IST)
            if (now - last_progress_store).total_seconds() >= 300:
                st = R.read_state()
                R.write_state(
                    {
                        **st,
                        "progress_timer": now_ist(),
                        "last_progress_at": now.isoformat(),
                        "progress_generation": gen,
                    }
                )
                R.save_checkpoint(
                    task_id,
                    f"5-minute progress at {now_ist()}",
                    {
                        "gen": gen,
                        "best": best,
                        "best_strategy": asdict(best_strategy) if best_strategy else None,
                        "strategies_discovered": st.get("strategies_discovered", 0),
                        "strategies_tested": st.get("strategies_tested", 0),
                        "strategies_validated": st.get("strategies_validated", 0),
                        "current_champion": st.get("current_champion"),
                        "current_champion_pnl": st.get("current_champion_pnl"),
                    },
                    verified=True,
                )
                last_progress_store = now
            if R.read_pause_stop_flags()["pause"]:
                time.sleep(2)
                continue
            gen += 1
            R.write_state({**R.read_state(), "research_generation": gen})
            cands = (EE.run_generation(gen, []) or {}).get("candidates", []) or []
            gen_best = None
            gen_best_strat = None
            gen_best_trades = []
            gen_best_summary = {}
            gen_best_holdout_pnl = None
            gen_best_holdout_trades = []
            gen_best_n_profitable_ho = 0
            gen_best_total_train_trades = 0
            n_tested = 0
            for co in cands:
                cid = co.strategy_id
                try:
                    per_contract_train = {}
                    per_contract_holdout = {}
                    r_full_any = None
                    r_holdout_any = None
                    total_train_trades = 0
                    total_holdout_trades = 0
                    if getattr(co, 'intraday', False):
                        # Intraday: 15m confirmation + 5m entry, evaluated per contract
                        def entry_func(ctx, dummy=None, co=co):
                            from strategy_engine.strategy_engine import evaluate_condition
                            ctx15 = {k.replace("15m_", ""): v for k, v in ctx.items() if k.startswith("15m_")}
                            if not ctx15:
                                ctx15 = ctx
                            ctx5 = {k: v for k, v in ctx.items() if not k.startswith("15m_")}
                            def side_ok(entry_side, conds):
                                conf_ok = all(evaluate_condition(c, ctx15) for c in conds if getattr(c, 'timeframe', '5m') == "15m")
                                entry_ok = all(evaluate_condition(c, ctx5) for c in conds if getattr(c, 'timeframe', '5m') == "5m")
                                return conf_ok and entry_ok and bool(conds)
                            if side_ok("LONG", co.entry_long):
                                return "LONG"
                            if side_ok("SHORT", co.entry_short):
                                return "SHORT"
                            return None
                        for sym in SYMBOLS:
                            r_tr = BT.run_intraday_backtest([sym], "15m", "5m", entry_func, lambda pos,row,d: False, stop_loss_atr=co.stop_loss_atr, target_atr=co.target_atr, max_hold_minutes=co.max_hold_minutes, exit_time=co.exit_time, exclude_last_days=20)
                            r_ho = BT.run_intraday_backtest([sym], "15m", "5m", entry_func, lambda pos,row,d: False, stop_loss_atr=co.stop_loss_atr, target_atr=co.target_atr, max_hold_minutes=co.max_hold_minutes, exit_time=co.exit_time, holdout_days=20)
                            if r_tr is None:
                                r_tr = {"trades": [], "summary": {"trades": 0, "net_pnl": 0}}
                            if r_ho is None:
                                r_ho = {"trades": [], "summary": {"trades": 0, "net_pnl": 0}}
                            r_tr_summ = r_tr.get("summary") or {}
                            r_ho_summ = r_ho.get("summary") or {}
                            per_contract_train[sym] = r_tr_summ.get("net_pnl", 0)
                            per_contract_holdout[sym] = r_ho_summ.get("net_pnl", 0)
                            total_train_trades += r_tr_summ.get("trades", 0)
                            total_holdout_trades += r_ho_summ.get("trades", 0)
                            if r_full_any is None:
                                r_full_any = r_tr
                                r_holdout_any = r_ho
                        sym_label = "INTRADAY"
                    else:
                        # Long-term: per-contract combined backtest for diversification
                        def entry_func(prev, d, co=co):
                            from strategy_engine.strategy_engine import evaluate_condition
                            ctx = {"close": float(prev["close"]), "open": float(prev["open"]), "high": float(prev["high"]), "low": float(prev["low"]),
                                   "sma_20": float(prev["sma_20"]), "sma_50": float(prev["sma_50"]), "rsi_14": float(prev["rsi_14"]), "atr14": float(prev["atr14"])}
                            if co.entry_long and all(evaluate_condition(cd, ctx) for cd in co.entry_long):
                                return "LONG"
                            if co.entry_short and all(evaluate_condition(cd, ctx) for cd in co.entry_short):
                                return "SHORT"
                            return None
                        for sym in SYMBOLS:
                            r_tr = BT.run_combined_backtest([sym], "5m", entry_func, lambda pos,row,d: False, exclude_last_days=20)
                            r_ho = BT.run_combined_backtest([sym], "5m", entry_func, lambda pos,row,d: False, holdout_days=20)
                            if r_tr is None:
                                r_tr = {"trades": [], "summary": {"trades": 0, "net_pnl": 0}}
                            if r_ho is None:
                                r_ho = {"trades": [], "summary": {"trades": 0, "net_pnl": 0}}
                            r_tr_summ = r_tr.get("summary") or {}
                            r_ho_summ = r_ho.get("summary") or {}
                            per_contract_train[sym] = r_tr_summ.get("net_pnl", 0)
                            per_contract_holdout[sym] = r_ho_summ.get("net_pnl", 0)
                            total_train_trades += r_tr_summ.get("trades", 0)
                            total_holdout_trades += r_ho_summ.get("trades", 0)
                            if r_full_any is None:
                                r_full_any = r_tr
                                r_holdout_any = r_ho
                        sym_label = "COMBINED"
                    mean_train = sum(per_contract_train.values()) / len(per_contract_train)
                    mean_holdout = sum(per_contract_holdout.values()) / len(per_contract_holdout)
                    n_profitable_ho = sum(1 for v in per_contract_holdout.values() if v > 0)
                    fitness = mean_train + mean_holdout
                    n_tested += 1
                    EE.record_fitness(cid, fitness, co)
                    if gen_best is None or mean_train > gen_best[1]:
                        gen_best = (cid, mean_train, sym_label)
                        gen_best_strat = co
                        gen_best_trades = r_full_any.get("trades", []) if r_full_any else []
                        gen_best_summary = r_full_any.get("summary", {}) if r_full_any else {}
                        gen_best_holdout_pnl = mean_holdout
                        gen_best_holdout_trades = r_holdout_any.get("trades", []) if r_holdout_any else []
                        gen_best_n_profitable_ho = n_profitable_ho
                        gen_best_total_train_trades = total_train_trades
                except Exception as ce:
                    print(f"[{now_ist()}] Candidate {cid} failed: {ce}")
                    continue
            if gen_best:
                gate_ok = (gen_best_holdout_pnl is not None and gen_best_holdout_pnl >= _HOLDOUT_GATE_MIN
                           and gen_best_n_profitable_ho >= (len(SYMBOLS) + 1) // 2
                           and gen_best_total_train_trades >= _MIN_TRADES_FOR_CHAMPION)
                if gate_ok and (best is None or gen_best[1] > best[1]):
                    best = gen_best
                    best_strategy = gen_best_strat
                    best_trades = gen_best_trades
                    best_summary = gen_best_summary
                    best_holdout_pnl = gen_best_holdout_pnl
                    best_holdout_trades = gen_best_holdout_trades
                    entry_str = " AND ".join(fmt_cond(c) for c in (best_strategy.entry_long if best_strategy else [])) or "(none)"
                    alert = f"<b>New Champion Found!</b>\n"
                    alert += f"ID: {best[0]}\n"
                    alert += f"Train PnL: {best[1]:.2f}\n"
                    alert += f"Holdout PnL: {best_holdout_pnl:.2f}\n" if best_holdout_pnl is not None else "Holdout PnL: N/A\n"
                    alert += f"Type: {best[2]}\n"
                    alert += f"Entry: {entry_str}\n"
                    alert += f"SL: {best_strategy.stop_loss_atr if best_strategy else 'N/A'} ATR | TP: {best_strategy.target_atr if best_strategy else 'N/A'} ATR\n"
                    alert += f"Trades: {best_summary.get('trades', 0)} | Win Rate: {best_summary.get('win_rate', 0):.1%}"
                    send_telegram(alert)
                    write_champion_alert(best, best_strategy, best_summary, best_holdout_pnl, gen)
                gb = gen_best if gen_best else ("(none)", 0.0, "(none)")
                ov = best if best else ("(none)", 0.0, "(none)")
                ho = gen_best_holdout_pnl if gen_best_holdout_pnl is not None else 0.0
                print(f"[{now_ist()}] Gen {gen:4d} | best: {gb[0]} | Train PnL: {gb[1]:.2f} | Holdout PnL: {ho:.2f} | overall_best: {ov[0]} ({ov[1]:.2f})")
            else:
                print(f"[{now_ist()}] Gen {gen:4d} | no valid entries")
            discovered = R.read_state().get("strategies_discovered", 0) + len(cands)
            tested = R.read_state().get("strategies_tested", 0) + n_tested
            validated = R.read_state().get("strategies_validated", 0)
            if best_strategy:
                validated += 1
            R.write_state({**R.read_state(), "current_champion": best[0] if best else None, "current_champion_pnl": best[1] if best else None, "current_champion_symbol": best[2] if best else None, "current_champion_holdout_pnl": best_holdout_pnl if best else None, "strategies_discovered": discovered, "strategies_tested": tested, "strategies_validated": validated})
            if best_strategy:
                import json
                from dataclasses import asdict
                R.write_state({**R.read_state(), "current_champion_strategy": asdict(best_strategy), "current_champion_trades": best_trades[:5] if best_trades else [], "current_champion_summary": best_summary if best_summary else {}, "current_champion_holdout_trades": best_holdout_trades[:5] if best_holdout_trades else [], "current_champion_holdout_summary": {"trades": len(best_holdout_trades), "net_pnl": best_holdout_pnl} if best_holdout_pnl is not None else {}})
            R.save_checkpoint(task_id, f"generation {gen} complete", {"gen": gen, "best": best, "best_strategy": asdict(best_strategy) if best_strategy else None, "best_trades": best_trades[:5] if best_trades else [], "best_summary": best_summary if best_summary else {}, "best_holdout_pnl": best_holdout_pnl, "best_holdout_trades": best_holdout_trades[:5] if best_holdout_trades else []}, verified=True)
            EE.save_population()
            today = datetime.now(IST).date()
            if today != last_report_date:
                last_report_date = today
                st = R.read_state()
                msg = f"<b>Daily Research Report ({today})</b>\n"
                msg += f"Generations: {gen}\n"
                msg += f"Discovered: {st.get('strategies_discovered',0)}\n"
                msg += f"Tested: {st.get('strategies_tested',0)}\n"
                msg += f"Validated: {st.get('strategies_validated',0)}\n"
                msg += f"Champion: {st.get('current_champion') or 'none'}\n"
                msg += f"Champion PnL: {st.get('current_champion_pnl')}\n"
                send_telegram(msg)
            consecutive_errors = 0
            now = datetime.now(IST)
            R.write_state({**R.read_state(), "progress_timer": now_ist(), "last_progress_at": now.isoformat(), "progress_generation": gen, "most_recent_error": None})
            time.sleep(1)
        except Exception as e:
            consecutive_errors += 1
            tb = traceback.format_exc()
            R.write_state({**R.read_state(), "most_recent_error": f"gen {gen}: {e}"})
            print(f"[{now_ist()}] ERROR in generation {gen}: {e} (consecutive {consecutive_errors})")
            print(tb)
            if consecutive_errors >= _MAX_AUTO_RESTARTS:
                R.write_state({**R.read_state(), "engine_status": "BLOCKED"})
                print(f"[{now_ist()}] {consecutive_errors} consecutive errors; halting run (engine_status: BLOCKED).")
                break
            print(f"[{now_ist()}] Auto-restarting after error ({consecutive_errors}/{_MAX_AUTO_RESTARTS}); continuing search...")
            time.sleep(5)
    R.complete_task(task_id, checkpoint_id=f"gen-{gen}")
    R.write_state({**R.read_state(), "engine_status": "STOPPED", "current_phase": None, "current_phase_started_at": None})
    print(f"[{now_ist()}] RUN COMPLETE | generations: {gen} | champion: {best[0] if best else 'none'}")
    return 0


def cmd_start() -> int:
    if not R.acquire_lock():
        state = R.read_state()
        print("ENGINE ALREADY RUNNING")
        print(f"  status : {state.get('engine_status')}")
        print(f"  task   : {state.get('current_task_description')}")
        return 1
    plan = R.resume_from_interrupt()
    R.clear_pause_stop()
    R.write_state({**R.read_state(), "engine_status": "RUNNING", "started_at": R.now_iso()})
    print("ENGINE STARTED")
    print(f"  lock    : acquired ({R.LOCK_PATH})")
    print(f"  status  : RUNNING")
    if plan["action"] == "resume_task":
        print(f"  resumed : task {plan['task_id']} ({plan['description']})")
        print(f"  from    : checkpoint {plan.get('checkpoint',{}).get('checkpoint_id')} "
              f"at {plan.get('restore_from')}")
        print(f"  reason  : {plan['recovery_instructions']}")
    else:
        print(f"  resumed : none ({plan.get('reason')})")
    return 0


def cmd_pause() -> int:
    flags = R.read_pause_stop_flags()
    if flags["stop"]:
        print("ENGINE STOPPED - cannot pause a stopped engine")
        return 1
    R.request_pause("operator request via PAUSE_ENGINE.bat")
    print("PAUSE REQUESTED")
    print(f"  reason : operator request")
    print(f"  note   : engine will finish the current safe operation, save state + checkpoint, then pause")
    return 0


def cmd_resume() -> int:
    flags = R.read_pause_stop_flags()
    if flags["stop"]:
        print("ENGINE STOPPED - use START_ENGINE.bat to restart")
        return 1
    R.clear_pause_stop()
    plan = R.resume_from_interrupt()
    R.write_state({**R.read_state(), "engine_status": "RUNNING"})
    print("ENGINE RESUMED")
    print(f"  status : RUNNING")
    if plan["action"] == "resume_task":
        print(f"  resumed : task {plan['task_id']} ({plan['description']})")
        print(f"  from    : checkpoint {plan.get('checkpoint',{}).get('checkpoint_id')}")
    else:
        print(f"  resumed : none ({plan.get('reason')})")
    return 0


def cmd_stop() -> int:
    R.request_stop("operator request via STOP_ENGINE.bat")
    state = R.read_state()
    print("STOP REQUESTED")
    print(f"  reason : operator request")
    print(f"  note   : engine will finish the current safe operation, save all state, close cleanly")
    print(f"  engine : {state.get('engine_status')}")
    R.release_lock()
    return 0


def cmd_status() -> int:
    s = R.status_summary()
    health = engine_health(s)
    print("=== NATGASMINI ENGINE STATUS ===")
    print(f"Engine status : {s['engine_status']}  [{health}]")
    print(f"Current phase : {s['current_phase'] or '(none)'}")
    if s.get('current_phase_started_at'):
        print(f"Phase started : {s['current_phase_started_at']}")
    print(f"Current task  : {s['current_task'] or '(none)'}  [id={s['current_task_id'] or '-'}]")
    print(f"Pause req     : {s['pause_requested']}")
    print(f"Stop req      : {s['stop_requested']}")
    print(f"Research gen  : {s['research_generation']}")
    print(f"Progress gen  : {s.get('progress_generation', 0)}")
    print(f"Last progress : {s.get('last_progress_at') or '(none)'}  ({s.get('progress_timer') or '(none)'})")
    print(f"Strategies    : discovered={s['strategies_discovered']} "
          f"tested={s['strategies_tested']} validated={s['strategies_validated']}")
    print(f"Champion      : {s['current_champion'] or '(none)'}")
    print(f"Champion PnL  : {s.get('current_champion_pnl', 'N/A')}")
    print(f"Champion Sym  : {s.get('current_champion_symbol', 'N/A')}")
    print(f"Last checkpoint: {s['last_checkpoint'] or '(none)'}")
    print(f"Last success  : {s['last_successful_operation'] or '(none)'}")
    print(f"Most recent error: {s['most_recent_error'] or '(none)'}")
    print("Task counts   :")
    for status in ("PENDING", "IN_PROGRESS", "COMPLETED", "FAILED", "BLOCKED", "PAUSED", "SKIPPED"):
        print(f"   {status:12} {s['task_counts'].get(status, 0)}")
    return 0


# Contracts the engine researches across. Per-contract fitness is computed over
# this list so champions are diversified, not single-contract accidents.
SYMBOLS = ["MCX:NATGASMINI26AUGFUT", "MCX:NATGASMINI26SEPFUT", "MCX:NATGASMINI26OCTFUT",
           "MCX:NATGASMINI26NOVFUT", "MCX:NATGASMINI26DECFUT"]


OP_MAP = {"gt": ">", "lt": "<", "gte": ">=", "lte": "<=", "eq": "==", "cross_up": "crosses up", "cross_down": "crosses down"}

# Champion gate: a strategy is only eligible to become champion if its
# out-of-sample holdout PnL meets this threshold. Prevents crowning in-sample
# winners that lose money out of sample (the live champion was +34.09 train /
# -47.58 holdout after 2,629 generations).
_HOLDOUT_GATE_MIN = 0.0

# Max consecutive failing generations before the run halts. Below this, the
# loop auto-restarts (continues) so transient errors don't lose a whole day's
# search. At/above this, the engine sets engine_status: BLOCKED and stops so a
# permanent bug cannot burn cycles silently (what the old "swallow every error"
# loop did before gen 2302's `objs` NameError went unnoticed for days).
# Each iteration re-reads state from the last checkpoint, so continuing the
# loop IS the auto-restart.
_MAX_AUTO_RESTARTS = 3

# Minimum total trades across contracts required before a strategy can be
# championed. Filters out single-trade wonders with no statistical significance.
_MIN_TRADES_FOR_CHAMPION = 30


def fmt_cond(c):
    if isinstance(c, dict):
        return f"{c['left']} {OP_MAP.get(c['op'], c['op'])} {c['right']}"
    return f"{c.left} {OP_MAP.get(c.op, c.op)} {c.right}"


def _champion_side(strat) -> str:
    if strat and getattr(strat, 'entry_long', None):
        return 'BUY'
    if strat and getattr(strat, 'entry_short', None):
        return 'SELL'
    return 'n/a'


def write_champion_alert(best, best_strategy, best_summary, best_holdout_pnl, gen) -> None:
    """Export a newly crowned champion to the telegram-assistant alert inbox.

    Never raises: a failure here must never break the research loop.
    """
    try:
        path = Path(CHAMPION_ALERTS_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        entry_long = getattr(best_strategy, 'entry_long', None) or []
        entry_short = getattr(best_strategy, 'entry_short', None) or []
        entry_str = (
            " AND ".join(fmt_cond(c) for c in entry_long)
            or " AND ".join(fmt_cond(c) for c in entry_short)
            or "(none)"
        )
        record = {
            'ts': now_ist(),
            'source': 'natgas_champion',
            'gen': gen,
            'strategy_id': best[0] if best else None,
            'side': _champion_side(best_strategy),
            'train_pnl': round(best[1], 2) if best else None,
            'holdout_pnl': round(best_holdout_pnl, 2) if best_holdout_pnl is not None else None,
            'type': best[2] if best else None,
            'trades': best_summary.get('trades', 0) if best_summary else 0,
            'win_rate': round(best_summary.get('win_rate', 0), 4) if best_summary else 0,
            'stop_loss_atr': getattr(best_strategy, 'stop_loss_atr', None) if best_strategy else None,
            'target_atr': getattr(best_strategy, 'target_atr', None) if best_strategy else None,
            'entry': entry_str,
            'name': getattr(best_strategy, 'name', None) if best_strategy else None,
            'hypothesis': getattr(best_strategy, 'hypothesis', None) if best_strategy else None,
        }
        with path.open('a', encoding='utf-8') as fh:
            fh.write(_json.dumps(record, ensure_ascii=False) + '\n')
    except Exception:
        pass


def cmd_champion() -> int:
    state = R.read_state()
    champ_id = state.get("current_champion")
    champ_pnl = state.get("current_champion_pnl")
    champ_sym = state.get("current_champion_symbol")
    champ_strat = state.get("current_champion_strategy")
    champ_trades = state.get("current_champion_trades", [])
    champ_summary = state.get("current_champion_summary", {})
    champ_holdout_pnl = state.get("current_champion_holdout_pnl")
    champ_holdout_trades = state.get("current_champion_holdout_trades", [])
    champ_holdout_summary = state.get("current_champion_holdout_summary", {})
    if not champ_id:
        print("No champion found.")
        return 1
    print(f"=== CHAMPION STRATEGY ===")
    print(f"ID          : {champ_id}")
    print(f"Net PnL (Train Data) : {champ_pnl:.2f}")
    print(f"Net PnL (20d Holdout): {champ_holdout_pnl:.2f}" if champ_holdout_pnl is not None else "Net PnL (20d Holdout): N/A")
    if champ_holdout_trades:
        print(f"\n--- Holdout Trades (20 days, first 5) ---")
        for t in champ_holdout_trades[:5]:
            print(f"  {t['dir']:5s} | Time: {t['entry_ts']} | Entry: {t['entry']:.2f} | Exit: {t['exit']:.2f} @ {t['exit_ts']} | PnL: {t['net_pnl']:.2f}")
    print(f"Symbol      : {champ_sym}")
    print(f"Trades      : {champ_summary.get('trades', 0)}")
    print(f"Win Rate    : {champ_summary.get('win_rate', 0):.1%}")
    print(f"Profit Factor: {champ_summary.get('profit_factor', 0):.2f}")
    if champ_strat:
        print(f"Name        : {champ_strat.get('name')}")
        print(f"Hypothesis  : {champ_strat.get('hypothesis')}")
        print(f"Stop Loss   : {champ_strat.get('stop_loss_atr')} ATR")
        print(f"Take Profit : {champ_strat.get('target_atr')} ATR")
        print(f"Timeframes  : {', '.join(champ_strat.get('timeframes', []))}")
        if champ_strat.get("entry_long"):
            print(f"Entry Long  : {' AND '.join(fmt_cond(c) for c in champ_strat['entry_long'])}")
        if champ_strat.get("entry_short"):
            print(f"Entry Short : {' AND '.join(fmt_cond(c) for c in champ_strat['entry_short'])}")
        if champ_strat.get("exit_rules"):
            print(f"Exit Rules  : {' AND '.join(fmt_cond(c) for c in champ_strat['exit_rules'])}")
    if champ_trades:
        print(f"\n--- Sample Trades (first 5) ---")
        for t in champ_trades[:5]:
            print(f"  {t['dir']:5s} | Entry: {t['entry']:.2f} @ {t['entry_ts']} | Exit: {t['exit']:.2f} @ {t['exit_ts']} | Net PnL: {t['net_pnl']:.2f}")
    return 0


def cmd_champions() -> int:
    import sqlite3, json
    conn = sqlite3.connect(R.DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.execute("SELECT state_snapshot, created_at FROM task_checkpoints ORDER BY created_at DESC")
    seen = set()
    rows = []
    for r in cur.fetchall():
        snap = json.loads(r["state_snapshot"])
        best = snap.get("best")
        strat = snap.get("best_strategy")
        trades = snap.get("best_trades", [])
        summary = snap.get("best_summary", {})
        if best and best[0] not in seen:
            seen.add(best[0])
            rows.append((snap["gen"], best[0], best[1], best[2], strat, trades, summary, r["created_at"]))
    rows.sort(key=lambda x: x[0])
    for gen, sid, pnl, sym, strat, trades, summary, ts in rows:
        print(f"{'='*60}")
        print(f"Gen {gen:4d} | {sid} | Net PnL: {pnl:.2f} | {sym}")
        print(f"{'='*60}")
        if strat:
            entry = ' AND '.join(fmt_cond(c) for c in strat.get('entry_long', [])) or '(none)'
            print(f"  Alert/Entry : {entry}")
            print(f"  Stop Loss   : {strat.get('stop_loss_atr')} ATR")
            print(f"  Take Profit : {strat.get('target_atr')} ATR")
            print(f"  Timeframes  : {', '.join(strat.get('timeframes', []))}")
        print(f"  Trades      : {summary.get('trades', 0)} | Win Rate: {summary.get('win_rate', 0):.1%} | Profit Factor: {summary.get('profit_factor', 0):.2f}")
        if trades:
            print(f"  --- Trade Details ---")
            for t in trades[:5]:
                print(f"    {t['dir']:5s} | Time: {t['entry_ts']} | Entry: {t['entry']:.2f} | Exit: {t['exit']:.2f} @ {t['exit_ts']} | PnL: {t['net_pnl']:.2f}")
        print()
    return 0


COMMANDS = {
    "start": cmd_start,
    "pause": cmd_pause,
    "resume": cmd_resume,
    "stop": cmd_stop,
    "status": cmd_status,
    "run": cmd_run,
    "champion": cmd_champion,
    "champions": cmd_champions,
}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in COMMANDS:
        print("Usage: python engine_cli.py <start|pause|resume|stop|status|run>")
        return 2
    try:
        return COMMANDS[argv[1]]()
    finally:
        R.release_lock()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
