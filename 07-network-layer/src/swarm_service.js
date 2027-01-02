import express from "express";
import WebTorrent from "webtorrent";
import fs from "node:fs";
import path from "node:path";
import { createRelayNode, relayStatus } from "./libp2p_network.js";

const app = express();
app.use(express.json({ limit: "1mb" }));
// Swarms are private: peers come only from the trackers. With the DHT on, WebTorrent waits
// for a DHT announcement that a private torrent never makes, and seeding never finishes.
// secure: version 3 would open with an encrypted handshake, which apps and coordinators
// with version 2 never answer. Every file is checked against its SHA-256 either way.
const client = new WebTorrent({ dht: false, secure: false });
const SEED_TIMEOUT_MS = 30000;
const activeSwarms = new Map();
const pendingSwarms = new Map();
// Without a listener, one failed torrent would stop the whole service.
client.on("error", (error) => console.error(`WebTorrent error: ${error.message}`));
const root = path.resolve(process.env.SWARM_DATA_DIR || "/data");
const trackers = (process.env.WEBTORRENT_TRACKERS || "wss://tracker.openwebtorrent.com,wss://tracker.webtorrent.dev")
  .split(",").map((value) => value.trim()).filter(Boolean);
const relayPort = Number(process.env.LIBP2P_PORT || 9100);
const relayHost = process.env.LIBP2P_ADVERTISE_HOST || "127.0.0.1";

function seedSwarm(taskId, filePaths) {
  // Two requests for one task share the same seeding work.
  if (pendingSwarms.has(taskId)) return pendingSwarms.get(taskId);
  const seeding = new Promise((resolve, reject) => {
    const torrent = client.seed(filePaths, { private: true, announce: trackers }, (ready) => {
      clearTimeout(timer);
      activeSwarms.set(taskId, ready);
      resolve(ready);
    });
    const fail = (error) => {
      clearTimeout(timer);
      reject(error);
    };
    const timer = setTimeout(() => {
      torrent.destroy();
      fail(new Error("Seeding timed out"));
    }, SEED_TIMEOUT_MS);
    torrent.on("error", fail);
  }).finally(() => pendingSwarms.delete(taskId));
  pendingSwarms.set(taskId, seeding);
  return seeding;
}

const safeKey = (value) => typeof value === "string" && /^[A-Za-z0-9._-]{1,140}$/.test(value);

const relay = await createRelayNode({ port: relayPort, advertiseHost: relayHost });
console.log(`ComputeTorrent LAN DHT/relay: ${relay.address}`);

app.post("/create-swarm", async (req, res) => {
  const { task_id, files } = req.body || {};
  if (!safeKey(task_id) || !Array.isArray(files) || files.length === 0 || files.length > 64) {
    return res.status(400).json({ error: "Valid task_id and one to 64 relative file paths are required" });
  }
  const filePaths = [];
  for (const relative of files) {
    if (typeof relative !== "string" || path.isAbsolute(relative)) return res.status(400).json({ error: "Paths must be relative to the swarm data directory" });
    const resolved = path.resolve(root, relative);
    if (!resolved.startsWith(root + path.sep) || !fs.existsSync(resolved) || !fs.statSync(resolved).isFile()) {
      return res.status(400).json({ error: "File is missing or outside the swarm data directory" });
    }
    filePaths.push(resolved);
  }
  const old = activeSwarms.get(task_id);
  if (old) return res.json({ task_id, swarm_id: old.infoHash, magnet_uri: old.magnetURI });
  try {
    const torrent = await seedSwarm(task_id, filePaths);
    res.json({ task_id, swarm_id: torrent.infoHash, infohash: torrent.infoHash, magnet_uri: torrent.magnetURI });
  } catch (error) {
    console.error(`Could not seed ${task_id}: ${error.message}`);
    res.status(503).json({ error: `Could not seed the swarm: ${error.message}` });
  }
});

app.post("/teardown-swarm", (req, res) => {
  const { task_id } = req.body || {};
  const torrent = activeSwarms.get(task_id);
  if (!torrent) return res.status(404).json({ error: "Swarm not found" });
  activeSwarms.delete(task_id);
  // Files with equal content share one torrent. Stop it when its last task ends.
  if ([...activeSwarms.values()].includes(torrent)) return res.json({ task_id, status: "torn_down" });
  torrent.destroy(() => res.json({ task_id, status: "torn_down" }));
});

app.get("/swarm-status/:task_id", (req, res) => {
  const torrent = activeSwarms.get(req.params.task_id);
  if (!torrent) return res.status(404).json({ error: "Swarm not found" });
  res.json({ task_id: req.params.task_id, swarm_id: torrent.infoHash, peers: torrent.numPeers,
    uploaded: torrent.uploaded, downloaded: torrent.downloaded, progress: torrent.progress });
});

app.get("/health", (_req, res) => res.json({ status: "ok", active_swarms: activeSwarms.size }));
app.get("/peer-info", (_req, res) => res.json({
  peer_id: relay.peerId,
  multiaddr: relay.address,
  protocol: "/computetorrent/kad/1.0.0",
  relay: "circuit-relay-v2",
  peers: relayStatus(relay.node),
}));
app.get("/network-status", (_req, res) => res.json({
  peer_id: relay.peerId,
  relay: "circuit-relay-v2",
  dht_protocol: "/computetorrent/kad/1.0.0",
  connected_peers: relayStatus(relay.node),
  connected_peer_count: relayStatus(relay.node).length,
}));
const server = app.listen(Number(process.env.PORT || 4001), "0.0.0.0");
console.log(`ComputeTorrent swarm service listening on ${process.env.PORT || 4001}; root=${root}`);

async function shutdown() {
  server.close();
  for (const torrent of activeSwarms.values()) torrent.destroy();
  await relay.node.stop();
  client.destroy(() => process.exit(0));
}
process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);
