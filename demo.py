"""Replay the two explicit callback inputs in the worked example."""
from types import SimpleNamespace

from strategy.Team_Hassen23C import Strategy


def main():
    rates = [25.0, 5.0, 4.0, 3.0]
    queries = []

    def probe(cdn):
        queries.append(cdn)
        return rates[cdn]

    ctx = SimpleNamespace(client_id=1, n_cdns=4, n_clients=500,
                          client_type="lll", segment_index=0, last_cdn=None,
                          buffer_s=1.5, history=[], probe=probe)
    player = Strategy()
    player.on_start(ctx)
    first = player.select_cdn(ctx)
    assert first == 0 and sorted(queries) == [0, 1, 2, 3]
    print("Startup    CDN", first, "  probes", len(queries))

    queries.clear()
    rates[:] = [0.0, 18.0, 5.0, 4.0]
    ctx.segment_index = 1
    ctx.last_cdn = first
    ctx.buffer_s = 0.5
    ctx.history.append(dict(segment_index=0, cdn=first, bitrate_mbps=1.0,
                            size_mb=0.125, throughput_mbps=0, ttfb_ms=80,
                            stall_s=0.3, probes=4))
    second = player.select_cdn(ctx)
    assert second == 1 and sorted(queries) == [0, 1, 2, 3]
    print("Failover   CDN", second, "  probes", len(queries))

    queries.clear()
    assert player.select_cdn(ctx) == second and not queries
    print("Repeated   CDN", second, "  additional probes", len(queries))


if __name__ == "__main__":
    main()
