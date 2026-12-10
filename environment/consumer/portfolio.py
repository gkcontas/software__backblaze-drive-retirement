"""Enumerate feasible work orders per depot forecast and join on available information."""
from collections import defaultdict
from dataclasses import dataclass


@dataclass
class Outcome:
    value: int
    spend: int
    rows: tuple
    forced: frozenset


def schedules(options, stock, capacity, budget):
    """Enumerate in time order so stock already consumed is sufficient state."""
    choices = sorted((o for o in options if stock.get((o["site"], o["day"], o["sku"]), 0)),
                     key=lambda o: (o["day"], o["key"]))
    def visit(start, rows, gain, spend, devices, pods, crew, inventory):
        yield rows, gain, spend
        for i in range(start, len(choices)):
            o = choices[i]
            site, wave, sku = o["site"], o["wave"], o["sku"]
            window, rack, part = (site, wave), (site, wave, o["pod"]), (site, sku)
            minutes = crew.get(window, 0) + o["minutes"]
            consumed = inventory.get(part, 0) + 1
            if (o["device"] in devices or rack in pods or minutes > capacity[window]
                    or consumed > stock[site, o["day"], sku] or spend + o["cost_units"] > budget):
                continue
            yield from visit(i + 1, rows + (o["key"],), gain + o["net_value"],
                             spend + o["cost_units"], devices | {o["device"]}, pods | {rack},
                             {**crew, window: minutes}, {**inventory, part: consumed})
    yield from visit(0, (), 0, 0, set(), set(), {}, {})


def solve(options, stocks, crew, budget, weights, tail, channels, messages):
    ids = sorted(weights)
    items = {o["key"]: o for o in options}
    days = sorted({o["day"] for o in options})
    # Full-information counterfactuals use the entire budget and incur no channel fee.
    worlds = {s: list(schedules(options, stocks[s], crew, budget)) for s in ids}
    ceilings = {s: max(value for _, value, _ in worlds[s]) for s in ids}
    best = canonical = winner = None
    forced = frozenset()
    for channel, fee in sorted(channels.items()):
        if fee > budget:
            continue
        # A swap may unlock a bulletin. Only nodes reachable in multiple worlds
        # can impose information constraints, and that set depends on the plan.
        def trace(s, picks):
            first_use = {}
            by_day = defaultdict(list)
            for key in sorted(picks):
                o = items[key]
                day, sku = o["day"], o["sku"]
                first_use[sku] = min(day, first_use.get(sku, day))
                by_day[day].append(key)
            visible = sorted({(d, token) for d, token, sku in messages.get((channel, s), ())
                              if not sku or (sku in first_use and first_use[sku] < d)})
            return tuple(((day, tuple(v for v in visible if v[0] <= day)), tuple(by_day[day]))
                         for day in days)

        reachable = defaultdict(set)
        traces = {}
        for s in ids:
            for picks, _, spend in worlds[s]:
                if spend + fee <= budget:
                    history = trace(s, picks)
                    traces[s, picks] = history
                    for node, _ in history:
                        reachable[node].add(s)
        menus = {}
        for s in ids:
            menu = {}
            for picks, value, spend in worlds[s]:
                if spend + fee > budget:
                    continue
                schedule = tuple(sorted(picks))
                signature = tuple((node, chosen) for node, chosen in traces[s, picks]
                                  if len(reachable[node]) > 1)
                local = menu.get(signature)
                rank = (-value, spend)
                if local is None or rank < (-local.value, local.spend):
                    menu[signature] = Outcome(value, spend, schedule, frozenset(schedule))
                elif rank == (-local.value, local.spend):
                    local.rows = min(local.rows, schedule)
                    local.forced &= frozenset(schedule)
            menus[s] = menu

        indices = []
        bound_in_every_policy = set()
        for s in ids:
            menus_with_nodes = [(dict(sig), outcome) for sig, outcome in menus[s].items()]
            always = set.intersection(*(set(nodes) for nodes, _ in menus_with_nodes))
            anchors = sorted(always & bound_in_every_policy)
            index = defaultdict(list)
            for nodes, outcome in menus_with_nodes:
                index[tuple(nodes[node] for node in anchors)].append((nodes, outcome))
            indices.append((anchors, index))
            bound_in_every_policy.update(always)

        def combine(i, bindings, selected):
            nonlocal best, canonical, winner, forced
            if i < len(ids):
                nodes, index = indices[i]
                for addition, outcome in index.get(tuple(bindings[n] for n in nodes), []):
                    if all(node not in bindings or bindings[node] == value for node,value in addition.items()):
                        combine(i + 1, bindings | addition, selected + [outcome])
                return
            values = {s: item.value - 1_000_000 * fee for s, item in zip(ids, selected)}
            regrets = {s: ceilings[s] - values[s] for s in ids}
            mass = tail
            units = {}
            for s in sorted(ids, key=lambda s: (-regrets[s], s)):
                units[s] = min(weights[s], mass)
                mass -= units[s]
            score = (sum(units[s] * regrets[s] for s in ids),
                     -sum(weights[s] * values[s] for s in ids),
                     sum(weights[s] * (item.spend + fee) for s, item in zip(ids, selected)))
            if best is not None and score > best:
                return
            rows = tuple((s, *k) for s, item in zip(ids, selected) for k in item.rows)
            ties = frozenset((s, *k) for s, item in zip(ids, selected) for k in item.forced)
            order = (channel, rows)
            if best is None or score < best:
                forced = ties
            else:
                forced &= ties
            if best is None or score < best or order < canonical:
                canonical = order
                winner = (rows, [(s, channel, ceilings[s], values[s], regrets[s], units[s]) for s in ids])
            best = score
        combine(0, {}, [])
    rows, audit = winner
    return [(s, items[(ticket, wave, sku)], "CORE" if (s, ticket, wave, sku) in forced else "FLEX")
            for s, ticket, wave, sku in rows], audit
