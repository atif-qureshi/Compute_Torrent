"""Measured single-job bridge to Sun kernels; no invented link costs.

Ephemeral mode loads only the ranges one request will process. Persistent mode
deploys Algorithm 2: every CG-BP range, replicas included, stays loaded in a
shared pool and WS-RR picks a route through it for each request.
"""
from dataclasses import asdict, replace
import hashlib
import json
import math
import os
import statistics
import time
from sun_optimizer import Placement, Server, Stage, cg_block_placement, shortest_route, Infeasible


def calibration_ttl():
    """How long a measured link stays usable. Every completed run refreshes it.

    It was fixed at 900 s, so any pause longer than 15 minutes silently put the
    planner back on the baseline.
    """
    try:
        value = float(os.getenv('COMPUTETORRENT_CALIBRATION_TTL_SECONDS', '21600'))
    except ValueError:
        return 21600.0
    return value if math.isfinite(value) and value >= 60 else 21600.0


# Keep an already downloaded Sun split unless the new one is predicted to be at
# least this much faster; measurement noise alone must not move gigabytes.
REPLAN_GAIN = 0.05


class CalibrationUnavailable(ValueError):
    pass


def calibration_key(spec, node, info, device):
    profile = info.get('profile',{})
    runtime = profile.get('petals_cuda_runtime_digest' if device=='cuda' else 'petals_runtime_digest')
    if not runtime:
        raise CalibrationUnavailable(f'{node}: runtime digest is unreported')
    value = dict(node=node,model_id=spec['model_id'],revision=spec['revision'],device=device,
                 runtime=runtime,cpu_limit=profile.get('cpu_limit'),
                 memory_limit_gb=profile.get('memory_limit_gb'),client_ip=info.get('client_ip'),
                 coordinator=info.get('server_host'),network_mode=info.get('network_mode'))
    value['transfer'] = os.getenv('COMPUTETORRENT_TRANSFER_COMPRESSION', 'float16')  # Changes link time.
    record = profile.get('petals_capacity') or {}
    if (record.get('dtype'), record.get('quant_type')) not in {('float32', 'none'), (None, None)}:
        value['weights'] = [record.get('dtype'), record.get('quant_type')]  # Speeds differ per format.
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def memory_budget(info, device, native):
    profile = info['profile']
    memory = (float(profile.get('gpu_free_mib', 0)) * 2**20 if device == 'cuda' else
              min(float(profile.get('free_ram_gb', 0)), float(profile.get('memory_limit_gb', 0))) * 2**30)
    return int(min(float(native['available_bytes']), memory) - float(native['reserve_bytes']))


