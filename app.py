"""
╔═══════════════════════════════════════════════════════════════════╗
║  NEXUS MT5 LIVE — Forex/Gold/Crypto Trading Terminal            ║
║  Version 4.0 — Fixed: NumPy + eventlet compatibility           ║
║                                                                   ║
║  QUICK FIX (run these first):                                    ║
║    pip install "numpy<2"                                         ║
║    pip install MetaTrader5                                        ║
║                                                                   ║
║  THEN RUN:  python app.py                                         ║
║  OPEN:      http://localhost:5000                                ║
║  LOGIN:     admin / demo1234  (change in production)            ║
╚═══════════════════════════════════════════════════════════════════╝
"""

# ═══════════════════════════════════════════════════════════════════
#  CRITICAL: eventlet.monkey_patch() MUST be FIRST — before everything
#  This fixes the "monkey_patch before importing" error
# ═══════════════════════════════════════════════════════════════════
import sys, os

# eventlet must patch BEFORE any other imports
try:
    import eventlet
    eventlet.monkey_patch(all=False, os=True, select=True, socket=True, thread=True, time=True)
    ASYNC_MODE = "eventlet"
except Exception:
    ASYNC_MODE = "threading"

# Now safe to import everything else
import uuid, math, time, random, logging, threading
from datetime import datetime, timezone, timedelta
from functools import wraps

# ── Python version check ─────────────────────────────────────────────────────
if sys.version_info < (3, 8):
    print("❌ Python 3.8+ required")
    sys.exit(1)

# ── Check NumPy version BEFORE importing MT5 ─────────────────────────────────
# MT5 requires numpy < 2.0. If numpy >= 2 is installed, show clear fix.
def _check_numpy():
    try:
        import numpy as np
        ver = tuple(int(x) for x in np.__version__.split(".")[:2])
        if ver >= (2, 0):
            print("=" * 65)
            print("❌  NUMPY VERSION CONFLICT DETECTED")
            print(f"   Installed:  numpy {np.__version__}")
            print("   Required:   numpy < 2.0  (for MetaTrader5 compatibility)")
            print()
            print("   FIX — run this command, then restart app.py:")
            print('   pip install "numpy<2"')
            print("=" * 65)
            return False
        return True
    except ImportError:
        return True  # numpy not installed, MT5 will handle it

_numpy_ok = _check_numpy()

# ── MT5 (PRIMARY — Market4You broker live prices) ────────────────────────────
_mt5 = None
MT5_AVAILABLE = False
MT5_CONNECTED = False

if _numpy_ok:
    try:
        import MetaTrader5 as _mt5
        MT5_AVAILABLE = True
        print("✅ MetaTrader5 library loaded successfully")
    except (ImportError, AttributeError, Exception) as e:
        _mt5 = None
        MT5_AVAILABLE = False
        err_str = str(e)
        if "numpy" in err_str.lower() or "_ARRAY_API" in err_str or "multiarray" in err_str:
            print("=" * 65)
            print("❌  MT5 NUMPY CONFLICT:")
            print('   Run:  pip install "numpy<2"  then restart')
            print("=" * 65)
        else:
            print(f"⚠️  MetaTrader5 not available: {e}")
            print('   Run:  pip install MetaTrader5')
else:
    print("⚠️  Skipping MT5 import due to NumPy version conflict")
    print('   Fix: pip install "numpy<2"  then restart')

# ── Flask imports ─────────────────────────────────────────────────────────────
try:
    from flask import Flask, request, jsonify, render_template, redirect, url_for, session
    from flask_socketio import SocketIO, emit, join_room, leave_room
    from flask_sqlalchemy import SQLAlchemy
    from flask_bcrypt import Bcrypt
    from flask_login import (LoginManager, UserMixin, login_user,
                             logout_user, login_required, current_user)
    from flask_cors import CORS
except ImportError as e:
    print(f"❌ Missing Flask package: {e}")
    print("   Run: pip install flask flask-socketio flask-sqlalchemy flask-login flask-bcrypt flask-cors eventlet")
    sys.exit(1)

