# Kaggle GPU provider

`computetorrent_kaggle_provider.ipynb` runs one ComputeTorrent layer provider per
Kaggle GPU (two on T4 x2), each with its own node identity. The desktop app is not involved: `headless_provider.py` runs the same
`06-petals-runtime/worker.py` without Docker and only makes outbound connections.

## Before you start

1. The coordinator must be reachable over TLS with the WSS relay on
   (`PETALS_RELAY_PUBLIC_URL=wss://<domain>/ws/petals-relay`), and the ingress must
   forward `/ws/seeder`, `/api/seeders/enroll` and `/ws/petals-relay/*`.
   See `docs/petals-relay-integration.md`. A plain `ws://IP:8001` address will not work.
2. A Kaggle account with a verified phone number (needed for GPU and internet).
3. Read Kaggle's [Terms](https://www.kaggle.com/terms) and
   [Acceptable Use Policy](https://www.kaggle.com/aup). Whether joining an outside
   network is allowed is not confirmed, and breaking the rules can suspend the account.

## Run

Import the notebook into Kaggle, choose accelerator **GPU T4 x2**, turn
**Internet** on, and add two secrets under Add-ons > Secrets:

- `CT_COORDINATOR_URL`: `wss://<domain>/ws/seeder`
- `CT_ENROLLMENT_TOKEN`: the provider join code

The notebook is self-contained: it clones `main` and writes `setup.sh` and
`headless_provider.py` itself (regenerate it if you edit them).

Run all cells. Stop the last cell when finished so it does not use up quota.

## Limits

- The two providers share one machine, network link and session, so they end
  together. They are not two independent computers; say so in benchmarks.
- Traffic goes through the coordinator's relay, so record that with any benchmark.
- It tests layer hosting and provider churn, not the Windows desktop app.

## Check without a GPU

`11-evaluation-benchmark/smoke_kaggle_provider.py` runs the provider against the
real gateway and relay on CPU with a tiny random model. Set `CT_PROVIDERS=2` to split the model over two.