def prepare_sun_servers(spec, peers, capacity_fn, native_fn, calibration, now=None):
    """Build validated Sun Server models from live peer telemetry and calibration."""
    now = time.time() if now is None else now
    servers, devices, capacities, evidence = [], {}, {}, {}
    uncalibrated_reasons, newcomers = [], []
    for node, info in peers.items():
        cap, device = capacity_fn(spec, info)
        if cap <= 0:
            continue
        native = native_fn(spec, info)
        if not native:
            uncalibrated_reasons.append(f'{node}: matching fresh native block measurement is missing')
            continue
        try:
            key = calibration_key(spec, node, info, device)
        except CalibrationUnavailable as exc:
            uncalibrated_reasons.append(str(exc))
            continue
        record = calibration.get(key)
        measured_at = record.get('measured_at') if isinstance(record, dict) else None
        if type(measured_at) not in (int, float) or not math.isfinite(measured_at) or not 0 <= now - measured_at <= calibration_ttl():
            uncalibrated_reasons.append(f'{node}: fresh model-activation link calibration is missing')
            newcomers.append((node, info, cap, device, native))
            continue
        observed, blocks = record.get('observed_p95_rpc_seconds'), record.get('blocks')
        if (record.get('source') == 'pending-compute-calibration' and _finite_pos(observed)
                and type(blocks) is int and blocks > 0):
            # Real RPCs ran faster than the standalone block probe, so the two
            # cannot be separated yet. Charge the whole observed RPC to compute:
            # it reproduces the measurement, and the next different split size
            # resolves the link through the linear fit. Rejecting the record
            # instead kept auto on the same baseline split forever.
            record = {**record, 'source': 'gateway-stage-linear-fit-v1', 'link_unresolved': True,
                      'estimated_round_trip_seconds': 0.0, 'estimated_block_seconds': observed / blocks}
        latency = record.get('estimated_round_trip_seconds')
        if (type(latency) not in (int, float) or not math.isfinite(latency) or latency < 0
                or record.get('source') not in {'gateway-stage-rpc-residual-v1', 'gateway-stage-linear-fit-v1'}
                or record.get('transport') not in {'direct', 'wss'}):
            uncalibrated_reasons.append(f'{node}: invalid activation calibration')
            continue
        budget = memory_budget(info, device, native)
        if budget <= 0:
            continue
        compute = record.get('estimated_block_seconds', 1 / float(native['inference_rps']))
        if type(compute) not in (int, float) or not math.isfinite(compute) or compute <= 0:
            uncalibrated_reasons.append(f'{node}: invalid calibrated compute cost')
            continue
        prefill_block = record.get('estimated_prefill_block_seconds')
        prefill_rtt = record.get('estimated_prefill_round_trip_seconds')
        has_prefill = (type(prefill_block) in (int, float) and math.isfinite(prefill_block) and prefill_block > 0
                       and type(prefill_rtt) in (int, float) and math.isfinite(prefill_rtt) and prefill_rtt >= 0)
        servers.append(Server(node, budget, int(native['block_bytes']), int(native['cache_bytes_per_block']),
                              compute, {'coordinator': float(latency)}, cap,
                              prefill_seconds=float(prefill_block) if has_prefill else None,
                              prefill_latency={'coordinator': float(prefill_rtt)} if has_prefill else None))
        devices[node], capacities[node], evidence[node] = device, cap, record
    if len(servers) < spec.get('min_peers', 2):
        if uncalibrated_reasons:
            raise CalibrationUnavailable('; '.join(uncalibrated_reasons[:3]))
        raise Infeasible('Insufficient measured Sun candidates')
    # A provider that just joined has no measured link, and would never get one
    # if it were left out. Assume the slowest link seen so far: a clearly faster
    # machine is then tried, and its first run replaces the assumption.
    known = list(servers)
    use_prefill = all(s.prefill_seconds is not None and s.prefill_latency is not None for s in known)
    for node, info, cap, device, native in newcomers:
        budget = memory_budget(info, device, native)
        if budget <= 0 or not known:
            continue
        compute = 1 / float(native['inference_rps'])
        link = max(s.latency['coordinator'] for s in known)
        servers.append(Server(node, budget, int(native['block_bytes']), int(native['cache_bytes_per_block']),
                              compute, {'coordinator': link}, cap,
                              prefill_seconds=compute * max(s.prefill_seconds / s.decode_seconds for s in known)
                              if use_prefill else None,
                              prefill_latency={'coordinator': max(s.prefill_latency['coordinator'] for s in known)}
                              if use_prefill else None))
        devices[node], capacities[node] = device, cap
        evidence[node] = dict(source='assumed-slowest-known-link', assumed=True, link_unresolved=True,
                              estimated_round_trip_seconds=link, estimated_block_seconds=compute)
    return servers, devices, capacities, evidence


