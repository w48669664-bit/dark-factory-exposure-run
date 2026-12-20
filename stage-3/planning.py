"""Plan simultaneous moves within a deployment, sharing slots across the fleet."""
from bisect import bisect_left, bisect_right
from functools import lru_cache
from versions import version_key


def coordinated(state, ranked, available, slots):
    def bounds(interval, eco):
        return tuple(version_key(interval[k], eco) if interval[k] is not None else None
                     for k in ("introduced", "fixed"))

    def holds(key, interval):
        low, high = interval
        return key is not None and (low is None or low <= key) and (high is None or key < high)

    edges = {rid: [(r["package"], bounds(r["range"], rid[0])) for r in release["requires"]]
             for rid, release in state["releases"].items() if release.get("requires")}
    affected = {aid: tuple(bounds(r, adv["ecosystem"]) for r in adv["ranges"])
                for aid, adv in state["advisories"].items()}
    # Between successive half-open range boundaries every possible client
    # accepts exactly the same versions, including clients upgraded later.
    endpoints = {}
    for (eco, _, _), requirements in edges.items():
        for target, interval in requirements:
            endpoints.setdefault((eco, target), set()).update(x for x in interval if x is not None)
    boundaries = {pkg: sorted(points) for pkg, points in endpoints.items()}

    @lru_cache(maxsize=4096)
    def signature(eco, name, key):
        region = bisect_right(boundaries.get((eco, name), ()), key)
        return region, tuple(sorted(edges.get((eco, name, key), ())))

    installed = {}
    for did, scan in state["scans"].items():
        for p in scan["packages"]:
            eco = p["ecosystem"]
            installed.setdefault((did, eco), []).append((p["package"], version_key(p["version"], eco)))
    installed = {k: tuple(v) for k, v in installed.items()}

    @lru_cache(maxsize=8192)
    def solve(eco, base, locked, root, ranges, remaining, paid, single):
        current = dict(base)
        fixed = dict(locked)

        def options(name):
            seen = set()
            for key, spelling in available.get((eco, name), ()):
                if key <= current[name] or (name == root and any(holds(key, r) for r in ranges)):
                    continue
                cost = int((name, key) not in paid)
                identity = cost, signature(eco, name, key)
                if cost > remaining or identity in seen:
                    continue
                seen.add(identity)
                if all(target in current for target, _ in edges.get((eco, name, key), ())):
                    yield key, spelling, cost

        if single:
            # Only edges incident on the one new upgrade can change.
            final = {**current, **fixed}
            for key, spelling, _ in options(root):
                final[root] = key
                if all(holds(final.get(target), interval)
                       for source, release in final.items()
                       for target, interval in edges.get((eco, source, release), ())
                       if source == root or target == root):
                    return {root: (key, spelling)}
            return None

        # Include the installed version as a zero-cost choice except for
        # the exposed package. Earlier selections cannot move again.
        choices = {}
        for name, old in base:
            if name in fixed:
                choices[name] = [(fixed[name], None, 0)]
            else:
                choices[name] = [] if name == root else [(old, None, 0)]
                choices[name].extend(options(name))
            if not choices[name]:
                return None
        return minimum_bundle(eco, edges, current, choices, remaining)

    chosen, shared, upgrades = {}, {}, []
    remaining = slots
    ranked.sort()
    single = True
    while True:
        changed = False
        for _, did, aid, _ in ranked:
            adv = state["advisories"][aid]
            eco, root = adv["ecosystem"], adv["package"]
            locked = chosen.get((did, eco), ())
            if root in dict(locked):
                continue
            paid = shared.get(eco, frozenset())
            if not remaining and not paid:
                continue
            bundle = solve(eco, installed[did, eco], locked, root, affected[aid], remaining, paid, single)
            if not bundle:
                continue
            updated = dict(locked)
            for name, (key, spelling) in bundle.items():
                updated[name] = key
                if (name, key) not in paid:
                    remaining -= 1
                    if eco != "plain":
                        paid = paid.union(((name, key),))
                        shared[eco] = paid
                upgrades.append(dict(deployment_id=did, ecosystem=eco, package=name, version=spelling))
            chosen[did, eco] = tuple(sorted(updated.items()))
            changed = True
            if not remaining and not shared:
                return upgrades
            if not single:
                break
        if not changed and not single:
            return upgrades
        single = changed


def minimum_bundle(eco, edges, current, choices, budget):
    """Enforce range constraints both ways before branching on mandatory moves."""
    keys = {p: [v for v, _, _ in rows] for p, rows in choices.items()}
    domains = {p: (1 << len(rows)) - 1 for p, rows in choices.items()}
    free = {p: sum(1 << i for i, (_, _, cost) in enumerate(rows) if not cost)
            for p, rows in choices.items()}
    # Each bit is an actual version choice. Group different written ranges
    # by the choices they accept. Releases dropping an edge allow every bit.
    groups = {}
    for source, versions in keys.items():
        for i, version in enumerate(versions):
            for target, (low, high) in edges.get((eco, source, version), ()):
                if target not in keys:
                    continue  # Only unchanged releases may have missing targets.
                values = keys[target]
                start = bisect_left(values, low) if low is not None else 0
                stop = bisect_left(values, high) if high is not None else len(values)
                allowed = (1 << stop) - (1 << start)
                if version == current[source] and values[0] == current[target]:
                    allowed |= 1  # An unrelated baseline violation is permitted.
                pair = groups.setdefault((source, target), {})
                pair[allowed] = pair.get(allowed, 0) | (1 << i)
    constraints = []
    for (source, target), group in groups.items():
        unrestricted = domains[source] ^ sum(group.values())
        constraints.append((source, target, unrestricted, tuple(group.items())))

    def propagate(active):
        changed = True
        while changed:
            changed = False
            for source, target, unrestricted, group in constraints:
                left, right = active[source], active[target]
                valid = left & unrestricted
                supported = right if valid else 0
                for allowed, sources in group:
                    if sources & left and allowed & right:
                        valid |= sources & left
                        supported |= allowed & right
                if not valid or not supported:
                    return False
                if valid != left or supported != right:
                    active[source], active[target] = valid, supported
                    changed = True
        return True

    best = None

    def search(active):
        nonlocal best
        if not propagate(active):
            return
        forced = [p for p, mask in active.items()
                  if not (mask & 1 and choices[p][0][1] is None)]
        if best is not None and len(forced) >= len(best):
            return
        if sum(not (active[p] & free[p]) for p in forced) > budget:
            return
        # Optional packages can all stay put once each forced choice is
        # fixed. Propagation already checked every edge touching a move.
        unresolved = [p for p in forced if active[p].bit_count() > 1]
        if not unresolved:
            best = {p: choices[p][active[p].bit_length() - 1][:2] for p in forced}
            return
        name = min(unresolved, key=lambda p: (active[p].bit_count(), p))
        mask = active[name]
        while mask:
            bit = mask & -mask
            search({**active, name: bit})
            if best is not None and len(best) == len(forced):
                return
            mask ^= bit

    search(domains)
    return best
