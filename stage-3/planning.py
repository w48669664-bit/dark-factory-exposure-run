"""Plan simultaneous moves within a deployment, sharing slots across the fleet."""
from bisect import bisect_right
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
        # Every violated edge touching a fixed choice forces the other
        # endpoint to move. Branch only on those mandatory moves, trying
        # all newer releases, including versions that drop a requirement.
        current = dict(base)
        fixed = dict(locked)
        moves = {}
        best = None

        # Keep the oldest representative *after* checking exposure closure.
        # A paid target is distinct even when its requirements are identical.
        domains = {}

        def options(name):
            if name in domains:
                return domains[name]
            seen = set()
            choices = domains[name] = []
            for key, spelling in available.get((eco, name), ()):
                if key <= current[name] or (name == root and any(holds(key, r) for r in ranges)):
                    continue
                cost = int((name, key) not in paid)
                identity = cost, signature(eco, name, key)
                if cost > remaining or identity in seen:
                    continue
                seen.add(identity)
                if all(target in current for target, _ in edges.get((eco, name, key), ())):
                    choices.append((key, spelling, cost))
            return choices

        def search(name, budget):
            nonlocal best
            for key, spelling, cost in options(name):
                if cost > budget:
                    continue
                fixed[name] = key
                moves[name] = key, spelling
                required = conflicts()
                if required == set():
                    best = moves.copy()
                elif (required and not single
                      and (best is None or len(moves) + len(required) < len(best))
                      and sum(p not in reusable for p in required) <= budget - cost):
                    search(min(required, key=lambda p: (len(options(p)), p)),
                           budget - cost)
                del fixed[name], moves[name]
                # A full search follows a failed single-upgrade walk.
                if best and len(best) <= (1 if single else 2):
                    return

        def conflicts():
            required = set()
            for source, old in base:
                for target, interval in edges.get((eco, source, fixed.get(source, old)), ()):
                    if source not in fixed and target not in fixed:
                        continue
                    if holds(fixed.get(target, current.get(target)), interval):
                        continue
                    if target not in current or (source in fixed and target in fixed):
                        return None
                    required.add(target if source in fixed else source)
            return required

        reusable = {p for p, _ in paid}
        search(root, remaining)
        return best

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