def sun_plan(
    spec,
    peers,
    capacity_fn,
    native_fn,
    calibration,
    now=None,
    baseline_plan=None,
    *,
    target_requests=1,
    persistent=False,
    active_sessions=None,
    previous_plan=None,
):
    now = time.time() if now is None else now
    target_r = max(1, int(target_requests))
    servers, devices, capacities, evidence = prepare_sun_servers(
        spec, peers, capacity_fn, native_fn, calibration, now=now
    )
    requested_r=target_r
    def place(hosts,wanted):
        while True:
            try:
                return cg_block_placement(hosts,spec['layers'],wanted,['coordinator']),wanted
            except Infeasible:
                # Too little memory to promise that many parallel requests. Serve
                # fewer at once with Sun's plan rather than drop to the baseline.
                if wanted==1:
                    raise
                wanted-=1
    placement,target_r=place(servers,target_r)
    use_prefill=all(s.prefill_seconds is not None and s.prefill_latency is not None and 'coordinator' in s.prefill_latency for s in servers)
    output_tokens=spec.get('max_new_tokens',32)
    parameters=dict(output_tokens=output_tokens,waiting=True,
                    min_nodes=spec.get('min_peers',2),max_nodes=spec.get('max_peers',8),
                    include_prefill=use_prefill,
                    sessions=active_sessions if active_sessions else None,
                    now=now)
    constrained=False
    try:
        route=shortest_route(servers,placement,spec['layers'],'coordinator',**parameters)
    except Infeasible:
        # Existing user contract can require multiple PCs even if one can hold
        # the full model. This explicit extension allows a host prefix to be used.
        try:
            route=shortest_route(servers,placement,spec['layers'],'coordinator',allow_partial=True,**parameters)
        except Infeasible:
            if not spec.get('auto_peers') or active_sessions:
                raise
            # Spread over everyone, the layers need more hops than the automatic
            # limit allows. Its largest providers always hold the model together.
            largest=sorted(servers,key=lambda s:(-s.capacity(spec['layers'],1),s.node_id))[:spec['max_peers']]
            placement,target_r=place(largest,target_r)
            route=shortest_route(largest,placement,spec['layers'],'coordinator',**{**parameters,'min_nodes':1})
        constrained=True
    algo_name = 'sun_cg_bp_ws_rr_persistent' if persistent else 'sun_cg_bp_ws_rr_single_request'
    by_id={server.node_id:server for server in servers}
    stages,per_token,generation,reused=route.stages,route.per_token_seconds,route.completion_estimate_seconds,False
    if previous_plan and all(
            p['node_id'] in by_id
            and p['end']-p['start']<=by_id[p['node_id']].capacity(spec['layers'],target_r) for p in previous_plan):
        kept=tuple(Stage(p['node_id'],p['start'],p['end'],p['start'],p['end'],
                         by_id[p['node_id']].edge_seconds('coordinator',p['end']-p['start'],output_tokens,use_prefill))
                   for p in previous_plan)
        cost=sum(s.inference_seconds for s in kept)
        if (spec.get('min_peers',2)<=len(kept)<=spec.get('max_peers',8)
                and [(s.node_id,s.start,s.end) for s in kept]!=[(s.node_id,s.start,s.end) for s in stages]
                and cost*(1-REPLAN_GAIN)<=per_token):
            stages,per_token,generation,reused=kept,cost,output_tokens*cost,True
    plan=[dict(node_id=s.node_id,start=s.start,end=s.end,device=devices[s.node_id],
               capacity_layers=capacities[s.node_id],allocation_weight=1/next(p.amortized_seconds for p in placement if p.node_id==s.node_id),
               allocation_basis=algo_name,
               proposed_host_start=s.host_start,proposed_host_end=s.host_end) for s in stages]
    comm_per_token=sum(by_id[s.node_id].latency['coordinator'] for s in stages)
    compute_per_token=sum(by_id[s.node_id].decode_seconds*(s.end-s.start) for s in stages)
    per_node_memory={
        s.node_id:dict(
            block_bytes=(s.end-s.start)*by_id[s.node_id].block_bytes,
            cache_bytes=(s.end-s.start)*by_id[s.node_id].cache_bytes,
            reserved_cache_bytes_target_r=target_r*(s.end-s.start)*by_id[s.node_id].cache_bytes,
            budget_bytes=by_id[s.node_id].memory_bytes,
            utilization=round(((s.end-s.start)*(by_id[s.node_id].block_bytes+target_r*by_id[s.node_id].cache_bytes))/by_id[s.node_id].memory_bytes,4),
        )
        for s in stages
    }
    diagnostics=dict(algorithm=algo_name,target_requests=target_r,requested_target_requests=requested_r,
                     execution_mode='persistent' if persistent else 'ephemeral',
                     topology='client-centric',
                     objective='estimated_total_per_token_latency_eq8' if use_prefill else 'estimated_decode_latency',
                     reference_placement=[asdict(p) for p in placement],
                     selected_route=[asdict(s) for s in stages],
                     estimated_per_token_seconds=per_token,
                     estimated_generation_seconds=generation,
                     estimated_throughput_tokens_per_sec=round(1.0/per_token,4) if per_token>0 else None,
                     communication_seconds_per_token=round(comm_per_token,6),
                     compute_seconds_per_token=round(compute_per_token,6),
                     reused_previous_sun_split=reused,
                     new_split_estimated_per_token_seconds=route.per_token_seconds,
                     wait_seconds=round(route.wait_seconds,6),
                     memory_utilization_by_node=per_node_memory,
                     participant_constraint_extension=constrained,
                     include_prefill_eq8=use_prefill,
                     materialization=('persistent shared pool (CG-BP + WS-RR)' if persistent
                                      else 'processed ranges only; no persistent replica pool'),
                     latency_source='observed stage-RPC residual or positive linear fit',
                     paper_performance_guarantee_claimed=False,
                     unresolved_links=[n for n,r in evidence.items() if r.get('link_unresolved')],
                     calibration=evidence)
    if baseline_plan is not None:
        if all(stage['node_id'] in by_id for stage in baseline_plan):
            diagnostics['baseline_estimated_per_token_seconds']=sum(
                by_id[stage['node_id']].edge_seconds('coordinator',stage['end']-stage['start'],output_tokens,use_prefill)
                for stage in baseline_plan)
            diagnostics['baseline_communication_seconds_per_token']=round(
                sum(by_id[stage['node_id']].latency['coordinator'] for stage in baseline_plan),6)
            diagnostics['baseline_compute_seconds_per_token']=round(
                sum(by_id[stage['node_id']].decode_seconds*(stage['end']-stage['start']) for stage in baseline_plan),6)
    return plan,diagnostics


