"""
models.py — Database Schema for NEXUS SYNC
"""
import uuid
from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy
from flask_bcrypt import Bcrypt
from flask_login import UserMixin

db     = SQLAlchemy()
bcrypt = Bcrypt()

def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)

def gid():
    return str(uuid.uuid4()).replace("-","").upper()[:16]

# ── Asset registry ────────────────────────────────────────────────────────────
# KEY DESIGN: Each asset has BOTH:
#   tv_symbol  → what we pass to TradingView widget (uses REAL exchange prices)
#   api_symbol → what ccxt/OANDA uses internally
# This guarantees chart prices == our prices (both sourced from same exchange)
ASSETS = {
    "EURUSD": {
        "display"   : "EUR/USD",
        "type"      : "FOREX",
        "tv_symbol" : "FX:EURUSD",          # TradingView uses FX feed
        "ccxt_pair" : None,                  # not crypto
        "lot"       : 100_000,
        "pip"       : 0.0001,
        "spread"    : 0.00015,
        "lev_max"   : 100,
        "commission": 3.50,
        "digits"    : 5,
    },
    "GBPUSD": {
        "display"   : "GBP/USD",
        "type"      : "FOREX",
        "tv_symbol" : "FX:GBPUSD",
        "ccxt_pair" : None,
        "lot"       : 100_000,
        "pip"       : 0.0001,
        "spread"    : 0.00020,
        "lev_max"   : 100,
        "commission": 3.50,
        "digits"    : 5,
    },
    "USDJPY": {
        "display"   : "USD/JPY",
        "type"      : "FOREX",
        "tv_symbol" : "FX:USDJPY",
        "ccxt_pair" : None,
        "lot"       : 100_000,
        "pip"       : 0.01,
        "spread"    : 0.015,
        "lev_max"   : 100,
        "commission": 3.50,
        "digits"    : 3,
    },
    "AUDUSD": {
        "display"   : "AUD/USD",
        "type"      : "FOREX",
        "tv_symbol" : "FX:AUDUSD",
        "ccxt_pair" : None,
        "lot"       : 100_000,
        "pip"       : 0.0001,
        "spread"    : 0.00018,
        "lev_max"   : 100,
        "commission": 3.50,
        "digits"    : 5,
    },
    "XAUUSD": {
        "display"   : "XAU/USD",
        "type"      : "GOLD",
        "tv_symbol" : "TVC:GOLD",            # TradingView spot gold
        "ccxt_pair" : None,
        "lot"       : 100,
        "pip"       : 0.01,
        "spread"    : 0.35,
        "lev_max"   : 50,
        "commission": 5.00,
        "digits"    : 2,
    },
    "BTCUSD": {
        "display"   : "BTC/USD",
        "type"      : "CRYPTO",
        "tv_symbol" : "BINANCE:BTCUSDT",     # TradingView uses Binance feed
        "ccxt_pair" : "BTC/USDT",            # ccxt fetches from Binance
        "lot"       : 1,
        "pip"       : 1.0,
        "spread"    : 15.0,
        "lev_max"   : 20,
        "commission": 0.0,
        "digits"    : 2,
    },
    "ETHUSD": {
        "display"   : "ETH/USD",
        "type"      : "CRYPTO",
        "tv_symbol" : "BINANCE:ETHUSDT",
        "ccxt_pair" : "ETH/USDT",
        "lot"       : 1,
        "pip"       : 0.1,
        "spread"    : 1.50,
        "lev_max"   : 20,
        "commission": 0.0,
        "digits"    : 2,
    },
    "SOLUSD": {
        "display"   : "SOL/USD",
        "type"      : "CRYPTO",
        "tv_symbol" : "BINANCE:SOLUSDT",
        "ccxt_pair" : "SOL/USDT",
        "lot"       : 1,
        "pip"       : 0.01,
        "spread"    : 0.20,
        "lev_max"   : 10,
        "commission": 0.0,
        "digits"    : 3,
    },
    "DOGEUSD": {
        "display"   : "DOGE/USD",
        "type"      : "CRYPTO",
        "tv_symbol" : "BINANCE:DOGEUSDT",
        "ccxt_pair" : "DOGE/USDT",
        "lot"       : 1000,
        "pip"       : 0.00001,
        "spread"    : 0.0003,
        "lev_max"   : 10,
        "commission": 0.0,
        "digits"    : 5,
    },
}

