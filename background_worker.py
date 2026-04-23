"""
background_worker.py — Server-side trade engine.
Runs independently of browser. Trades persist when client disconnects.
"""

import time, logging, threading
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger(__name__)

SWAP_RATES = {
    "EURUSD":  {"BUY": -0.000045, "SELL":  0.000012},
    "GBPUSD":  {"BUY": -0.000038, "SELL":  0.000010},
    "USDJPY":  {"BUY":  0.000025, "SELL": -0.000055},
    "AUDUSD":  {"BUY": -0.000032, "SELL":  0.000008},
    "XAUUSD":  {"BUY": -0.000060, "SELL":  0.000010},
    "BTCUSD":  {"BUY": -0.000100, "SELL": -0.000100},
    "ETHUSD":  {"BUY": -0.000100, "SELL": -0.000100},
    "SOLUSD":  {"BUY": -0.000100, "SELL": -0.000100},
    "DOGEUSD": {"BUY": -0.000100, "SELL": -0.000100},
}


class BackgroundWorker:
    def __init__(self):
        self._running  = False
        self._thread: Optional[threading.Thread] = None
        self._app = self._socketio = self._db = None
        self._models = self._pe = self._ee = self._cfg = None
        self._last_risk  = 0.0
        self._last_swap  = ""

    def init(self, app, socketio, db, models, price_engine, exec_engine, cfg):
        self._app      = app
        self._socketio = socketio
        self._db       = db
        self._models   = models
        self._pe       = price_engine
        self._ee       = exec_engine
        self._cfg      = cfg

    # ── Main loop ─────────────────────────────────────────────────────────────
    def _loop(self):
        log.info("BackgroundWorker started")
        with self._app.app_context():
            while self._running:
                try:
                    t0 = time.time()

                    # SL/TP + pending orders every tick
                    self._check_sltp_pending()

                    # Risk engine every 2s
                    now = time.time()
                    if now - self._last_risk >= 2.0:
                        self._risk_engine()
                        self._last_risk = now

                    # Daily swap at midnight UTC
                    today = datetime.utcnow().strftime("%Y-%m-%d")
                    if today != self._last_swap:
                        self._apply_swaps()
                        self._last_swap = today

                    elapsed = time.time() - t0
                    time.sleep(max(0, 1.0 - elapsed))

                except Exception as e:
                    log.error(f"Worker loop error: {e}", exc_info=True)
                    time.sleep(2)
        log.info("BackgroundWorker stopped")

    # ── SL/TP + pending ───────────────────────────────────────────────────────
    def _check_sltp_pending(self):
        m  = self._models
        db = self._db
        changed_users = set()

        positions = m.Position.query.filter_by(is_open=True).all()
        for pos in positions:
            tick = self._pe.get(pos.symbol)
            if not tick: continue
            cp = tick["mid"]
            pos.current_price = cp
            pos.floating_pnl  = pos.calc_pnl(cp)
            hit = self._ee.check_sltp(pos, cp)
            if hit:
                user = db.session.get(m.User, pos.user_id)
                if user:
                    self._close(pos, user, cp, hit)
                    changed_users.add(user.id)

        orders = m.Order.query.filter_by(status="PENDING").all()
        for order in orders:
            tick = self._pe.get(order.symbol)
            if not tick: continue
            cp = tick["mid"]
            if self._ee.check_pending(order, cp):
                user = db.session.get(m.User, order.user_id)
                if user:
                    self._fill_pending(order, user, cp)
                    changed_users.add(user.id)

        if positions or orders:
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                log.error(f"SL/TP commit: {e}")

        for uid in changed_users:
            self._push_user(uid)

    # ── Risk engine ───────────────────────────────────────────────────────────
    def _risk_engine(self):
        m  = self._models
        db = self._db
        users = m.User.query.filter_by(is_active=True).all()
        for user in users:
            acc = user.account
            if not acc: continue
            positions = m.Position.query.filter_by(user_id=user.id, is_open=True).all()
            total_pnl   = 0.0
            total_margin = 0.0
            for pos in positions:
                tick = self._pe.get(pos.symbol)
                if tick:
                    cp = tick["mid"]
                    pos.current_price = cp
                    pos.floating_pnl  = pos.calc_pnl(cp)
                total_pnl   += pos.floating_pnl
                total_margin += pos.margin_used
            acc.floating_pnl = round(total_pnl, 2)
            acc.margin_used  = round(total_margin, 2)
            acc.equity       = round(acc.balance + total_pnl, 2)
            alerts = []
            # Max drawdown
            if acc.drawdown_pct >= self._cfg.MAX_DRAWDOWN_PCT * 100 and not acc.max_drawdown_hit:
                acc.max_drawdown_hit = True
                user.is_blocked  = True
                user.block_reason = "Max drawdown exceeded"
                alerts.append("max_drawdown")
            # Stop-out
            if acc.margin_used > 0 and acc.margin_level_pct <= self._cfg.STOP_OUT_PCT * 100:
                alerts.append("stop_out")
                for pos in positions:
                    tick = self._pe.get(pos.symbol)
                    if tick:
                        self._close(pos, user, tick["mid"], "STOP_OUT")
            elif acc.margin_used > 0 and acc.margin_level_pct <= self._cfg.MARGIN_CALL_PCT * 100:
                alerts.append("margin_call")
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback(); log.error(f"Risk commit: {e}"); continue
            if self._socketio:
                self._socketio.emit("account_update", acc.to_dict(),
                                    namespace="/trading", room=f"user_{user.id}")
                if alerts:
                    self._socketio.emit("risk_alert", {"alerts": alerts, "account": acc.to_dict()},
                                        namespace="/trading", room=f"user_{user.id}")
                pos_list = [p.to_dict() for p in positions if p.is_open]
                self._socketio.emit("positions_update",
                                    {"positions": pos_list, "total_pnl": round(total_pnl, 2)},
                                    namespace="/trading", room=f"user_{user.id}")

    # ── Close position ────────────────────────────────────────────────────────
    def _close(self, pos, user, cp: float, reason: str):
        if not pos.is_open: return
        m  = self._models
        db = self._db
        pnl = pos.calc_pnl(cp)
        dur = int((datetime.utcnow() - pos.opened_at).total_seconds()) if pos.opened_at else 0
        trade = m.TradeHistory(
            user_id=user.id, pos_id=pos.pos_id, symbol=pos.symbol,
            asset_type=pos.asset_type, direction=pos.direction, lots=pos.lots,
            entry_price=pos.entry_price, close_price=cp,
            sl_price=pos.sl_price, tp_price=pos.tp_price, leverage=pos.leverage,
            pnl=pnl, commission=pos.commission, swap=pos.swap,
            close_reason=reason, duration_sec=dur, opened_at=pos.opened_at,
        )
        db.session.add(trade)
        pos.is_open = False; pos.close_price = cp; pos.closed_at = datetime.utcnow()
        pos.close_reason = reason; pos.floating_pnl = pnl
        acc = user.account
        acc.balance      = round(acc.balance + pnl, 2)
        acc.realized_pnl = round(acc.realized_pnl + pnl, 2)
        acc.margin_used  = max(0.0, round(acc.margin_used - pos.margin_used, 2))
        if self._socketio:
            self._socketio.emit("position_closed",
                                {"pos_id": pos.pos_id, "reason": reason, "pnl": pnl,
                                 "close_price": cp, "account": acc.to_dict()},
                                namespace="/trading", room=f"user_{user.id}")

    # ── Fill pending order ────────────────────────────────────────────────────
    def _fill_pending(self, order, user, cp: float):
        m  = self._models
        db = self._db
        exec_p, spread_cost, slip = self._ee.execute(order.symbol, order.direction, cp, order.lots)
        comm   = self._ee.commission(order.symbol, order.lots)
        margin = self._ee.margin(order.symbol, order.lots, exec_p, order.leverage)
        meta   = m.ASSETS.get(order.symbol, {})
        pos = m.Position(
            user_id=user.id, symbol=order.symbol, asset_type=meta.get("type","FOREX"),
            direction=order.direction, lots=order.lots, lot_size=meta.get("lot",1),
            entry_price=exec_p, current_price=exec_p,
            sl_price=order.sl_price, tp_price=order.tp_price,
            margin_used=margin, leverage=order.leverage,
            spread_cost=spread_cost, slippage=slip, commission=comm,
        )
        db.session.add(pos); db.session.flush()
        order.status = "FILLED"; order.exec_price = exec_p
        order.filled_at = datetime.utcnow(); order.position_id = pos.pos_id
        acc = user.account
        acc.margin_used = round(acc.margin_used + margin, 2)
        acc.balance     = round(acc.balance - comm, 2)
        if self._socketio:
            self._socketio.emit("order_filled",
                                {"order": order.to_dict(), "position": pos.to_dict(),
                                 "account": acc.to_dict()},
                                namespace="/trading", room=f"user_{user.id}")

    # ── Swap ──────────────────────────────────────────────────────────────────
    def _apply_swaps(self):
        m  = self._models
        db = self._db
        positions = m.Position.query.filter_by(is_open=True).all()
        for pos in positions:
            rates = SWAP_RATES.get(pos.symbol, {})
            rate  = rates.get(pos.direction, 0.0)
            notional = pos.lots * m.ASSETS.get(pos.symbol, {}).get("lot", 1) * pos.entry_price
            swap_amt = round(notional * rate, 4)
            pos.swap = round(pos.swap + swap_amt, 4)
            if pos.user and pos.user.account:
                pos.user.account.balance = round(pos.user.account.balance + swap_amt, 2)
        try:
            db.session.commit()
            log.info(f"Swaps applied to {len(positions)} positions")
        except Exception as e:
            db.session.rollback(); log.error(f"Swap: {e}")

    # ── Push to client ────────────────────────────────────────────────────────
    def _push_user(self, uid: int):
        if not self._socketio: return
        m = self._models
        user = self._db.session.get(m.User, uid)
        if not user or not user.account: return
        positions = m.Position.query.filter_by(user_id=uid, is_open=True).all()
        pos_list  = [p.to_dict() for p in positions]
        total_pnl = sum(p["floating_pnl"] for p in pos_list)
        self._socketio.emit("positions_update",
                            {"positions": pos_list, "total_pnl": round(total_pnl, 2)},
                            namespace="/trading", room=f"user_{uid}")
        self._socketio.emit("account_update", user.account.to_dict(),
                            namespace="/trading", room=f"user_{uid}")

    # ── Start / Stop ──────────────────────────────────────────────────────────
    def start(self):
        if self._running: return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="Worker")
        self._thread.start()

    def stop(self):
        self._running = False

    def is_running(self):
        return self._running and bool(self._thread and self._thread.is_alive())


worker = BackgroundWorker()