def hosting_from_plan(plan, evidence, devices=None):
    """Every range the pool must load: all CG-BP hosts, or just the plan itself."""
    known = {s['node_id']: s.get('device', 'cpu') for s in plan}
    if evidence.get('hosted_ranges'):
        return [dict(node_id=s['node_id'], start=s['start'], end=s['end'], device=s['device'])
                for s in evidence['hosted_ranges']]
    if not str(evidence.get('algorithm', '')).startswith('sun_cg_bp'):
        return [dict(node_id=s['node_id'], start=s['start'], end=s['end'], device=known[s['node_id']]) for s in plan]
    return [dict(node_id=p['node_id'], start=p['start'], end=p['end'],
                 device=known.get(p['node_id']) or (devices or {}).get(p['node_id'], 'cpu'))
            for p in evidence['reference_placement']]


def as_placements(ranges, servers):
    """Placement records for ranges that are already decided, e.g. a live pool."""
    by_id = {s.node_id: s for s in servers}
    result = []
    for r in ranges:
        server, count = by_id[r['node_id']], r['end'] - r['start']
        spare = max(0, server.memory_bytes - server.block_bytes * count)
        result.append(Placement(server.node_id, r['start'], r['end'], spare / (server.cache_bytes * count),
                                server.decode_seconds + max(server.latency.values(), default=0) / count))
    return result


