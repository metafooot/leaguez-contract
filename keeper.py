# Keeper V50 V2 - AUTOMATIC CREATE + AUTOMATIC SETTLE, no press
# You NEVER create a bet / pool manually. You NEVER press settle.
# Runs on GitHub Actions every 10 min (keeper-v50.yml).
# It does 2 jobs:
#  1) AUTO-CREATE: reads Turso table featured_queue for new Matchweeks, creates pools on chain.
#  2) AUTO-SETTLE: reads Turso table pool_results for finished Matchweeks, posts results on chain.
# No user presses create. No user presses settle. User only presses Join / Claim / Refund.
#
# Turso tables (create once):
#   CREATE TABLE featured_queue (id INTEGER PRIMARY KEY, pool_type INTEGER, tier INTEGER, mw1 INTEGER, mw2 INTEGER, rollover_from INTEGER DEFAULT 0, created INTEGER DEFAULT 0, season INTEGER DEFAULT 0);
#   CREATE TABLE pools (pool_id INTEGER PRIMARY KEY, pool_type INTEGER, tier INTEGER, mw1 INTEGER, mw2 INTEGER, label TEXT, season INTEGER DEFAULT 0);
#   CREATE TABLE pool_results (pool_id INTEGER PRIMARY KEY, result1 INTEGER, result2 INTEGER, posted INTEGER DEFAULT 0);
#
# How featured is chosen (app does it, keeper just creates):
#   When app generates a new Matchweek, it picks the most even match by form (points within 3, form similar),
#   and writes 6 rows to featured_queue:
#     Featured MW11: (0, 300000, 11, 0, 0), (0, 1000000, 11, 0, 0), (0, 3000000, 11, 0, 0)
#     Survival MW11+MW12: (1, 300000, 11, 12, 0), (1, 1000000, 11, 12, 0), (1, 3000000, 11, 12, 0)
#   For survival rollover, app writes rollover_from = prev survival pool_id that rolled over.
#   App also writes pool_results row when simulation finishes: INSERT INTO pool_results(pool_id, result1, result2)
#   result: 1=HOME, 2=DRAW, 3=AWAY. Featured: result2=0. Survival: both set.
# Env: DEPLOYER_MNEMONIC (25 words, admin), NETWORK=testnet, POOL_APP_ID, TURSO_URL, TURSO_TOKEN
import os, json, urllib.request

