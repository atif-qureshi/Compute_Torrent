"""Petals' own block placement and routing, kept as a baseline to compare with.

Follows petals.server.block_selection and the inference graph in
petals.client.routing.sequence_manager (pinned commit 22afba6). Servers join
one after another; each takes the layers with the least throughput so far. A
client then picks the chain with the lowest guessed delay. Neither step plans
for several sessions, which is what Sun et al. improve.
"""
import math

OVERHEAD_SECONDS = .018      # Petals' constant for serialization.
UNKNOWN_DELAY_SECONDS = .15  # One way, when a link was never measured.
NO_CACHE_SECONDS = 10.0      # Penalty for a server whose cache is full now.
BALANCE_QUALITY = .75        # Petals' default for moving servers later.


def best_start(throughputs, width):
    return min((sorted(throughputs[i:i + width]), i) for i in range(len(throughputs) - width + 1))[1]


def place(layers, hosts):
    """`hosts`: (name, blocks it can hold, throughput) in the order they join."""
    speed, spans = [0.0] * layers, {}

    def add(name, start, sign=1):
        width, rate = sizes[name]
        spans[name] = (start, start + width)
        for block in range(start, start + width):
            speed[block] += sign * rate
    sizes = {name: (min(layers, int(width)), float(rate)) for name, width, rate in hosts if width >= 1}
    for name in sizes:
        add(name, best_start(speed, sizes[name][0]))

    # Servers check from time to time whether another place is better. Follow
    # every check until all are content, as Petals itself does to decide.
    if speed and spans:
        before, old = min(speed), dict(spans)
        for _ in range(100):
            moved = False
            for name, (width, rate) in sizes.items():
                start = spans[name][0]
                add(name, start, -1 - 1e-3)
                better = best_start(speed, width)
                add(name, start, 1e-3)
                add(name, better)
                moved |= better != start
            if not moved:
                break
        after = min(speed)
        if after <= 0 or after < before or before / after >= BALANCE_QUALITY - 1e-3:
            spans = old
    return spans


def route(layers, spans, seconds_per_block, rtt, has_cache=lambda name, blocks: True, server_rtt=lambda a, b: None):
    """Cheapest chain by Petals' guess, or None. Servers are always used to their end."""
    def one_way(value):
        return UNKNOWN_DELAY_SECONDS if value is None else min(value / 2, 5)
    best = {0: (0.0, ())}
    for boundary in range(layers):
        # A chain is identified by where it stands and which server it is on.
        for (key, (cost, chain)) in [(k, v) for k, v in best.items() if (k if type(k) is int else k[0]) == boundary]:
            for name, (start, end) in spans.items():
                if not start <= boundary < end:
                    continue
                previous = chain[-1][0] if chain else None
                delay = one_way(rtt.get(name) if previous is None else server_rtt(previous, name)) + OVERHEAD_SECONDS
                if not has_cache(name, end - boundary):
                    delay += NO_CACHE_SECONDS
                total = cost + delay + seconds_per_block[name] * (end - boundary)
                if total < best.get((end, name), (math.inf,))[0]:
                    best[end, name] = (total, chain + ((name, boundary, end),))
    ends = [(cost + one_way(rtt.get(chain[-1][0])), chain) for key, (cost, chain) in best.items()
            if type(key) is tuple and key[0] == layers]
    return min(ends)[1] if ends else None
