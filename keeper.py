# Keeper V50 - AUTOMATIC SETTLE, no press
# Runs on GitHub Actions every 10 min (see .github/workflows/keeper-v50.yml).
# Reads Turso table pool_results for finished Matchweeks that are not yet posted on chain,
# then calls post_result (admin) for each. That is the automatic settle.
# No user presses settle. No settle button in app. Keeper does it.
# Turso table expected (create once):
#   CREATE TABLE pool_results (pool_id INTEGER PRIMARY KEY, result1 INTEGER, result2 INTEGER, posted INTEGER DEFAULT 0);
# App writes a row when simulation for that Matchweek finishes:
#   INSERT INTO pool_results(pool_id, result1, result2) VALUES (?, ?, ?)
#   result: 1=HOME, 2=DRAW, 3=AWAY. For featured, result2=0. For survival, both set.
# Env: DEPLOYER_MNEMONIC (25 words, admin), NETWORK=testnet, TURSO_URL, TURSO_TOKEN
import os, sys, json, urllib.request

def turso_query(sql, args=None):
    url = os.environ["TURSO_URL"].rstrip("/") + "/v2/pipeline"
    token = os.environ["TURSO_TOKEN"]
    # libsql HTTP pipeline: single statement
    body = json.dumps({"requests": [{"type": "execute", "stmt": {"sql": sql, "args": args or []}}, {"type": "close"}]}).encode()
    req = urllib.request.Request(url, data=body, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def main():
    network = os.environ.get("NETWORK","testnet").lower()
    app_id = int(os.environ["POOL_APP_ID"])
    # 1) Find unposted results
    try:
        res = turso_query("SELECT pool_id, result1, result2 FROM pool_results WHERE posted=0 LIMIT 20")
    except Exception as e:
        print("Turso read failed, keeper will retry next run:", e); return
    rows = []
    try:
        # pipeline returns results[0].response.result.rows
        rows = res.get("results", [])[0].get("response", {}).get("result", {}).get("rows", [])
    except Exception:
        rows = []
    if not rows:
        print("Keeper: nothing to settle."); return
    print(f"Keeper: {len(rows)} pools to settle on App {app_id} ({network})")
    # 2) Post each via algosdk
    from algosdk import account, mnemonic
    from algosdk.v2client import algod
    from algosdk.transaction import ApplicationCallTxn, wait_for_confirmation
    m = " ".join(os.environ.get("DEPLOYER_MNEMONIC","").split())
    if len(m.split()) != 25:
        print("ERROR: DEPLOYER_MNEMONIC must be 25 words"); return
    sk = mnemonic.to_private_key(m); addr = account.address_from_private_key(sk)
    algod_url = "https://testnet-api.algonode.cloud" if network=="testnet" else "https://mainnet-api.algonode.cloud"
    client = algod.AlgodClient("", algod_url)
    for r in rows:
        # rows are [{type,value}...] or plain values depending on libsql version - handle both
        def v(x):
            return x.get("value") if isinstance(x, dict) else x
        pool_id, result1, result2 = int(v(r[0])), int(v(r[1])), int(v(r[2]))
        print(f"Posting pool {pool_id}: {result1},{result2}")
        try:
            params = client.suggested_params(); params.fee = 2000; params.flat_fee = True
            txn = ApplicationCallTxn(sender=addr, sp=params, index=app_id, on_complete=0, app_args=[b"post_result", pool_id.to_bytes(8,'big'), result1.to_bytes(8,'big'), result2.to_bytes(8,'big')])
            txid = client.send_transaction(txn.sign(sk)); wait_for_confirmation(client, txid, 10)
            print(f"  Settled, tx {txid}")
            turso_query("UPDATE pool_results SET posted=1 WHERE pool_id=?", [{"type":"integer","value":str(pool_id)}])
        except Exception as e:
            print(f"  Failed pool {pool_id}: {e} - will retry next run")
    print("Keeper done.")

if __name__ == "__main__": main()
