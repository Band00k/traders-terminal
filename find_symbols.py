"""
find_symbols.py — EGlobalTrade-Classic Symbol Finder
Ye script chalao aur output copy karke batao.
python find_symbols.py
"""
import sys

try:
    import MetaTrader5 as mt5
except ImportError:
    print("pip install MetaTrader5")
    sys.exit(1)

if not mt5.initialize():
    print(f"MT5 connect failed: {mt5.last_error()}")
    print("MT5 terminal open karke login karo pehle.")
    sys.exit(1)

info = mt5.account_info()
print(f"\nServer  : {info.server if info else 'unknown'}")
print(f"Account : {info.login  if info else 'unknown'}")
print(f"Balance : {info.balance if info else 0}")

all_syms = mt5.symbols_get()
print(f"\nTotal symbols on broker: {len(all_syms) if all_syms else 0}\n")

if not all_syms:
    print("No symbols found.")
    mt5.shutdown(); sys.exit(1)

# Keywords to search
KW = ["EUR","GBP","JPY","AUD","XAU","GOLD","BTC","ETH","SOL","DOGE","USD"]

print("=" * 70)
print(f"{'Symbol':<22} {'Bid':>12} {'Ask':>12}  Description")
print("=" * 70)

matches = []
for s in all_syms:
    name = s.name.upper()
    if any(k in name for k in KW):
        mt5.symbol_select(s.name, True)
        tick = mt5.symbol_info_tick(s.name)
        bid  = tick.bid if tick else 0
        ask  = tick.ask if tick else 0
        matches.append((s.name, bid, ask, s.description))
        print(f"  {s.name:<20} {bid:>12.5f} {ask:>12.5f}  {s.description[:30]}")

print("=" * 70)
print(f"\nFound {len(matches)} matching symbols")
print("\nPaste this output in chat — exact symbol names mil jayenge.\n")

mt5.shutdown()
