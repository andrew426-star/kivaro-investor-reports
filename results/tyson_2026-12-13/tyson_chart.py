"""Equity-curve figure for Tyson. Usage: tyson_chart.py <out.png> <results.json> <title>"""
import json, sys
from pathlib import Path
import pandas as pd
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

HERE = Path(__file__).resolve().parent
OUT = Path(sys.argv[1]); S = json.loads((HERE / sys.argv[2]).read_text()); TITLE = sys.argv[3]
BLUE, GRAY, TXT, TXT2, GRID = '#257de0', '#b8b8b8', '#191919', '#666666', '#e6e6e6'
MINUS = '−'
NAMES = {'train': 'Train  (Oct 2023 – Apr 2025)', 'holdout': 'Holdout  (Apr 2025 – Apr 2026)',
         'test': 'Test  (Apr 2026 – Oct 2026)'}
def money(v, k=False):
    s = f"${abs(v)/1000:,.0f}k" if k else f"${abs(v):,.0f}"
    return (MINUS if v < 0 else '') + s

plt.rcParams.update({'font.family': 'Segoe UI', 'font.size': 10, 'axes.edgecolor': GRID, 'axes.labelcolor': TXT2,
                     'xtick.color': TXT2, 'ytick.color': TXT2, 'axes.spines.top': False, 'axes.spines.right': False})
fig, axes = plt.subplots(1, 3, figsize=(16, 5.6))
for ax, w in zip(axes, ['train', 'holdout', 'test']):
    s = S[w]; med = str(s['median_seed'])
    for seed, c in s['curves'].items():
        if seed == med or not c: continue
        ax.plot(pd.to_datetime([p[0] for p in c], unit='s'), [p[1] for p in c], color=GRAY, lw=0.7, alpha=0.55, zorder=1)
    c = s['curves'][med]; t = pd.to_datetime([p[0] for p in c], unit='s'); y = [p[1] for p in c]
    ax.plot(t, y, color=BLUE, lw=2, zorder=3)
    ax.annotate(f"seed {med}\n{money(y[-1])}", (t[-1], y[-1]), xytext=(6, 0), textcoords='offset points',
                color=TXT, fontsize=9, va='center')
    ax.axhline(0, color=TXT2, lw=0.8, zorder=2)
    ax.grid(axis='y', color=GRID, lw=0.8); ax.set_axisbelow(True)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: money(v, True)))
    ax.xaxis.set_major_locator(mdates.MonthLocator(interval=3 if w != 'test' else 1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%b %y'))
    ax.set_title(f"{NAMES[w]}\nProfit factor {s['pf_median']:.2f} median  (range {s['pf_min']:.2f}–{s['pf_max']:.2f})",
                 loc='left', color=TXT, fontsize=10.5)
    ax.margins(x=0.02)
axes[0].set_ylabel('Cumulative gross P&L, closed trades')
fig.suptitle(TITLE, x=0.01, ha='left', color=TXT, fontsize=12.5, y=0.995)
fig.tight_layout(rect=(0, 0, 0.985, 0.96))
fig.savefig(OUT, dpi=150, facecolor='white')
print(OUT)
