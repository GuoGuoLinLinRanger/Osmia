"""Background helper for scripts/demo.py: runs the research cycles while the
earlier stages are being presented, so stage 5 can show its results instantly.
Settings (OSMIA_HOME, LLM endpoint) come from the parent's environment."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from osmia.research.replay import StrategySpec  # noqa: E402
from osmia.research.loop import run_research_cycle  # noqa: E402

DEFAULTS = StrategySpec().params()
cycles = int(sys.argv[1]) if len(sys.argv) > 1 else 2
sizes = []
for k in range(cycles):
    if k:
        print("\n  A second cycle on the SAME data: it must propose new ideas, and the FDR family"
              " grows, so the bar rises:", flush=True)
    res = run_research_cycle(n_hypotheses=3)
    sizes.append(res['family_size'])
    print(f"\n  proposals in this cycle, as pre-registered (author, idea, what it changes):", flush=True)
    for r in res['rows']:
        if r['author'] == 'baseline':
            continue
        changed = {key: v for key, v in r['spec'].params().items()
                   if key != 'name' and v != DEFAULTS.get(key)}
        print(f"   [{r['author']}] {r['spec'].name}: {r['statement']}", flush=True)
        print(f"        changes {changed}", flush=True)
if len(sizes) > 1:
    print(f"\n  FDR family: {' -> '.join(map(str, sizes))}", flush=True)