def turso_query(sql, args=None):
    url = os.environ["TURSO_URL"].rstrip("/") + "/v2/pipeline"
    token = os.environ["TURSO_TOKEN"]
    body = json.dumps({"requests": [{"type": "execute", "stmt": {"sql": sql, "args": args or []}}, {"type": "close"}]}).encode()
    req = urllib.request.Request(url, data=body, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def rows_of(res):
    try:
        return res.get("results", [])[0].get("response", {}).get("result", {}).get("rows", [])
    except Exception:
        return []

def v(x):
    return x.get("value") if isinstance(x, dict) else x

def main():
    network = os.environ.get("NETWORK", "testnet").lower()
    app_id = int(os.environ["POOL_APP_ID"])
    from algosdk import account, mnemonic
    from algosdk.v2client import algod
    from algosdk.transaction import ApplicationCallTxn, wait_for_confirmation
    m = " ".join(os.environ.get("DEPLOYER_MNEMONIC", "").split())
    if len(m.split()) != 25:
        print("ERROR: DEPLOYER_MNEMONIC must be 25 words"); return
    sk = mnemonic.to_private_key(m); addr = account.address_from_private_key(sk)
    algod_url = "https://testnet-api.algonode.cloud" if network == "testnet" else "https://mainnet-api.algonode.cloud"
    client = algod.AlgodClient("", algod_url)

    # V50: self-heal schema - add season column if an old table lacks it (ALTER fails silently if already there).
    try: turso_query("ALTER TABLE featured_queue ADD COLUMN season INTEGER DEFAULT 0")
    except Exception: pass
    try: turso_query("ALTER TABLE pools ADD COLUMN season INTEGER DEFAULT 0")
    except Exception: pass

    # ---- 1) AUTO-CREATE ----
    try:
        res = turso_query("SELECT id, pool_type, tier, mw1, mw2, rollover_from, season FROM featured_queue WHERE created=0 LIMIT 20")
        queue = rows_of(res)
    except Exception as e:
        print("Turso queue read failed, will retry next run:", e); queue = []
    for r in queue:
        # V50: season comes from the queue row. Never use the latest season: a queued MW38 row from the
        # finished season would otherwise be mirrored as the NEW season's pool.
        qid, ptype, tier, mw1, mw2, rollfrom = int(v(r[0])), int(v(r[1])), int(v(r[2])), int(v(r[3])), int(v(r[4])), int(v(r[5]))
        qseason = int(v(r[6])) if len(r) > 6 and v(r[6]) is not None else 0
        print(f"Auto-creating pool: queue {qid} type {ptype} tier {tier} MW {mw1}+{mw2} rollover_from {rollfrom} season {qseason}")
        try:
            params = client.suggested_params(); params.fee = 2000; params.flat_fee = True
            txn = ApplicationCallTxn(sender=addr, sp=params, index=app_id, on_complete=0,
                app_args=[b"create_pool", ptype.to_bytes(8, 'big'), tier.to_bytes(8, 'big'), mw1.to_bytes(8, 'big'), mw2.to_bytes(8, 'big'), rollfrom.to_bytes(8, 'big')])
            txid = client.send_transaction(txn.sign(sk)); wait_for_confirmation(client, txid, 10)
            # New pool_id = current pool_count on chain
            acct = client.application_info(app_id)
            new_pool_id = acct["params"]["global-state"][0]["value"]["uint"] if False else None
            # Simpler: read global pool_count via account info
            import json as _j
            info = client.application_info(app_id)
            pool_count = None
            for kv in info["params"]["global-state"]:
                if kv["key"] == "cG9vbF9jb3VudA==":  # base64 "pool_count"
                    pool_count = kv["value"]["uint"]
            if pool_count is None:
                # Fallback: pool_count is last created id, query via algod global state keys decoded
                pool_count = 0
                for kv in info["params"]["global-state"]:
                    import base64
                    k = base64.b64decode(kv["key"]).decode()
                    if k == "pool_count":
                        pool_count = kv["value"]["uint"]
            print(f"  Created pool_id {pool_count}, tx {txid}")
            turso_query("UPDATE featured_queue SET created=1 WHERE id=?", [{"type": "integer", "value": str(qid)}])
            if pool_count:
                turso_query("INSERT INTO pools(pool_id, pool_type, tier, mw1, mw2, season) VALUES (?, ?, ?, ?, ?, ?)",
                    [{"type": "integer", "value": str(pool_count)}, {"type": "integer", "value": str(ptype)},
                     {"type": "integer", "value": str(tier)}, {"type": "integer", "value": str(mw1)}, {"type": "integer", "value": str(mw2)},
                     {"type": "integer", "value": str(qseason)}])
        except Exception as e:
            print(f"  Create failed queue {qid}: {e} - will retry next run")

    # ---- 2) AUTO-SETTLE ----
    try:
        res2 = turso_query("SELECT pool_id, result1, result2 FROM pool_results WHERE posted=0 LIMIT 20")
        to_settle = rows_of(res2)
    except Exception as e:
        print("Turso results read failed:", e); to_settle = []
    if not to_settle:
        print("Keeper: nothing to settle.")
    for r in to_settle:
        pool_id, result1, result2 = int(v(r[0])), int(v(r[1])), int(v(r[2]))
        print(f"Auto-settling pool {pool_id}: {result1},{result2}")
        try:
            params = client.suggested_params(); params.fee = 2000; params.flat_fee = True
            txn = ApplicationCallTxn(sender=addr, sp=params, index=app_id, on_complete=0,
                app_args=[b"post_result", pool_id.to_bytes(8, 'big'), result1.to_bytes(8, 'big'), result2.to_bytes(8, 'big')])
            txid = client.send_transaction(txn.sign(sk)); wait_for_confirmation(client, txid, 10)
            print(f"  Settled, tx {txid}")
            turso_query("UPDATE pool_results SET posted=1 WHERE pool_id=?", [{"type": "integer", "value": str(pool_id)}])
        except Exception as e:
            print(f"  Settle failed pool {pool_id}: {e} - will retry next run")
    print("Keeper done. No manual create, no manual settle.")

if __name__ == "__main__":
    main()