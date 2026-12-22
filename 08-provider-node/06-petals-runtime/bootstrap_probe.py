"""Check the actual libp2p handshake inside a provider's Docker network."""
import asyncio


async def reachable_bootstrap(candidates, attempts=2, create_peer=None, per_attempt_timeout=25):
    if create_peer is None:
        from hivemind.p2p import P2P
        create_peer = P2P.create
    errors = []
    for attempt in range(attempts):
        for address in dict.fromkeys(candidates):
            peer = None
            try:
                peer = await asyncio.wait_for(
                    create_peer(
                        initial_peers=[address], no_listen=True, dht_mode="client",
                        use_relay=True, use_auto_relay=True, auto_nat=True,
                        nat_port_map=False, startup_timeout=min(20, per_attempt_timeout),
                    ),
                    timeout=per_attempt_timeout,
                )
                return [address]
            except asyncio.TimeoutError:
                errors.append(f"{address}: timed out after {per_attempt_timeout}s waiting for libp2p handshake")
            except Exception as exc:
                errors.append(f"{address}: {str(exc)[-350:]}")
            finally:
                if peer is not None:
                    try:
                        await asyncio.wait_for(peer.shutdown(), timeout=5)
                    except Exception:
                        pass
        if attempt + 1 < attempts:
            await asyncio.sleep(1)
    raise RuntimeError(
        "Provider container could not complete the coordinator libp2p bootstrap handshake. "
        "Verify coordinator reachability (TCP 31331 / security group or WSS relay) and advertised bootstrap address. "
        + " | ".join(errors[-4:])
    )