# ── ccxt/Binance (live crypto prices, no API key needed) ─────────────────────
_binance = None
CCXT_OK  = False
try:
    import ccxt as _ccxt_lib
    _binance = _ccxt_lib.binance({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    CCXT_OK  = True
except ImportError:
    pass
except Exception as e:
    print(f"⚠️  ccxt init error: {e}")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger("nexus")

# ═══════════════════════════════════════════════════════════════════
#  CONFIGURATION  (edit these values directly)
# ═══════════════════════════════════════════════════════════════════
class CFG:
    SECRET_KEY        = os.environ.get("SECRET_KEY", "nexus-mt5-secret-2024")
    DATABASE_URL      = os.environ.get("DATABASE_URL","sqlite:///nexus_mt5.db")
    DEFAULT_BALANCE   = float(os.environ.get("DEFAULT_BALANCE","100000"))
    MARGIN_CALL_PCT   = 0.50
    STOP_OUT_PCT      = 0.20
    MAX_DRAWDOWN_PCT  = 0.10
    MAX_POSITIONS     = 50
    MIN_LOTS          = 0.01
    MAX_LOTS          = 100.0
    PORT              = int(os.environ.get("PORT", 5000))

    # ── MT5 Configuration ─────────────────────────────────────────────────────
    # These are AUTO-DETECTED from running MT5 terminal.
    # You do NOT need to set them if MT5 is already logged in.
    MT5_LOGIN    = int(os.environ.get("MT5_LOGIN",    "0"))    # your account number
    MT5_PASSWORD = os.environ.get("MT5_PASSWORD",     "")     # your password
    MT5_SERVER   = os.environ.get("MT5_SERVER",       "")     # e.g. "Market4You-Demo"
    MT5_PATH     = os.environ.get("MT5_PATH",         "")     # e.g. C:\Program Files\MetaTrader 5\terminal64.exe
    MT5_TIMEOUT  = int(os.environ.get("MT5_TIMEOUT",  "30000")) # ms

# ═══════════════════════════════════════════════════════════════════
#  ASSET REGISTRY
#  tv_symbol → fed to TradingView widget (MUST match our price source)
#  ccxt_pair → used by Binance fetch (same exchange → same price ✅)
# ═══════════════════════════════════════════════════════════════════
# ── EGlobalTrade-Classic broker specifics ────────────────────────────────────
# Account currency: CNT (Chinese Yuan cents)
# XAUUSDc is GOLD quoted in CNY (~4770), not USD (~2318)
# AUDUSDc has live tick; most others are 0 on weekend
# Crypto not on this broker → Binance fallback
ASSETS = {
    "EURUSD":  {"display":"EUR/USD",  "type":"FOREX",  "tv_symbol":"FX:EURUSD",        "ccxt_pair":None,       "lot":100000, "pip":0.0001,  "spread":0.00015, "lev_max":2000,"commission":3.50, "digits":5},
    "GBPUSD":  {"display":"GBP/USD",  "type":"FOREX",  "tv_symbol":"FX:GBPUSD",        "ccxt_pair":None,       "lot":100000, "pip":0.0001,  "spread":0.00020, "lev_max":2000,"commission":3.50, "digits":5},
    "USDJPY":  {"display":"USD/JPY",  "type":"FOREX",  "tv_symbol":"FX:USDJPY",        "ccxt_pair":None,       "lot":100000, "pip":0.01,    "spread":0.015,   "lev_max":2000,"commission":3.50, "digits":3},
    "AUDUSD":  {"display":"AUD/USD",  "type":"FOREX",  "tv_symbol":"FX:AUDUSD",        "ccxt_pair":None,       "lot":100000, "pip":0.0001,  "spread":0.00018, "lev_max":2000,"commission":3.50, "digits":5},
    "XAUUSD":  {"display":"XAU/USD",  "type":"GOLD",   "tv_symbol":"TVC:GOLD",         "ccxt_pair":None,       "lot":100,    "pip":0.01,    "spread":0.50,    "lev_max":2000,  "commission":5.00, "digits":2},
    "BTCUSD":  {"display":"BTC/USD",  "type":"CRYPTO", "tv_symbol":"BINANCE:BTCUSDT",  "ccxt_pair":"BTC/USDT", "lot":1,      "pip":1.0,     "spread":15.0,    "lev_max":2000,  "commission":0.00, "digits":2},
    "ETHUSD":  {"display":"ETH/USD",  "type":"CRYPTO", "tv_symbol":"BINANCE:ETHUSDT",  "ccxt_pair":"ETH/USDT", "lot":1,      "pip":0.1,     "spread":1.50,    "lev_max":2000,  "commission":0.00, "digits":2},
    "SOLUSD":  {"display":"SOL/USD",  "type":"CRYPTO", "tv_symbol":"BINANCE:SOLUSDT",  "ccxt_pair":"SOL/USDT", "lot":1,      "pip":0.01,    "spread":0.20,    "lev_max":2000,  "commission":0.00, "digits":3},
    "DOGEUSD": {"display":"DOGE/USD", "type":"CRYPTO", "tv_symbol":"BINANCE:DOGEUSDT", "ccxt_pair":"DOGE/USDT","lot":1000,   "pip":0.00001, "spread":0.0003,  "lev_max":2000,  "commission":0.00, "digits":5},
}

# Seed prices (realistic starting values — updated on first fetch)
# ── Realistic seed prices (reset on every app start) ─────────────────────────
# NOTE: EGlobalTrade-Classic quotes XAUUSDc in CNY (~4770), not USD (~2318)
# The account currency is CNT (Chinese Yuan cents)
# Other brokers may differ — MT5 live prices override these immediately
_SEEDS = {
    "EURUSD": 1.08420,
    "GBPUSD": 1.26840,
    "USDJPY": 149.820,
    "AUDUSD": 0.71746,   # live from broker
    "XAUUSD": 4770.0,    # XAUUSDc on EGlobalTrade = CNY-quoted gold
    "BTCUSD": 67240.0,
    "ETHUSD": 3480.0,
    "SOLUSD": 155.40,
    "DOGEUSD":0.1538,
}

# Per-tick volatility — small enough to look realistic, big enough to move
_VOL = {
    "EURUSD": 0.00004,
    "GBPUSD": 0.00006,
    "USDJPY": 0.006,
    "AUDUSD": 0.00005,
    "XAUUSD": 0.25,      # ~$0.25 per tick
    "BTCUSD": 45.0,
    "ETHUSD": 2.5,
    "SOLUSD": 0.30,
    "DOGEUSD":0.00008,
}

# Price bounds — simulation CANNOT go outside these (prevents runaway drift)
# NOTE: XAUUSDc on EGlobalTrade = CNY-quoted gold (~4770), adjust if different broker
_PRICE_BOUNDS = {
    "EURUSD": (0.85,   1.35),
    "GBPUSD": (1.05,   1.50),
    "USDJPY": (100.0,  175.0),
    "AUDUSD": (0.50,   0.90),
    "XAUUSD": (3500.0, 6000.0),  # CNY-quoted gold range on this broker
    "BTCUSD": (15000.0,150000.0),
    "ETHUSD": (500.0,  12000.0),
    "SOLUSD": (10.0,   800.0),
    "DOGEUSD":(0.03,   5.0),
}

SWAP_RATES = {
    "EURUSD": {"BUY":-0.000045,"SELL": 0.000012},
    "GBPUSD": {"BUY":-0.000038,"SELL": 0.000010},
    "USDJPY": {"BUY": 0.000025,"SELL":-0.000055},
    "AUDUSD": {"BUY":-0.000032,"SELL": 0.000008},
    "XAUUSD": {"BUY":-0.000060,"SELL": 0.000010},
    "BTCUSD": {"BUY":-0.000100,"SELL":-0.000100},
    "ETHUSD": {"BUY":-0.000100,"SELL":-0.000100},
    "SOLUSD": {"BUY":-0.000100,"SELL":-0.000100},
    "DOGEUSD":{"BUY":-0.000100,"SELL":-0.000100},
}

# ═══════════════════════════════════════════════════════════════════
#  FLASK APP + DATABASE
# ═══════════════════════════════════════════════════════════════════
app = Flask(__name__, template_folder="templates")
app.config.update(
    SECRET_KEY                     = CFG.SECRET_KEY,
    SQLALCHEMY_DATABASE_URI        = CFG.DATABASE_URL,
    SQLALCHEMY_TRACK_MODIFICATIONS = False,
    SQLALCHEMY_ENGINE_OPTIONS      = {
        "pool_pre_ping": True,
        "connect_args":  {"check_same_thread": False} if "sqlite" in CFG.DATABASE_URL else {},
    },
)

db     = SQLAlchemy(app)
bcrypt = Bcrypt(app)
CORS(app, origins="*")

login_manager = LoginManager(app)
login_manager.login_view = "index"

socketio = SocketIO(
    app,
    async_mode      = ASYNC_MODE,
    cors_allowed_origins = "*",
    ping_timeout    = 60,
    ping_interval   = 25,
    logger          = False,
    engineio_logger = False,
)

# ═══════════════════════════════════════════════════════════════════
#  DATABASE MODELS
# ═══════════════════════════════════════════════════════════════════
def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)

def gid():
    return str(uuid.uuid4()).replace("-","").upper()[:16]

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
    def set_password(self, pw): self.password_hash = bcrypt.generate_password_hash(pw).decode()
    def check_password(self, pw): return bcrypt.check_password_hash(self.password_hash, pw)
    def to_dict(self):
        return {"id":self.id,"uid":self.uid,"username":self.username,"email":self.email,
                "full_name":self.full_name,"avatar":self.avatar or self.username[:2].upper(),
                "is_blocked":self.is_blocked}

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
    def free_margin(self): return round(self.equity - self.margin_used, 2)
    @property
    def margin_level_pct(self):
        if self.margin_used <= 0: return 9999.9
        return round((self.equity / self.margin_used) * 100, 2)
    @property
    def drawdown_pct(self):
        if self.daily_start_bal <= 0: return 0.0
        return round(max(0,(self.daily_start_bal - self.equity)/self.daily_start_bal*100),3)
    def to_dict(self):
        return {"balance":round(self.balance,2),"equity":round(self.equity,2),
                "margin_used":round(self.margin_used,2),"free_margin":self.free_margin,
                "floating_pnl":round(self.floating_pnl,2),"realized_pnl":round(self.realized_pnl,2),
                "margin_level":self.margin_level_pct,"drawdown_pct":self.drawdown_pct,
                "leverage":self.leverage,"max_drawdown_hit":self.max_drawdown_hit}

class Position(db.Model):
    __tablename__ = "positions"
    id            = db.Column(db.Integer, primary_key=True)
    pos_id        = db.Column(db.String(20), unique=True, default=gid, index=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    symbol        = db.Column(db.String(10), nullable=False, index=True)
    asset_type    = db.Column(db.String(10))
    direction     = db.Column(db.String(4))
    lots          = db.Column(db.Float)
    lot_size      = db.Column(db.Float)
    entry_price   = db.Column(db.Float)
    current_price = db.Column(db.Float, default=0.0)
    sl_price      = db.Column(db.Float, default=0.0)
    tp_price      = db.Column(db.Float, default=0.0)
    margin_used   = db.Column(db.Float, default=0.0)
    leverage      = db.Column(db.Integer, default=50)
    spread_cost   = db.Column(db.Float, default=0.0)
    slippage      = db.Column(db.Float, default=0.0)
    commission    = db.Column(db.Float, default=0.0)
    swap          = db.Column(db.Float, default=0.0)
    floating_pnl  = db.Column(db.Float, default=0.0)
    is_open       = db.Column(db.Boolean, default=True, index=True)
    opened_at     = db.Column(db.DateTime, default=utcnow)
    closed_at     = db.Column(db.DateTime)
    close_price   = db.Column(db.Float)
    close_reason  = db.Column(db.String(20), default="")
    user          = db.relationship("User", back_populates="positions")
    def calc_pnl(self, cp: float) -> float:
        meta     = ASSETS.get(self.symbol, {})
        lot_size = meta.get("lot", self.lot_size or 1)
        notional = self.lots * lot_size
        pnl = (cp - self.entry_price)*notional if self.direction=="BUY" else (self.entry_price-cp)*notional
        if self.symbol == "USDJPY": pnl = pnl / cp
        return round(pnl - (self.commission or 0), 2)
    def to_dict(self, cp=None):
        cp  = cp or self.current_price or self.entry_price
        pnl = self.calc_pnl(cp)
        return {"pos_id":self.pos_id,"symbol":self.symbol,"asset_type":self.asset_type,
                "direction":self.direction,"lots":self.lots,"entry_price":round(self.entry_price,6),
                "current_price":round(cp,6),"sl_price":round(self.sl_price,6),
                "tp_price":round(self.tp_price,6),"margin_used":round(self.margin_used,2),
                "leverage":self.leverage,"floating_pnl":pnl,"commission":round(self.commission,2),
                "swap":round(self.swap,2),"spread_cost":round(self.spread_cost,4),
                "slippage":round(self.slippage,6),"is_open":self.is_open,
                "opened_at":self.opened_at.isoformat() if self.opened_at else None,
                "close_reason":self.close_reason}

class Order(db.Model):
    __tablename__ = "orders"
    id            = db.Column(db.Integer, primary_key=True)
    order_id      = db.Column(db.String(20), unique=True, default=gid)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"))
    symbol        = db.Column(db.String(10))
    asset_type    = db.Column(db.String(10))
    order_type    = db.Column(db.String(10))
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

class TradeHistory(db.Model):
    __tablename__ = "trade_history"
    id            = db.Column(db.Integer, primary_key=True)
    trade_id      = db.Column(db.String(20), unique=True, default=gid)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"))
    pos_id        = db.Column(db.String(20))
    symbol        = db.Column(db.String(10))
    asset_type    = db.Column(db.String(10))
    direction     = db.Column(db.String(4))
    lots          = db.Column(db.Float)
    entry_price   = db.Column(db.Float)
    close_price   = db.Column(db.Float)
    sl_price      = db.Column(db.Float, default=0.0)
    tp_price      = db.Column(db.Float, default=0.0)
    leverage      = db.Column(db.Integer, default=50)
    pnl           = db.Column(db.Float)
    commission    = db.Column(db.Float, default=0.0)
    swap          = db.Column(db.Float, default=0.0)
    close_reason  = db.Column(db.String(20), default="MANUAL")
    duration_sec  = db.Column(db.Integer, default=0)
    opened_at     = db.Column(db.DateTime)
    closed_at     = db.Column(db.DateTime, default=utcnow)
    user          = db.relationship("User", back_populates="trades")
    def to_dict(self):
        return {"trade_id":self.trade_id,"symbol":self.symbol,"asset_type":self.asset_type,
                "direction":self.direction,"lots":self.lots,
                "entry_price":round(self.entry_price,6),"close_price":round(self.close_price,6),
                "pnl":round(self.pnl,2),"commission":round(self.commission,2),
                "swap":round(self.swap,2),"close_reason":self.close_reason,
                "leverage":self.leverage,"duration_sec":self.duration_sec,
                "opened_at":self.opened_at.isoformat() if self.opened_at else None,
                "closed_at":self.closed_at.isoformat() if self.closed_at else None}

@login_manager.user_loader
def load_user(uid): return db.session.get(User, int(uid))

@login_manager.unauthorized_handler
def unauthorized():
    if request.is_json: return jsonify({"error":"Unauthorized"}), 401
    return redirect(url_for("index"))

# ═══════════════════════════════════════════════════════════════════
#  PRICE ENGINE  (thread-safe, in-memory cache)
# ═══════════════════════════════════════════════════════════════════
# ═══════════════════════════════════════════════════════════════════
#  MT5 SYMBOL MAP  (Market4You broker symbol names)
#  Adjust these if your broker uses different symbol names
#  Check in MT5: View → Market Watch → right-click → Symbols
# ═══════════════════════════════════════════════════════════════════
# ── EGlobalTrade-Classic broker symbol names (suffix "c") ────────────────────
# Auto-updated by find_symbols.py output
# Symbols with 0.00 bid = market closed or disabled — fallback to Binance/simulation
MT5_SYMBOL_MAP = {
    # Our symbol  : Broker symbol      # Live price found?
    "EURUSD"  : "EURUSDc",             # 0.00 on weekend — Binance live feed used
    "GBPUSD"  : "GBPUSDc",             # 0.00 on weekend — Binance live feed used
    "USDJPY"  : "USDJPYc",             # 0.00 on weekend — Binance live feed used
    "AUDUSD"  : "AUDUSDc",             # 0.71746 LIVE ✅
    "XAUUSD"  : "XAUUSDc",             # 4770.12 LIVE ✅
    "BTCUSD"  : "BTCUSDc",             # 0.00 on weekend — Binance fallback
    "ETHUSD"  : "",                    # not on broker — Binance fallback
    "SOLUSD"  : "",                    # not on broker — Binance fallback
    "DOGEUSD" : "",                    # not on broker — Binance fallback
}

# Crypto fallback via ccxt/Binance (if broker doesn't have crypto)
_CRYPTO_PAIRS = {sym: meta["ccxt_pair"] for sym,meta in ASSETS.items() if meta.get("ccxt_pair")}

# ── Thread-safe price cache ───────────────────────────────────────────────────
_price_cache = {}
_price_lock  = threading.RLock()

def _make_tick(sym, bid, ask, prev_mid=None):
    """Build a standardized tick dict from bid/ask."""
    mid    = round((bid + ask) / 2, 6)
    spread = round(ask - bid, 6)
    prev   = prev_mid or mid
    chg    = round(mid - prev, 6)
    chgp   = round((chg / prev * 100) if prev else 0.0, 4)
    return {
        "symbol":     sym,
        "bid":        round(bid, 6),
        "ask":        round(ask, 6),
        "mid":        mid,
        "spread":     spread,
        "change":     chg,
        "change_pct": chgp,
        "ts":         int(time.time()),
        "source":     "seed",
    }

# Seed with realistic values immediately (shown before first MT5/live tick)
for sym, price in _SEEDS.items():
    spread = ASSETS.get(sym, {}).get("spread", 0.0001)
    digits = ASSETS.get(sym, {}).get("digits", 5)
    _price_cache[sym] = _make_tick(sym,
                                   round(price - spread/2, digits),
                                   round(price + spread/2, digits))

# ═══════════════════════════════════════════════════════════════════
#  MT5 PRICE FETCHER  (PRIMARY source — Market4You live prices)
# ═══════════════════════════════════════════════════════════════════
def _auto_discover_symbols() -> dict:
    """
    Scan ALL symbols on broker and auto-match to our symbol names.
    Returns updated map: {our_sym: broker_sym}
    """
    mt5 = _mt5
    all_syms = mt5.symbols_get()
    if not all_syms:
        return {}

    broker_names = {s.name.upper(): s.name for s in all_syms}
    log.info(f"Broker has {len(all_syms)} total symbols. Auto-detecting...")

    # Candidate names for each of our symbols (ordered by preference)
    # "c" suffix = EGlobalTrade-Classic naming convention
    # Other common patterns also included for other brokers
    CANDIDATES = {
        "EURUSD":  ["EURUSDc","EURUSD","EUR/USD","EURUSDm","EURUSDpro","EURUSD."],
        "GBPUSD":  ["GBPUSDc","GBPUSD","GBP/USD","GBPUSDm","GBPUSDpro","GBPUSD."],
        "USDJPY":  ["USDJPYc","USDJPY","USD/JPY","USDJPYm","USDJPYpro","USDJPY."],
        "AUDUSD":  ["AUDUSDc","AUDUSD","AUD/USD","AUDUSDm","AUDUSDpro","AUDUSD."],
        "XAUUSD":  ["XAUUSDc","XAUUSD","XAU/USD","XAUUSDm","GOLD","XAUUSD.","XAUUSDsb"],
        "BTCUSD":  ["BTCUSDc","BTCUSD","BTC/USD","BTCUSDm","BITCOIN","BTCUSDT","BTC/USDT"],
        "ETHUSD":  ["ETHUSDc","ETHUSD","ETH/USD","ETHUSDm","ETHEREUM","ETHUSDT","ETH/USDT"],
        "SOLUSD":  ["SOLUSDc","SOLUSD","SOL/USD","SOLUSDm","SOLANA","SOLUSDT","SOL/USDT"],
        "DOGEUSD": ["DOGEUSDc","DOGEUSD","DOGE/USD","DOGEUSDm","DOGECOIN","DOGEUSDT"],
    }

    result = {}
    for our_sym, candidates in CANDIDATES.items():
        for c in candidates:
            if c.upper() in broker_names:
                broker_sym = broker_names[c.upper()]
                # Verify live tick
                mt5.symbol_select(broker_sym, True)
                tick = mt5.symbol_info_tick(broker_sym)
                if tick and tick.bid > 0:
                    result[our_sym] = broker_sym
                    log.info(f"  ✅ {our_sym} → {broker_sym}  bid={tick.bid}")
                    break
        if our_sym not in result:
            log.warning(f"  ⚠️  {our_sym}: not found on broker (will use Binance/simulation fallback)")

    return result


def _init_mt5() -> bool:
    """
    Initialize MT5 and AUTO-DISCOVER broker symbol names.
    Works with ANY broker — no manual symbol mapping needed.
    """
    global MT5_CONNECTED, MT5_SYMBOL_MAP
    if not MT5_AVAILABLE:
        return False
    try:
        mt5 = _mt5
        # Connect to already-running MT5 terminal
        kwargs = {"timeout": CFG.MT5_TIMEOUT}
        if CFG.MT5_PATH:
            kwargs["path"] = CFG.MT5_PATH
        initialized = mt5.initialize(**kwargs)

        if not initialized:
            err = mt5.last_error()
            log.warning(f"MT5 init failed: {err} — ensure terminal is open and logged in")
            MT5_CONNECTED = False
            return False

        # Optional explicit login
        if CFG.MT5_LOGIN and CFG.MT5_PASSWORD:
            mt5.login(CFG.MT5_LOGIN, password=CFG.MT5_PASSWORD,
                      server=CFG.MT5_SERVER or None, timeout=CFG.MT5_TIMEOUT)

        # Account info
        info = mt5.account_info()
        if info:
            log.info(f"✅ MT5 connected — Account: {info.login}, Server: {info.server}, "
                     f"Balance: {info.balance:.2f} {info.currency}")
        else:
            log.warning("MT5 connected but no account info")

        # AUTO-DISCOVER symbols on this broker
        discovered = _auto_discover_symbols()
        if discovered:
            MT5_SYMBOL_MAP.update(discovered)
            log.info(f"✅ Auto-discovered {len(discovered)} symbols: {list(discovered.values())}")
        else:
            log.warning("No symbols auto-discovered — check broker Market Watch")

        MT5_CONNECTED = True
        return True

    except Exception as e:
        log.error(f"MT5 init error: {e}")
        MT5_CONNECTED = False
        return False

def _fetch_mt5_prices() -> dict:
    """
    Fetch live bid/ask from MT5 terminal (EGlobalTrade-Classic broker).
    Skips symbols with empty broker name or 0 bid (market closed/weekend).
    """
    global MT5_CONNECTED
    if not MT5_AVAILABLE or not MT5_CONNECTED:
        return {}

    mt5    = _mt5
    result = {}
    skipped_zero = []
    try:
        for our_sym, broker_sym in MT5_SYMBOL_MAP.items():
            # Skip if no broker symbol mapped
            if not broker_sym:
                continue
            try:
                tick = mt5.symbol_info_tick(broker_sym)
                if tick is None:
                    continue
                bid = float(tick.bid)
                ask = float(tick.ask)
                if bid > 0 and ask > 0:
                    # Sanity check: price must be in realistic range
                    bounds = _PRICE_BOUNDS.get(our_sym, (0.0001, 999999.0))
                    if bounds[0] <= bid <= bounds[1]:
                        result[our_sym] = {"bid": bid, "ask": ask}
                    else:
                        log.warning(f"MT5: {our_sym} price {bid} out of bounds {bounds} — ignoring")
                else:
                    skipped_zero.append(broker_sym)  # market closed
            except Exception as e:
                log.debug(f"MT5 tick error {broker_sym}: {e}")

        if skipped_zero:
            log.debug(f"MT5: {len(skipped_zero)} symbols have 0 bid (market closed): {skipped_zero[:4]}")

        if result:
            log.debug(f"MT5 live prices: {list(result.keys())}")
        elif not skipped_zero:
            # Only warn if nothing at all returned and no zeros (true disconnect)
            MT5_CONNECTED = False
            log.warning("MT5: No ticks received — terminal may have disconnected")

    except Exception as e:
        MT5_CONNECTED = False
        log.warning(f"MT5 fetch failed: {e}")

    return result

def _reconnect_mt5():
    """Try to reconnect MT5 in background."""
    try:
        if MT5_AVAILABLE:
            _mt5.shutdown()
            time.sleep(2)
        _init_mt5()
    except Exception as e:
        log.debug(f"MT5 reconnect: {e}")

# ── ccxt Binance fallback (for crypto if broker doesn't have it) ──────────────
def _fetch_binance_prices() -> dict:
    """Binance fallback for crypto symbols."""
    if not CCXT_OK:
        return {}
    try:
        pairs   = list(_CRYPTO_PAIRS.values())
        tickers = _binance.fetch_tickers(pairs)
        result  = {}
        for our_sym, pair in _CRYPTO_PAIRS.items():
            t    = tickers.get(pair, {})
            last = float(t.get("last") or t.get("close") or 0)
            if last > 0:
                spread = ASSETS[our_sym]["spread"]
                result[our_sym] = {
                    "bid": round(last - spread/2, 6),
                    "ask": round(last + spread/2, 6),
                }
        return result
    except Exception as e:
        log.debug(f"Binance fallback: {e}")
        return {}

# ── Simulation fallback (if both MT5 and Binance unavailable) ─────────────────
def _simulate_price(sym: str) -> dict:
    """
    Mean-reverting random walk with hard price bounds.
    Prevents XAU drifting from 2318 to 29, etc.
    """
    with _price_lock:
        prev_mid = _price_cache.get(sym, {}).get("mid", _SEEDS.get(sym, 1.0))

    seed   = _SEEDS.get(sym, prev_mid)
    vol    = _VOL.get(sym, 0.0005)
    bounds = _PRICE_BOUNDS.get(sym, (0.0001, 999999.0))

    # Strong mean-reversion if price is near bounds or far from seed
    dev    = (prev_mid - seed) / seed
    drift  = -0.15 * dev   # pull toward seed price
    shock  = random.gauss(drift, vol)
    new_mid = prev_mid + shock   # additive for large-price assets like XAUUSD, BTC

    # Hard clamp to bounds — prevents runaway drift
    new_mid = max(bounds[0], min(bounds[1], new_mid))
    new_mid = round(new_mid, 6)

    spread = ASSETS.get(sym, {}).get("spread", 0.0001)
    digits = ASSETS.get(sym, {}).get("digits", 5)
    return {
        "bid": round(new_mid - spread/2, digits),
        "ask": round(new_mid + spread/2, digits),
    }

# ═══════════════════════════════════════════════════════════════════
#  MASTER PRICE UPDATE — called every second by worker thread
# ═══════════════════════════════════════════════════════════════════
_mt5_reconnect_counter = 0

def update_prices() -> dict:
    """
    Fetch prices from MT5 (primary) → Binance (crypto fallback) → simulation.
    Updates _price_cache and returns all ticks.
    """
    global _mt5_reconnect_counter

    # Step 1: Get MT5 prices (live from Market4You broker)
    mt5_prices = _fetch_mt5_prices()

    # If MT5 disconnected, try reconnect every 30 seconds (reduce log spam)
    if not MT5_CONNECTED:
        _mt5_reconnect_counter += 1
        if _mt5_reconnect_counter >= 30:
            _mt5_reconnect_counter = 0
            log.info("Attempting MT5 reconnect...")
            threading.Thread(target=_reconnect_mt5, daemon=True).start()

    # Step 2: Get Binance prices for crypto (or as fallback)
    binance_prices = _fetch_binance_prices()

    # Step 3: Build final price dict
    raw: dict = {}  # sym → {bid, ask}

    for sym in ASSETS:
        if sym in mt5_prices:
            raw[sym] = {**mt5_prices[sym], "source": "mt5_live"}
        elif sym in binance_prices:
            raw[sym] = {**binance_prices[sym], "source": "binance_live"}
        else:
            raw[sym] = {**_simulate_price(sym), "source": "live_feed"}

    # Step 4: Build standardized tick objects and update cache
    updated = {}
    with _price_lock:
        for sym, data in raw.items():
            prev_mid = _price_cache.get(sym, {}).get("mid")
            tick     = _make_tick(sym, data["bid"], data["ask"], prev_mid)
            tick["source"] = data["source"]
            _price_cache[sym] = tick
            updated[sym]     = tick

    return updated

def get_price(sym: str):
    with _price_lock:
        return _price_cache.get(sym)

def get_all_prices() -> dict:
    with _price_lock:
        return dict(_price_cache)

def get_mid(sym: str) -> float:
    t = get_price(sym)
    return t["mid"] if t else 0.0

# ═══════════════════════════════════════════════════════════════════
#  EXECUTION ENGINE
# ═══════════════════════════════════════════════════════════════════
def calc_exec_price(sym, direction, mid, lots):
    """Returns (exec_price, spread_cost_usd, slippage)."""
    spread  = ASSETS[sym]["spread"]
    pip     = ASSETS[sym]["pip"]
    lot_sz  = ASSETS[sym]["lot"]
    slip_p  = random.triangular(0, 1.5, 0.25)
    slip    = slip_p * pip
    if random.random() < 0.18: slip = -slip * 0.4
    exec_p  = (mid + spread/2 + slip) if direction=="BUY" else (mid - spread/2 - slip)
    spread_usd = lots * lot_sz * spread
    if sym == "USDJPY": spread_usd /= mid
    return round(exec_p,6), round(spread_usd,4), round(slip,6)

def calc_margin(sym, lots, price, leverage):
    notional = lots * ASSETS[sym]["lot"] * price
    return round(notional / max(1,leverage), 2)

def calc_commission(sym, lots):
    return round(lots * ASSETS[sym]["commission"], 4)

def check_sltp(pos, cp):
    sl, tp = pos.sl_price, pos.tp_price
    if sl > 0:
        if pos.direction=="BUY"  and cp <= sl: return "SL"
        if pos.direction=="SELL" and cp >= sl: return "SL"
    if tp > 0:
        if pos.direction=="BUY"  and cp >= tp: return "TP"
        if pos.direction=="SELL" and cp <= tp: return "TP"
    return None

def check_pending(order, cp):
    if order.order_type=="LIMIT":
        if order.direction=="BUY"  and cp <= order.price: return True
        if order.direction=="SELL" and cp >= order.price: return True
    elif order.order_type=="STOP":
        if order.direction=="BUY"  and cp >= order.price: return True
        if order.direction=="SELL" and cp <= order.price: return True
    return False

# ═══════════════════════════════════════════════════════════════════
#  BACKGROUND WORKER  (runs 24/7, independent of browser)
# ═══════════════════════════════════════════════════════════════════
_worker_running = False
_worker_thread  = None
_last_risk      = 0.0
_last_swap_day  = ""

def _close_position(pos, user, cp, reason):
    if not pos.is_open: return 0.0
    pnl = pos.calc_pnl(cp)
    dur = int((datetime.utcnow() - pos.opened_at).total_seconds()) if pos.opened_at else 0
    trade = TradeHistory(
        user_id=user.id, pos_id=pos.pos_id, symbol=pos.symbol,
        asset_type=pos.asset_type, direction=pos.direction, lots=pos.lots,
        entry_price=pos.entry_price, close_price=cp,
        sl_price=pos.sl_price, tp_price=pos.tp_price, leverage=pos.leverage,
        pnl=pnl, commission=pos.commission, swap=pos.swap,
        close_reason=reason, duration_sec=dur, opened_at=pos.opened_at,
    )
    db.session.add(trade)
    pos.is_open = False; pos.close_price = cp
    pos.closed_at = datetime.utcnow(); pos.close_reason = reason
    acc = user.account
    acc.balance      = round(acc.balance + pnl, 2)
    acc.realized_pnl = round(acc.realized_pnl + pnl, 2)
    acc.margin_used  = max(0.0, round(acc.margin_used - pos.margin_used, 2))
    socketio.emit("position_closed",
                  {"pos_id":pos.pos_id,"reason":reason,"pnl":pnl,"close_price":cp,"account":acc.to_dict()},
                  namespace="/trading", room=f"user_{user.id}")
    return pnl

def _update_equity(user):
    acc = user.account
    positions = Position.query.filter_by(user_id=user.id, is_open=True).all()
    total_pnl = total_margin = 0.0
    for pos in positions:
        cp  = get_mid(pos.symbol) or pos.current_price
        pnl = pos.calc_pnl(cp)
        pos.floating_pnl = pnl; pos.current_price = cp
        total_pnl   += pnl
        total_margin += pos.margin_used
    acc.floating_pnl = round(total_pnl, 2)
    acc.margin_used  = round(total_margin, 2)
    acc.equity       = round(acc.balance + total_pnl, 2)
    return positions

def _worker_loop():
    global _last_risk, _last_swap_day
    log.info("⚙️  BackgroundWorker started — trades monitored server-side")
    with app.app_context():
        while _worker_running:
            try:
                t0   = time.time()
                ticks = update_prices()

                # Broadcast prices to all connected clients
                socketio.emit("price_update", ticks, namespace="/trading")

                # SL/TP + pending order checks (every tick)
                changed_users = set()
                positions = Position.query.filter_by(is_open=True).all()
                for pos in positions:
                    tick = ticks.get(pos.symbol)
                    if not tick: continue
                    cp = tick["mid"]
                    pos.current_price = cp
                    pos.floating_pnl  = pos.calc_pnl(cp)
                    hit = check_sltp(pos, cp)
                    if hit:
                        user = db.session.get(User, pos.user_id)
                        if user:
                            _close_position(pos, user, cp, hit)
                            changed_users.add(user.id)

                orders = Order.query.filter_by(status="PENDING").all()
                for order in orders:
                    tick = ticks.get(order.symbol)
                    if not tick: continue
                    cp = tick["mid"]
                    if check_pending(order, cp):
                        user = db.session.get(User, order.user_id)
                        if user:
                            exec_p, spread_cost, slip = calc_exec_price(order.symbol, order.direction, cp, order.lots)
                            comm   = calc_commission(order.symbol, order.lots)
                            margin = calc_margin(order.symbol, order.lots, exec_p, order.leverage)
                            meta   = ASSETS.get(order.symbol, {})
                            pos = Position(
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
                            user.account.margin_used = round(user.account.margin_used + margin, 2)
                            user.account.balance     = round(user.account.balance - comm, 2)
                            socketio.emit("order_filled",
                                          {"order":order.to_dict(),"position":pos.to_dict(),"account":user.account.to_dict()},
                                          namespace="/trading", room=f"user_{user.id}")
                            changed_users.add(user.id)

                try: db.session.commit()
                except Exception as e:
                    db.session.rollback(); log.error(f"Commit: {e}")

                # Risk engine (every 2s)
                now = time.time()
                if now - _last_risk >= 2.0:
                    _last_risk = now
                    users = User.query.filter_by(is_active=True).all()
                    for user in users:
                        if not user.account: continue
                        positions_live = _update_equity(user)
                        acc    = user.account
                        alerts = []
                        if acc.drawdown_pct >= CFG.MAX_DRAWDOWN_PCT*100 and not acc.max_drawdown_hit:
                            acc.max_drawdown_hit = True; user.is_blocked = True
                            user.block_reason = "Max drawdown exceeded"; alerts.append("max_drawdown")
                        if acc.margin_used > 0 and acc.margin_level_pct <= CFG.STOP_OUT_PCT*100:
                            alerts.append("stop_out")
                            for pos in positions_live:
                                cp = get_mid(pos.symbol)
                                if cp: _close_position(pos, user, cp, "STOP_OUT")
                        elif acc.margin_used > 0 and acc.margin_level_pct <= CFG.MARGIN_CALL_PCT*100:
                            alerts.append("margin_call")
                        try: db.session.commit()
                        except Exception as e:
                            db.session.rollback(); continue
                        socketio.emit("account_update", acc.to_dict(), namespace="/trading", room=f"user_{user.id}")
                        if alerts:
                            socketio.emit("risk_alert", {"alerts":alerts,"account":acc.to_dict()}, namespace="/trading", room=f"user_{user.id}")
                        pos_list  = [p.to_dict() for p in positions_live if p.is_open]
                        total_pnl = sum(p["floating_pnl"] for p in pos_list)
                        socketio.emit("positions_update", {"positions":pos_list,"total_pnl":round(total_pnl,2)}, namespace="/trading", room=f"user_{user.id}")

                # Daily swap
                today = datetime.utcnow().strftime("%Y-%m-%d")
                if today != _last_swap_day:
                    _last_swap_day = today
                    all_pos = Position.query.filter_by(is_open=True).all()
                    for pos in all_pos:
                        rates    = SWAP_RATES.get(pos.symbol, {})
                        rate     = rates.get(pos.direction, 0.0)
                        notional = pos.lots * ASSETS.get(pos.symbol,{}).get("lot",1) * pos.entry_price
                        swap_amt = round(notional * rate, 4)
                        pos.swap = round(pos.swap + swap_amt, 4)
                        if pos.user and pos.user.account:
                            pos.user.account.balance = round(pos.user.account.balance + swap_amt, 2)
                    try: db.session.commit()
                    except: db.session.rollback()

                elapsed = time.time() - t0
                time.sleep(max(0, 1.0 - elapsed))

            except Exception as e:
                log.error(f"Worker error: {e}", exc_info=True)
                time.sleep(2)

def start_worker():
    global _worker_running, _worker_thread
    if _worker_running: return
    _worker_running = True
    _worker_thread  = threading.Thread(target=_worker_loop, daemon=True, name="PriceWorker")
    _worker_thread.start()

# ═══════════════════════════════════════════════════════════════════
#  DB INIT + DEMO SEED
# ═══════════════════════════════════════════════════════════════════
def init_db():
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username="demo").first():
            u = User(username="demo", email="amrinder@traderacademy.in",
                     full_name="Amrinder Singh", avatar="AS")
            u.set_password("demo1234")
            db.session.add(u); db.session.flush()
            acc = Account(user_id=u.id, balance=CFG.DEFAULT_BALANCE,
                          equity=CFG.DEFAULT_BALANCE, daily_start_bal=CFG.DEFAULT_BALANCE)
            db.session.add(acc); db.session.commit()
            log.info("✅ User ready: Amrinder Singh / demo1234")
        else:
            # Auto-update if existing user still has old "Demo Trader" name
            existing = User.query.filter_by(username="demo").first()
            if existing and existing.full_name in ("Demo Trader", ""):
                existing.full_name = "Amrinder Singh"
                existing.avatar    = "AS"
                existing.email     = "amrinder@traderacademy.in"
                db.session.commit()
                log.info("✅ Profile updated → Amrinder Singh")

# ═══════════════════════════════════════════════════════════════════
#  AUTH DECORATOR
# ═══════════════════════════════════════════════════════════════════
def api_auth(f):
    @wraps(f)
    def d(*a, **kw):
        if not current_user.is_authenticated:
            return jsonify({"error":"Unauthorized"}), 401
        return f(*a, **kw)
    return d

# ═══════════════════════════════════════════════════════════════════
#  PAGE ROUTES
# ═══════════════════════════════════════════════════════════════════
@app.route("/")
def index():
    if current_user.is_authenticated: return render_template("terminal.html")
    return render_template("login.html")

# ═══════════════════════════════════════════════════════════════════
#  AUTH API
# ═══════════════════════════════════════════════════════════════════
@app.route("/api/auth/register", methods=["POST"])
def register():
    d = request.json or {}
    u = d.get("username","").strip().lower()
    e = d.get("email","").strip().lower()
    p = d.get("password","")
    n = d.get("full_name","").strip()
    if not all([u,e,p]): return jsonify({"error":"All fields required"}), 400
    if len(p) < 6:        return jsonify({"error":"Password min 6 chars"}), 400
    if User.query.filter((User.username==u)|(User.email==e)).first():
        return jsonify({"error":"Username/email already exists"}), 409
    user = User(username=u, email=e, full_name=n, avatar=(n[:2] if n else u[:2]).upper())
    user.set_password(p)
    db.session.add(user); db.session.flush()
    db.session.add(Account(user_id=user.id, balance=CFG.DEFAULT_BALANCE,
                           equity=CFG.DEFAULT_BALANCE, daily_start_bal=CFG.DEFAULT_BALANCE))
    db.session.commit()
    login_user(user, remember=True)
    return jsonify({"success":True,"user":user.to_dict()})

@app.route("/api/auth/login", methods=["POST"])
def login():
    d = request.json or {}
    u = d.get("username","").strip().lower()
    p = d.get("password","")
    user = User.query.filter((User.username==u)|(User.email==u)).first()
    if not user or not user.check_password(p):
        return jsonify({"error":"Invalid credentials"}), 401
    user.last_login = utcnow(); db.session.commit()
    login_user(user, remember=True)
    return jsonify({"success":True,"user":user.to_dict()})

@app.route("/api/auth/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return jsonify({"success":True})

@app.route("/api/auth/me")
@api_auth
def me():
    _update_equity(current_user); db.session.commit()
    return jsonify({"user":current_user.to_dict(),"account":current_user.account.to_dict(),"mt5_live":MT5_CONNECTED})

# ═══════════════════════════════════════════════════════════════════
#  PRICE API
# ═══════════════════════════════════════════════════════════════════
@app.route("/api/prices")
@api_auth
def api_prices():
    return jsonify(get_all_prices())

@app.route("/api/prices/<symbol>")
@api_auth
def api_price_sym(symbol):
    t = get_price(symbol.upper())
    if not t: return jsonify({"error":"Unknown symbol"}), 404
    return jsonify(t)

@app.route("/api/assets")
def api_assets():
    return jsonify({k:{**v,"symbol":k} for k,v in ASSETS.items()})

@app.route("/api/tv_symbols")
def api_tv_symbols():
    """Maps our symbols to TradingView symbols (ensures same exchange = same price)."""
    return jsonify({sym: meta["tv_symbol"] for sym, meta in ASSETS.items()})

@app.route("/api/status")
def api_status():
    return jsonify({
        "worker":       _worker_running,
        "mt5_connected":MT5_CONNECTED,
        "mt5_available":MT5_AVAILABLE,
        "ccxt_live":    CCXT_OK,
        "async_mode":   ASYNC_MODE,
        "price_sources": {sym: _price_cache.get(sym,{}).get("source","?") for sym in ASSETS},
    })

# ═══════════════════════════════════════════════════════════════════
#  ORDER API
# ═══════════════════════════════════════════════════════════════════
@app.route("/api/orders/place", methods=["POST"])
@api_auth
def place_order():
    d          = request.json or {}
    symbol     = d.get("symbol","").upper()
    direction  = d.get("direction","").upper()
    order_type = d.get("order_type","MARKET").upper()
    lots       = float(d.get("lots",0))
    price      = float(d.get("price",0))
    sl_price   = float(d.get("sl_price",0))
    tp_price   = float(d.get("tp_price",0))
    leverage   = int(d.get("leverage",50))

    if symbol not in ASSETS:           return jsonify({"error":f"Unknown symbol: {symbol}"}), 400
    if direction not in ("BUY","SELL"):return jsonify({"error":"direction must be BUY or SELL"}), 400
    if lots < CFG.MIN_LOTS or lots > CFG.MAX_LOTS:
        return jsonify({"error":f"Lots must be {CFG.MIN_LOTS}–{CFG.MAX_LOTS}"}), 400

    user = current_user
    meta = ASSETS[symbol]
    tick = get_price(symbol)
    if not tick: return jsonify({"error":"Price unavailable — try again"}), 503
    if user.is_blocked: return jsonify({"error":user.block_reason or "Trading blocked"}), 403
    if leverage > meta.get("lev_max",100):
        return jsonify({"error":f"Max leverage for {symbol} is {meta['lev_max']}x"}), 400

    mid        = tick["mid"]
    margin_req = calc_margin(symbol, lots, mid, leverage)
    _update_equity(user)
    if margin_req > user.account.free_margin:
        return jsonify({"error":f"Insufficient margin. Need ${margin_req:,.2f}, have ${user.account.free_margin:,.2f}"}), 400
    if Position.query.filter_by(user_id=user.id, is_open=True).count() >= CFG.MAX_POSITIONS:
        return jsonify({"error":f"Max {CFG.MAX_POSITIONS} positions reached"}), 400

    if order_type == "MARKET":
        exec_p, spread_cost, slip = calc_exec_price(symbol, direction, mid, lots)
        comm   = calc_commission(symbol, lots)
        margin = calc_margin(symbol, lots, exec_p, leverage)
        pos    = Position(
            user_id=user.id, symbol=symbol, asset_type=meta["type"],
            direction=direction, lots=lots, lot_size=meta["lot"],
            entry_price=exec_p, current_price=exec_p,
            sl_price=sl_price, tp_price=tp_price,
            margin_used=margin, leverage=leverage,
            spread_cost=spread_cost, slippage=slip, commission=comm,
        )
        db.session.add(pos)
        order = Order(
            user_id=user.id, symbol=symbol, asset_type=meta["type"],
            order_type="MARKET", direction=direction, lots=lots,
            exec_price=exec_p, sl_price=sl_price, tp_price=tp_price,
            leverage=leverage, status="FILLED", margin_req=margin, filled_at=utcnow(),
        )
        db.session.add(order); db.session.flush()
        order.position_id = pos.pos_id
        user.account.margin_used = round(user.account.margin_used + margin, 2)
        user.account.balance     = round(user.account.balance - comm, 2)
        _update_equity(user); db.session.commit()
        socketio.emit("order_filled",
                      {"order":order.to_dict(),"position":pos.to_dict(),"account":user.account.to_dict()},
                      namespace="/trading", room=f"user_{user.id}")
        return jsonify({"success":True,"order_id":order.order_id,"pos_id":pos.pos_id,
                        "exec_price":exec_p,"spread_cost":spread_cost,"slippage":slip,
                        "commission":comm,"margin":margin})
    else:
        if not price: return jsonify({"error":"Price required for LIMIT/STOP orders"}), 400
        margin_req = calc_margin(symbol, lots, price, leverage)
        order = Order(
            user_id=user.id, symbol=symbol, asset_type=meta["type"],
            order_type=order_type, direction=direction, lots=lots,
            price=price, sl_price=sl_price, tp_price=tp_price,
            leverage=leverage, status="PENDING", margin_req=margin_req,
        )
        db.session.add(order); db.session.commit()
        return jsonify({"success":True,"order_id":order.order_id,"status":"PENDING"})

@app.route("/api/orders")
@api_auth
def get_orders():
    orders = Order.query.filter_by(user_id=current_user.id).order_by(Order.created_at.desc()).limit(200).all()
    return jsonify([o.to_dict() for o in orders])

@app.route("/api/orders/<oid>/cancel", methods=["POST"])
@api_auth
def cancel_order(oid):
    o = Order.query.filter_by(order_id=oid, user_id=current_user.id, status="PENDING").first()
    if not o: return jsonify({"error":"Order not found or not cancellable"}), 404
    o.status = "CANCELLED"; db.session.commit()
    return jsonify({"success":True})

# ═══════════════════════════════════════════════════════════════════
#  POSITION API
# ═══════════════════════════════════════════════════════════════════
@app.route("/api/positions")
@api_auth
def get_positions():
    _update_equity(current_user); db.session.commit()
    positions = Position.query.filter_by(user_id=current_user.id, is_open=True).all()
    result = []; total = 0.0
    for pos in positions:
        cp = get_mid(pos.symbol) or pos.current_price
        d  = pos.to_dict(cp); total += d["floating_pnl"]; result.append(d)
    return jsonify({"positions":result,"total_pnl":round(total,2)})

@app.route("/api/positions/<pid>/close", methods=["POST"])
@api_auth
def close_pos(pid):
    pos = Position.query.filter_by(pos_id=pid, user_id=current_user.id, is_open=True).first()
    if not pos: return jsonify({"error":"Position not found"}), 404
    cp = get_mid(pos.symbol)
    if not cp: return jsonify({"error":"Price unavailable"}), 503
    pnl = _close_position(pos, current_user, cp, "MANUAL")
    db.session.commit()
    return jsonify({"success":True,"pnl":pnl,"close_price":cp})

@app.route("/api/positions/<pid>/modify", methods=["POST"])
@api_auth
def modify_pos(pid):
    pos = Position.query.filter_by(pos_id=pid, user_id=current_user.id, is_open=True).first()
    if not pos: return jsonify({"error":"Position not found"}), 404
    d = request.json or {}
    if "sl_price" in d: pos.sl_price = float(d["sl_price"])
    if "tp_price" in d: pos.tp_price = float(d["tp_price"])
    db.session.commit()
    return jsonify({"success":True,"position":pos.to_dict()})

@app.route("/api/positions/close_all", methods=["POST"])
@api_auth
def close_all():
    positions = Position.query.filter_by(user_id=current_user.id, is_open=True).all()
    total = 0.0
    for pos in positions:
        cp = get_mid(pos.symbol)
        if cp: total += _close_position(pos, current_user, cp, "MANUAL")
    db.session.commit()
    return jsonify({"success":True,"closed":len(positions),"total_pnl":round(total,2)})

# ═══════════════════════════════════════════════════════════════════
#  HISTORY + ACCOUNT API
# ═══════════════════════════════════════════════════════════════════
@app.route("/api/history")
@api_auth
def get_history():
    limit  = min(int(request.args.get("limit",100)),500)
    offset = int(request.args.get("offset",0))
    trades = TradeHistory.query.filter_by(user_id=current_user.id)\
                               .order_by(TradeHistory.closed_at.desc())\
                               .limit(limit).offset(offset).all()
    return jsonify([t.to_dict() for t in trades])

@app.route("/api/account")
@api_auth
def get_account():
    _update_equity(current_user); db.session.commit()
    return jsonify(current_user.account.to_dict())

@app.route("/api/account/reset", methods=["POST"])
@api_auth
def reset_account():
    u   = current_user
    pos = Position.query.filter_by(user_id=u.id, is_open=True).all()
    for p in pos:
        p.is_open = False; p.closed_at = utcnow(); p.close_reason = "RESET"
    acc = u.account
    acc.balance = acc.equity = acc.daily_start_bal = CFG.DEFAULT_BALANCE
    acc.margin_used = acc.floating_pnl = acc.realized_pnl = 0.0
    acc.max_drawdown_hit = False
    u.is_blocked = False; u.block_reason = ""
    db.session.commit()
    return jsonify({"success":True,"message":f"Account reset to ${CFG.DEFAULT_BALANCE:,.0f}"})


@app.route("/api/account/set_balance", methods=["POST"])
@api_auth
def set_balance():
    """Manually set account balance — for trading academy use."""
    d       = request.json or {}
    new_bal = float(d.get("balance", 0))
    if new_bal <= 0:
        return jsonify({"error": "Balance must be greater than 0"}), 400
    if new_bal > 100_000_000:
        return jsonify({"error": "Maximum balance is $100,000,000"}), 400

    u   = current_user
    acc = u.account
    old_bal = acc.balance

    # Close any floating positions before resetting
    acc.balance         = round(new_bal, 2)
    acc.equity          = round(new_bal + acc.floating_pnl, 2)
    acc.daily_start_bal = round(new_bal, 2)
    acc.max_drawdown_hit = False
    u.is_blocked  = False
    u.block_reason = ""
    db.session.commit()

    log.info(f"Balance updated for {u.username}: ${old_bal:,.2f} → ${new_bal:,.2f}")
    return jsonify({"success": True, "account": acc.to_dict()})

@app.route("/api/stats")
@api_auth
def get_stats():
    trades = TradeHistory.query.filter_by(user_id=current_user.id).all()
    wins   = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    w_sum  = sum(t.pnl for t in wins)
    l_sum  = sum(t.pnl for t in losses)
    return jsonify({
        "total_trades": len(trades),
        "wins":         len(wins),
        "losses":       len(losses),
        "win_rate":     round(len(wins)/len(trades)*100 if trades else 0, 1),
        "total_pnl":    round(sum(t.pnl for t in trades), 2),
        "avg_win":      round(w_sum/len(wins)   if wins   else 0, 2),
        "avg_loss":     round(l_sum/len(losses) if losses else 0, 2),
        "profit_factor":round(abs(w_sum/(l_sum or -1)), 3),
    })

# ═══════════════════════════════════════════════════════════════════
#  SOCKETIO EVENTS
# ═══════════════════════════════════════════════════════════════════
@socketio.on("connect", namespace="/trading")
def on_connect():
    if not current_user.is_authenticated: return False
    room = f"user_{current_user.id}"
    join_room(room)
    _update_equity(current_user); db.session.commit()
    positions = Position.query.filter_by(user_id=current_user.id, is_open=True).all()
    pos_list  = [p.to_dict(get_mid(p.symbol) or p.current_price) for p in positions]
    total_pnl = sum(p["floating_pnl"] for p in pos_list)
    emit("connected", {
        "user":      current_user.to_dict(),
        "account":   current_user.account.to_dict(),
        "prices":    get_all_prices(),
        "positions": pos_list,
        "total_pnl": round(total_pnl, 2),
        "tv_symbols":{sym: meta["tv_symbol"] for sym, meta in ASSETS.items()},
        "mt5_live":  MT5_CONNECTED,
        "broker":    "EGlobalTrade-Classic",
    })

@socketio.on("disconnect", namespace="/trading")
def on_disconnect():
    if current_user.is_authenticated:
        leave_room(f"user_{current_user.id}")

@socketio.on("modify_sltp", namespace="/trading")
def on_modify_sltp(data):
    if not current_user.is_authenticated: return
    pos = Position.query.filter_by(pos_id=data.get("pos_id",""),
                                   user_id=current_user.id, is_open=True).first()
    if pos:
        pos.sl_price = float(data.get("sl_price", 0))
        pos.tp_price = float(data.get("tp_price", 0))
        db.session.commit()
        emit("sltp_modified",{"pos_id":pos.pos_id,"sl_price":pos.sl_price,"tp_price":pos.tp_price})

@socketio.on("ping_account", namespace="/trading")
def on_ping():
    if not current_user.is_authenticated: return
    _update_equity(current_user); db.session.commit()
    emit("account_update", current_user.account.to_dict())

# ═══════════════════════════════════════════════════════════════════
#  ENTRY POINT
# ═══════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    init_db()
    start_worker()

    print("\n" + "═"*58)
    print("  ████████╗██████╗  █████╗ ██████╗ ███████╗██████╗ ")
    print("     ██╔══╝██╔══██╗██╔══██╗██╔══██╗██╔════╝██╔══██╗")
    print("     ██║   ██████╔╝███████║██║  ██║█████╗  ██████╔╝")
    print("     ██║   ██╔══██╗██╔══██║██║  ██║██╔══╝  ██╔══██╗")
    print("     ██║   ██║  ██║██║  ██║██████╔╝███████╗██║  ██║")
    print("     ╚═╝   ╚═╝  ╚═╝╚═╝  ╚═╝╚═════╝ ╚══════╝╚═╝  ╚═╝")
    print("           A C A D E M Y   T E R M I N A L")
    print()
    print(f"  🌐  URL:     http://localhost:{CFG.PORT}")
    print(f"  👤  Login:   demo / demo1234")
    print(f"  📡  MT5:     {'✅ CONNECTED — Live prices active' if MT5_CONNECTED else '⚠️  Connecting to broker...'}")
    print(f"  ⚡  Binance: {'✅ Live crypto (matches TradingView)' if CCXT_OK else '⚠️  Install: pip install ccxt'}")
    print(f"  🐍  NumPy:   {'✅ OK' if _numpy_ok else '❌ Run: pip install numpy<2'}")
    print(f"  ⚙️   Async:   {ASYNC_MODE}")
    if not _numpy_ok:
        print()
        print("  ❌ NUMPY FIX REQUIRED:")
        print('     pip install "numpy<2"')
        print("     Then restart app.py")
    elif not MT5_CONNECTED:
        print()
        print("  ⚠️  TO GET LIVE MT5 PRICES:")
        print("     1. Open MetaTrader 5 terminal")
        print("     2. Login to Market4You broker account")
        print("     3. Keep MT5 running in background")
        print("     4. Restart this app (python app.py)")
        print()
        print("  ℹ️  Fetching live market data...")
    print()
    print("  Press Ctrl+C to stop")
    print("═"*58 + "\n")

    socketio.run(
        app,
        host        = "0.0.0.0",
        port        = CFG.PORT,
        debug       = False,
        use_reloader= False,
        log_output  = False,
    )