# ── User ──────────────────────────────────────────────────────────────────────
class User(UserMixin, db.Model):
    __tablename__   = "users"
    id              = db.Column(db.Integer, primary_key=True)
    uid             = db.Column(db.String(20), unique=True, default=gid)
    username        = db.Column(db.String(40), unique=True, nullable=False, index=True)
    email           = db.Column(db.String(120), unique=True, nullable=False)
    password_hash   = db.Column(db.String(256), nullable=False)
    full_name       = db.Column(db.String(100), default="")
    avatar          = db.Column(db.String(4),   default="")
    is_active       = db.Column(db.Boolean, default=True)
    is_blocked      = db.Column(db.Boolean, default=False)
    block_reason    = db.Column(db.String(200), default="")
    created_at      = db.Column(db.DateTime, default=utcnow)
    last_login      = db.Column(db.DateTime)

    account   = db.relationship("Account",      back_populates="user", uselist=False, cascade="all, delete-orphan")
    positions = db.relationship("Position",     back_populates="user", cascade="all, delete-orphan", lazy="dynamic")
    orders    = db.relationship("Order",        back_populates="user", cascade="all, delete-orphan", lazy="dynamic")
    trades    = db.relationship("TradeHistory", back_populates="user", cascade="all, delete-orphan", lazy="dynamic")

    def set_password(self, pw):
        self.password_hash = bcrypt.generate_password_hash(pw).decode()
    def check_password(self, pw):
        return bcrypt.check_password_hash(self.password_hash, pw)
    def to_dict(self):
        return {"id":self.id,"uid":self.uid,"username":self.username,
                "email":self.email,"full_name":self.full_name,
                "avatar":self.avatar or self.username[:2].upper(),
                "is_blocked":self.is_blocked}

# ── Account ───────────────────────────────────────────────────────────────────
class Account(db.Model):
    __tablename__    = "accounts"
    id               = db.Column(db.Integer, primary_key=True)
    user_id          = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True)
    balance          = db.Column(db.Float, default=100_000.0)
    equity           = db.Column(db.Float, default=100_000.0)
    margin_used      = db.Column(db.Float, default=0.0)
    floating_pnl     = db.Column(db.Float, default=0.0)
    realized_pnl     = db.Column(db.Float, default=0.0)
    daily_start_bal  = db.Column(db.Float, default=100_000.0)
    max_drawdown_hit = db.Column(db.Boolean, default=False)
    leverage         = db.Column(db.Integer, default=50)
    updated_at       = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)
    user             = db.relationship("User", back_populates="account")

    @property
    def free_margin(self):
        return round(self.equity - self.margin_used, 2)
    @property
    def margin_level_pct(self):
        if self.margin_used <= 0: return 9999.9
        return round((self.equity / self.margin_used) * 100, 2)
    @property
    def drawdown_pct(self):
        if self.daily_start_bal <= 0: return 0.0
        return round(max(0, (self.daily_start_bal - self.equity) / self.daily_start_bal * 100), 3)
    def to_dict(self):
        return {"balance":round(self.balance,2),"equity":round(self.equity,2),
                "margin_used":round(self.margin_used,2),"free_margin":self.free_margin,
                "floating_pnl":round(self.floating_pnl,2),"realized_pnl":round(self.realized_pnl,2),
                "margin_level":self.margin_level_pct,"drawdown_pct":self.drawdown_pct,
                "leverage":self.leverage,"max_drawdown_hit":self.max_drawdown_hit}

# ── Position ──────────────────────────────────────────────────────────────────
class Position(db.Model):
    __tablename__  = "positions"
    id             = db.Column(db.Integer, primary_key=True)
    pos_id         = db.Column(db.String(20), unique=True, default=gid, index=True)
    user_id        = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    symbol         = db.Column(db.String(10), nullable=False, index=True)
    asset_type     = db.Column(db.String(10))
    direction      = db.Column(db.String(4))   # BUY | SELL
    lots           = db.Column(db.Float)
    lot_size       = db.Column(db.Float)
    entry_price    = db.Column(db.Float)
    current_price  = db.Column(db.Float, default=0.0)
    sl_price       = db.Column(db.Float, default=0.0)
    tp_price       = db.Column(db.Float, default=0.0)
    margin_used    = db.Column(db.Float, default=0.0)
    leverage       = db.Column(db.Integer, default=50)
    spread_cost    = db.Column(db.Float, default=0.0)
    slippage       = db.Column(db.Float, default=0.0)
    commission     = db.Column(db.Float, default=0.0)
    swap           = db.Column(db.Float, default=0.0)
    floating_pnl   = db.Column(db.Float, default=0.0)
    is_open        = db.Column(db.Boolean, default=True, index=True)
    opened_at      = db.Column(db.DateTime, default=utcnow)
    closed_at      = db.Column(db.DateTime)
    close_price    = db.Column(db.Float)
    close_reason   = db.Column(db.String(20), default="")
    user           = db.relationship("User", back_populates="positions")

    def calc_pnl(self, cp: float) -> float:
        meta     = ASSETS.get(self.symbol, {})
        lot_size = meta.get("lot", self.lot_size)
        notional = self.lots * lot_size
        pnl = (cp - self.entry_price) * notional if self.direction == "BUY" \
              else (self.entry_price - cp) * notional
        if self.symbol == "USDJPY":
            pnl = pnl / cp
        return round(pnl - self.commission, 2)

    def to_dict(self, cp=None):
        cp  = cp or self.current_price or self.entry_price
        pnl = self.calc_pnl(cp)
        return {
            "pos_id":       self.pos_id,
            "symbol":       self.symbol,
            "asset_type":   self.asset_type,
            "direction":    self.direction,
            "lots":         self.lots,
            "entry_price":  round(self.entry_price, 6),
            "current_price":round(cp, 6),
            "sl_price":     round(self.sl_price, 6),
            "tp_price":     round(self.tp_price, 6),
            "margin_used":  round(self.margin_used, 2),
            "leverage":     self.leverage,
            "floating_pnl": pnl,
            "commission":   round(self.commission, 2),
            "swap":         round(self.swap, 2),
            "spread_cost":  round(self.spread_cost, 4),
            "slippage":     round(self.slippage, 6),
            "is_open":      self.is_open,
            "opened_at":    self.opened_at.isoformat() if self.opened_at else None,
            "close_reason": self.close_reason,
        }