def pool_servers(pool, measured):
    """Server models for a warm pool: memory from before loading, newest timings."""
    fresh, servers = {s.node_id: s for s in measured or []}, []
    for stage in pool.live_stages():
        base, new = pool.servers.get(stage.node_id), fresh.get(stage.node_id)
        if base and new:
            base = replace(base, decode_seconds=new.decode_seconds, latency=new.latency,
                           prefill_seconds=new.prefill_seconds, prefill_latency=new.prefill_latency)
        elif new:
            # Measured only after its blocks were loaded: add them back.
            base = replace(new, max_blocks=None,
                           memory_bytes=new.memory_bytes + (stage.end - stage.start) * new.block_bytes)
        if base is None:
            return None
        servers.append(base)
    return servers


def pool_route(spec, pool, measured, sessions=None, now=None):
    """WS-RR: this request's own cheapest route through the shared pool.

    Returns (plan, servers, hosting, evidence), or None without measurements.
    Ranges still downloading are used only when the ready ones cannot serve.
    """
    servers = pool_servers(pool, measured)
    if not servers:
        return None
    now = time.time() if now is None else now
    hosting = as_placements([dict(node_id=s.node_id, start=s.start, end=s.end) for s in pool.live_stages()], servers)
    ready = {s.node_id for s in pool.live_stages(serving_only=True)}
    tokens = spec.get('max_new_tokens', 32)
    use_prefill = all(s.prefill_seconds is not None and 'coordinator' in (s.prefill_latency or {}) for s in servers)
    # Automatic limits decide what to load. This pool is loaded already, so its
    # requests may take any route through it.
    limits = (1, 8) if spec.get('auto_peers') else (spec.get('min_peers', 2), spec.get('max_peers', 8))
    options = dict(output_tokens=tokens, sessions=sessions or None, now=now, waiting=True,
                   min_nodes=limits[0], max_nodes=limits[1], include_prefill=use_prefill)
    choices = [[h for h in hosting if h.node_id in ready]] if pool.covers(pool.live_stages(serving_only=True)) else []
    for usable in choices + [hosting]:
        for partial in (False, True):
            try:
                route = shortest_route(servers, usable, spec['layers'], 'coordinator', allow_partial=partial, **options)
            except Infeasible:
                continue
            by_stage = pool.stages
            plan = [dict(node_id=s.node_id, start=s.start, end=s.end, device=by_stage[s.node_id].device,
                         peer_id=by_stage[s.node_id].peer_id, transport=by_stage[s.node_id].transport,
                         allocation_basis='sun_ws_rr_persistent_pool_reuse',
                         proposed_host_start=s.host_start, proposed_host_end=s.host_end) for s in route.stages]
            return plan, servers, hosting, dict(
                estimated_per_token_seconds=route.per_token_seconds,
                estimated_generation_seconds=route.completion_estimate_seconds,
                wait_seconds=round(route.wait_seconds, 6), participant_constraint_extension=partial,
                include_prefill_eq8=use_prefill,
                routes_considered_over=[dict(node_id=h.node_id, start=h.start, end=h.end) for h in usable],
                active_sessions_by_node={n: len(v) for n, v in (sessions or {}).items()})
    raise Infeasible('No route through the pool can hold this request')


def covering_chain(pool):
    """One route through a pool that has no Sun measurements yet."""
    stages = pool.live_stages(serving_only=True)
    if not pool.covers(stages):
        stages = pool.live_stages()
    plan, boundary = [], 0
    while boundary < pool.layers:
        best = max((s for s in stages if s.start <= boundary < s.end), key=lambda s: (s.end, s.node_id))
        plan.append(dict(node_id=best.node_id, start=boundary, end=best.end, device=best.device,
                         peer_id=best.peer_id, transport=best.transport, allocation_basis='persistent_pool_reuse'))
        boundary = best.end
    return plan


