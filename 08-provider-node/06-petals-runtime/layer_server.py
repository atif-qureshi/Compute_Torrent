"""Pinned Petals server adapter with an explicit, truthful readiness signal."""
import json
import os
import signal
import threading
import time
from pathlib import Path

# Increase Hivemind time tolerance to handle minor clock skew
# Default is 3 seconds; increase to 10 to be more forgiving
os.environ.setdefault('HIVEMIND_TIME_TOLERANCE', '10')


def emit(**state):
    print("CT_STATUS " + json.dumps(state), flush=True)


def serve(request):
    import hivemind
    try:
        _orig_dht_init = hivemind.DHT.__init__
        def _patched_dht_init(self, *args, **kwargs):
            kwargs['ensure_bootstrap_success'] = False
            return _orig_dht_init(self, *args, **kwargs)
        hivemind.DHT.__init__ = _patched_dht_init
    except Exception:
        pass

    from hivemind.proto.runtime_pb2 import CompressionType
    from petals.server.server import Server
    from petals.utils.convert_block import QuantType

    spec, stage = request["spec"], request["stage"]
    server = None

    def stop(*_):
        if server is None:
            raise SystemExit(0)
        server.stop.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server = Server(
            initial_peers=request["bootstrap"], dht_prefix=request["prefix"],
            converted_model_name_or_path=spec["model_id"], revision=spec["revision"],
            block_indices=f"{stage['start']}:{stage['end']}", device=stage["device"],
            torch_dtype="float32", quant_type=QuantType.NONE, compression=CompressionType.NONE,
            host_maddrs=["/ip4/0.0.0.0/tcp/31330"], announce_maddrs=request["advertise_maddrs"],
            # WSS mapped workers are DHT clients; direct LAN servers remain full peers.
            reachable_via_relay=request.get("transport") == "wss", use_relay=True, use_auto_relay=True,
            skip_reachability_check=True,
            auto_nat=True, nat_port_map=False, startup_timeout=45,
            inference_max_length=int(request.get("inference_max_length") or 512),
            attn_cache_tokens=int(request.get("attn_cache_tokens") or 1024),
            num_handlers=int(request.get("num_handlers") or 2),
            max_disk_space=8 * 1024**3, throughput="auto", balance_quality=0,
            update_period=10,
        )
        emit(status="loading", peer_id=str(server.dht.peer_id))

        def monitor():
            previous = None
            while not server.stop.is_set():
                container = server.module_container
                ready = container is not None and container.ready.is_set() and container.is_healthy()
                status = "serving" if ready else "loading"
                if status != previous:
                    emit(status=status, peer_id=str(server.dht.peer_id))
                    previous = status
                time.sleep(1)

        threading.Thread(target=monitor, daemon=True).start()
        server.run()
    finally:
        if server is not None:
            server.shutdown()


if __name__ == "__main__":
    serve(json.loads(Path("/state/request.json").read_text()))