# ── Order ─────────────────────────────────────────────────────────────────────
class Order(db.Model):
    __tablename__ = "orders"
    id            = db.Column(db.Integer, primary_key=True)
    order_id      = db.Column(db.String(20), unique=True, default=gid)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"))
    symbol        = db.Column(db.String(10))
    asset_type    = db.Column(db.String(10))
    order_type    = db.Column(db.String(10))  # MARKET|LIMIT|STOP
    direction     = db.Column(db.String(4))
    lots          = db.Column(db.Float)
    price         = db.Column(db.Float)
    exec_price    = db.Column(db.Float)
    sl_price      = db.Column(db.Float, default=0.0)
    tp_price      = db.Column(db.Float, default=0.0)
    leverage      = db.Column(db.Integer, default=50)
    status        = db.Column(db.String(12), default="PENDING")
    reject_reason = db.Column(db.String(200), default="")
    margin_req    = db.Column(db.Float, default=0.0)
    position_id   = db.Column(db.String(20))
    created_at    = db.Column(db.DateTime, default=utcnow)
    filled_at     = db.Column(db.DateTime)
    user          = db.relationship("User", back_populates="orders")
    def to_dict(self):
        return {"order_id":self.order_id,"symbol":self.symbol,"asset_type":self.asset_type,
                "order_type":self.order_type,"direction":self.direction,"lots":self.lots,
                "price":round(self.price or 0,6),"exec_price":round(self.exec_price or 0,6),
                "sl_price":round(self.sl_price,6),"tp_price":round(self.tp_price,6),
                "leverage":self.leverage,"status":self.status,"reject_reason":self.reject_reason,
                "margin_req":round(self.margin_req,2),"position_id":self.position_id,
                "created_at":self.created_at.isoformat() if self.created_at else None,
                "filled_at":self.filled_at.isoformat() if self.filled_at else None}

# ── Trade History ─────────────────────────────────────────────────────────────
class TradeHistory(db.Model):
    __tablename__  = "trade_history"
    id             = db.Column(db.Integer, primary_key=True)
    trade_id       = db.Column(db.String(20), unique=True, default=gid)
    user_id        = db.Column(db.Integer, db.ForeignKey("users.id"))
    pos_id         = db.Column(db.String(20))
    symbol         = db.Column(db.String(10))
    asset_type     = db.Column(db.String(10))
    direction      = db.Column(db.String(4))
    lots           = db.Column(db.Float)
    entry_price    = db.Column(db.Float)
    close_price    = db.Column(db.Float)
    sl_price       = db.Column(db.Float, default=0.0)
    tp_price       = db.Column(db.Float, default=0.0)
    leverage       = db.Column(db.Integer, default=50)
    pnl            = db.Column(db.Float)
    commission     = db.Column(db.Float, default=0.0)
    swap           = db.Column(db.Float, default=0.0)
    close_reason   = db.Column(db.String(20), default="MANUAL")
    duration_sec   = db.Column(db.Integer, default=0)
    opened_at      = db.Column(db.DateTime)
    closed_at      = db.Column(db.DateTime, default=utcnow)
    user           = db.relationship("User", back_populates="trades")
    def to_dict(self):
        return {"trade_id":self.trade_id,"symbol":self.symbol,"asset_type":self.asset_type,
                "direction":self.direction,"lots":self.lots,
                "entry_price":round(self.entry_price,6),"close_price":round(self.close_price,6),
                "pnl":round(self.pnl,2),"commission":round(self.commission,2),
                "swap":round(self.swap,2),"close_reason":self.close_reason,
                "leverage":self.leverage,"duration_sec":self.duration_sec,
                "opened_at":self.opened_at.isoformat() if self.opened_at else None,
                "closed_at":self.closed_at.isoformat() if self.closed_at else None}