def record_calibration(job,peers,native_fn,now=None,previous_records=None):
    """Learn only from completed, coordinator-timed model runs.

    A nonnegative residual is an estimate, not an independent network ping.
    Contradictory compute/RPC measurements are retained as non-routable evidence,
    never clipped to 0. Multiple observed stage sizes can fit a positive line.
    """
    now=time.time() if now is None else now
    if job.get('status')!='completed':
        return {}
    samples=job.get('metrics',{}).get('stage_rpc_timings',[])
    results={}
    previous_records=previous_records or {}
    for stage in job.get('plan',[]):
        node=stage['node_id'];info=peers.get(node)
        if not info:
            continue
        native=native_fn(job['spec'],info)
        if not native:
            continue
        rows=[r for r in samples if r.get('node_id')==node and r.get('phase')=='decode'
              and r.get('blocks')==stage['end']-stage['start']]
        seconds=[r.get('seconds') for r in rows]
        if len(seconds)<3 or any(type(t) not in (int,float) or not math.isfinite(t) or t<=0 for t in seconds):
            continue
        # P95 rather than a best-case latency; does not include verification.
        observed=sorted(seconds)[math.ceil(.95*len(seconds))-1]
        transport=stage.get('transport','direct')
        if transport not in {'direct','wss'}:
            continue
        try:key=calibration_key(job['spec'],node,info,stage['device'])
        except CalibrationUnavailable:continue
        old=previous_records.get(key,{})
        observations=[row for row in old.get('observations',[]) if isinstance(row,dict)
            and type(row.get('measured_at')) in (int,float) and 0<=now-row['measured_at']<=calibration_ttl()
            and row.get('transport')==transport
            and type(row.get('blocks')) is int and row['blocks']>0
            and type(row.get('rpc_seconds')) in (int,float) and math.isfinite(row['rpc_seconds']) and row['rpc_seconds']>0]
        observations=(observations+[dict(blocks=stage['end']-stage['start'],rpc_seconds=observed,
                     measured_at=now,transport=transport)])[-8:]
        compute=1/native['inference_rps']
        residual=observed-(stage['end']-stage['start'])*compute
        source='gateway-stage-rpc-residual-v1' if residual>=0 else 'pending-compute-calibration'
        groups={}
        for row in observations:groups.setdefault(row['blocks'],[]).append(row['rpc_seconds'])
        if len(groups)>=2:
            xs=sorted(groups);ys=[statistics.median(groups[x]) for x in xs]
            slope,intercept=statistics.linear_regression(xs,ys)
            if slope>0 and intercept>=0 and all(abs((intercept+slope*x)-y)<=.2*y for x,y in zip(xs,ys)):
                compute,residual,source=slope,intercept,'gateway-stage-linear-fit-v1'
        results[key]=dict(source=source,estimated_round_trip_seconds=residual if residual>=0 else None,
                          estimated_block_seconds=compute if residual>=0 else None,
                          observed_p95_rpc_seconds=observed,native_inference_rps=native['inference_rps'],
                          blocks=stage['end']-stage['start'],sample_count=len(seconds),measured_at=now,
                          transport=transport,job_id=job['id'],observations=observations)
        prefill_rows=[r for r in samples if r.get('node_id')==node and r.get('phase')=='prefill'
                      and r.get('blocks')==stage['end']-stage['start']]
        prefill_seconds=[r.get('seconds') for r in prefill_rows]
        if prefill_seconds and all(type(t) in (int,float) and math.isfinite(t) and t>0 for t in prefill_seconds):
            prefill_obs=sorted(prefill_seconds)[math.ceil(.95*len(prefill_seconds))-1]
            prev_prefill=[row for row in old.get('prefill_observations',[]) if isinstance(row,dict)
                and type(row.get('measured_at')) in (int,float) and 0<=now-row['measured_at']<=calibration_ttl()
                and row.get('transport')==transport
                and type(row.get('blocks')) is int and row['blocks']>0
                and type(row.get('rpc_seconds')) in (int,float) and math.isfinite(row['rpc_seconds']) and row['rpc_seconds']>0]
            prev_prefill=(prev_prefill+[dict(blocks=stage['end']-stage['start'],rpc_seconds=prefill_obs,
                          measured_at=now,transport=transport)])[-8:]
            results[key]['prefill_observations']=prev_prefill
            results[key]['observed_p95_prefill_rpc_seconds']=prefill_obs
            p_groups={}
            for row in prev_prefill:p_groups.setdefault(row['blocks'],[]).append(row['rpc_seconds'])
            if len(p_groups)>=2:
                pxs=sorted(p_groups);pys=[statistics.median(p_groups[x]) for x in pxs]
                pslope,pintercept=statistics.linear_regression(pxs,pys)
                if pslope>0 and pintercept>=0 and all(abs((pintercept+pslope*x)-y)<=.2*y for x,y in zip(pxs,pys)):
                    results[key]['estimated_prefill_block_seconds']=pslope
                    results[key]['estimated_prefill_round_trip_seconds']=pintercept
    return results


def _finite_pos(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def evaluate_plan_vs_actual(job):
    """Compare planned optimizer predictions & DHT routes against measured run execution.

    Returns a structured evaluation dictionary suitable for persistence on
    `job["optimizer"]["evaluation"]` and UI/export display.
    """
    metrics = job.get('metrics') if isinstance(job.get('metrics'), dict) else {}
    optimizer = job.get('optimizer') if isinstance(job.get('optimizer'), dict) else {}
    plan = job.get('plan') if isinstance(job.get('plan'), list) else []
    route_proof = job.get('route_proof') or metrics.get('route_proof')

    gen_sec = metrics.get('distributed_generation_seconds')
    tokens = metrics.get('generated_tokens')
    prefill_sec = metrics.get('prefill_latency_seconds')
    actual_per_token = None
    if _finite_pos(gen_sec) and isinstance(tokens, int) and tokens > 0:
        actual_per_token = round(float(gen_sec) / float(tokens), 6)
    elif _finite_pos(metrics.get('latency_per_token_ms')):
        actual_per_token = round(float(metrics['latency_per_token_ms']) / 1000.0, 6)

    # Measure pure decode step latency across all stages from stage_rpc_timings
    samples = metrics.get('stage_rpc_timings') if isinstance(metrics.get('stage_rpc_timings'), list) else []
    decode_by_node = {}
    prefill_by_node = {}
    for row in samples:
        if not isinstance(row, dict) or not row.get('node_id') or not _finite_pos(row.get('seconds')):
            continue
        if row.get('phase') == 'prefill':
            prefill_by_node.setdefault(row['node_id'], []).append(float(row['seconds']))
        elif row.get('phase') == 'decode':
            decode_by_node.setdefault(row['node_id'], []).append(float(row['seconds']))

    actual_decode_per_token = None
    if decode_by_node:
        actual_decode_per_token = round(
            sum(statistics.mean(vals) for vals in decode_by_node.values()), 6
        )
    elif _finite_pos(gen_sec) and _finite_pos(prefill_sec) and isinstance(tokens, int) and tokens > 1:
        rem = float(gen_sec) - float(prefill_sec)
        if rem > 0:
            actual_decode_per_token = round(rem / float(tokens - 1), 6)

    # Predicted timings from optimizer (or shadow Sun comparison when another policy ran)
    shadow = optimizer.get('sun_shadow_comparison') if isinstance(optimizer.get('sun_shadow_comparison'), dict) else {}
    pred_per_token = optimizer.get('estimated_per_token_seconds')
    baseline_pred_per_token = optimizer.get('baseline_estimated_per_token_seconds')
    if not _finite_pos(pred_per_token) and _finite_pos(shadow.get('sun_estimated_per_token_seconds')):
        pred_per_token = shadow.get('sun_estimated_per_token_seconds')
    if not _finite_pos(baseline_pred_per_token) and _finite_pos(shadow.get('baseline_estimated_per_token_seconds')):
        baseline_pred_per_token = shadow.get('baseline_estimated_per_token_seconds')

    active_algorithm = optimizer.get('algorithm') or 'unknown'
    # Pick the prediction corresponding to the algorithm that actually ran when possible.
    executed_pred_per_token = (
        baseline_pred_per_token
        if active_algorithm in {'baseline', 'cached_layer_affinity', 'shard_aware_capacity', 'baseline_shard_overlap_fallback'}
        and _finite_pos(baseline_pred_per_token)
        else pred_per_token
    )

    per_token_err_sec = None
    per_token_err_pct = None
    decode_err_pct = None
    pred_gen_scaled = None
    gen_err_sec = None
    if _finite_pos(executed_pred_per_token) and _finite_pos(actual_per_token):
        per_token_err_sec = round(actual_per_token - float(executed_pred_per_token), 6)
        per_token_err_pct = round(abs(per_token_err_sec) / actual_per_token * 100.0, 2)
        if isinstance(tokens, int) and tokens > 0 and _finite_pos(gen_sec):
            pred_gen_scaled = round(float(executed_pred_per_token) * tokens, 4)
            gen_err_sec = round(float(gen_sec) - pred_gen_scaled, 4)
    if _finite_pos(executed_pred_per_token) and _finite_pos(actual_decode_per_token):
        decode_err_pct = round(
            abs(actual_decode_per_token - float(executed_pred_per_token)) / actual_decode_per_token * 100.0,
            2,
        )

    sun_vs_baseline_pred_speedup_pct = None
    if _finite_pos(pred_per_token) and _finite_pos(baseline_pred_per_token):
        sun_vs_baseline_pred_speedup_pct = round(
            (float(baseline_pred_per_token) - float(pred_per_token)) / float(baseline_pred_per_token) * 100.0,
            2,
        )

    route_verified = None
    route_mismatches = []
    if isinstance(route_proof, dict):
        route_verified = bool(route_proof.get('all_stages_matched'))
        route_mismatches = list(route_proof.get('mismatched_stages') or [])

    return {
        'evaluated_at': time.time(),
        'algorithm': active_algorithm,
        'requested_policy': optimizer.get('requested_policy'),
        'predicted_plan_valid': optimizer.get('predicted_plan_valid'),
        'route_verified': route_verified,
        'route_mismatch_count': len(route_mismatches),
        'planned_stage_count': len(plan),
        'actual_generated_tokens': tokens if isinstance(tokens, int) else None,
        'actual_generation_seconds': round(float(gen_sec), 4) if _finite_pos(gen_sec) else None,
        'actual_prefill_seconds': round(float(prefill_sec), 4) if _finite_pos(prefill_sec) else None,
        'actual_per_token_seconds': actual_per_token,
        'actual_decode_per_token_seconds': actual_decode_per_token,
        'actual_throughput_tokens_per_sec': metrics.get('throughput_tokens_per_sec'),
        'sun_predicted_per_token_seconds': round(float(pred_per_token), 6) if _finite_pos(pred_per_token) else None,
        'baseline_predicted_per_token_seconds': round(float(baseline_pred_per_token), 6) if _finite_pos(baseline_pred_per_token) else None,
        'executed_predicted_per_token_seconds': round(float(executed_pred_per_token), 6) if _finite_pos(executed_pred_per_token) else None,
        'predicted_generation_seconds_for_actual_tokens': pred_gen_scaled,
        'per_token_error_seconds': per_token_err_sec,
        'per_token_error_pct': per_token_err_pct,
        'decode_per_token_error_pct': decode_err_pct,
        'generation_error_seconds': gen_err_sec,
        'prediction_within_20pct': (per_token_err_pct <= 20.0) if per_token_err_pct is not None else None,
        'sun_vs_baseline_predicted_speedup_pct': sun_vs_baseline_pred_speedup_pct,
    }
