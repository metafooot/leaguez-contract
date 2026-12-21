# Keeper VAULT - V58 - Way 2 - Pays vault winners. Replaces keeper-V50 for vault pools.
# V58 FIX - S23 $3 paid as S21 $3: chain join has NO season in args, keeper guessed season with LIMIT 1
# (no tier/pick/time filter). New S23 MW3 $1/$3 chain rows got season=21 from old S21 MW3 rows,
# dedupe (grouped by season) could not match them to the correct S23 Turso rows, so 1 real join
# became 2 vault_joins rows: S23 (SKIP, correct) + S21 (SETTLE + PAID, wrong, using old result).
# V58: season_for_wallet_mw now matches tier+pick+mw2 AND closest joined_at to chain time, returns 0
# (skip chain row, Turso row already covers it) if no confident match. Plus repair_mislabeled_chain_rows()
# deletes wrong-season chain duplicates and transfers any already-paid amount to the correct Turso row,
# so the S23 rows do NOT pay a second time. V57: 1 chain tx = 1 entry. Turso rows deduped against chain rows (count-aware). Unlimited joins paid per ENTRY, not per wallet.
# Old keeper-V50 only knows old pools: it calls create_pool / post_result on the OLD pool app.
# It NEVER reads my_pool_joins and NEVER calls vault Pay, which is why Owls won but
# nobody got paid. This keeper does the vault job:
#   1) SYNC JOINS - Turso my_pool_joins + chain Indexer -> keeper's own vault_joins table.
#      Why both? my_pool_joins has PRIMARY KEY pool_id, so a 2nd joiner to the same
#      (type,tier,season,MW) OVERWRITES the 1st in Turso. Chain Join app-calls are the
#      true per-wallet list. Keeper merges both, deduped by chain txid.
#   2) RESULT - Recompute featured match + result from Turso `matches` scores, with the
#      EXACT same algorithm as the app (featuredForMWV50): smallest points gap before MW,
#      tie smallest form gap (last-5 wins), tie highest combined points. Never regenerates
#      scores - only uses scores the app already saved in Turso.
#   3) PAY - For each finished (season,type,tier,mw1,mw2) group: pot = sum of tiers in
#      group, winners split pot minus 5% fee. Keeper calls vault Pay once per winner.
#      Idempotent: paid flag + vault_payouts + vault_settled + vault_fees, checked before every Pay.
#      Fee: 5% of pot for BOTH Featured and Survival when there is a winner payout.
#      Fee is paid to ADMIN_ADDR in the same run, right after winners. No fee on refund / no winners / rollover.
#      Losers and no-winner groups are marked settled (no Pay) so they are never retried.
#
# Tables keeper creates (idempotent, safe to re-run):
#   vault_joins   (txid PRIMARY KEY, wallet, pool_type, tier, season, mw1, mw2, pick1, pick2,
#                  joined_at, paid, settled, paid_amount, paid_tx)
#   vault_payouts (wallet, pool_key UNIQUE, amount, reason, txid, paid_at)
#   vault_settled (pool_key PRIMARY KEY, season, pool_type, tier, mw1, mw2, result1, result2,
#                  total_pot, winners, paid_at)
# pool_key = "season-pool_type-tier-mw1-mw2" - the app reads vault_payouts / vault_settled
# with the same key to flip My Bets cards from OPEN to WON / LOST.
#
# Env: DEPLOYER_MNEMONIC (25 words, vault admin), NETWORK=testnet, VAULT_APP_ID,
#      TURSO_URL, TURSO_TOKEN. Optional: DRY_RUN=1 (log only, send no txns, write no paid flags).
# Run: GitHub Actions every 10 min (keeper-vault.yml) + manual Run workflow.
# Vault: testnet app 781757663, address HC7R7CD3KQX6OY6P3V3QZYL37M7O7XIY7QOK373SEK2WO3BFG53RC7QBQE
# USDC: testnet 10458941, mainnet 31566704.
import os, json, urllib.request, urllib.error, base64, re, time
from collections import defaultdict

# ---------- config ----------
NETWORK = os.environ.get("NETWORK", "testnet").lower()
VAULT_APP_ID = int(os.environ.get("VAULT_APP_ID") or ("781757663" if NETWORK == "testnet" else "0"))
USDC_ID = 10458941 if NETWORK == "testnet" else 31566704
ALGOD_URL = "https://testnet-api.algonode.cloud" if NETWORK == "testnet" else "https://mainnet-api.algonode.cloud"
INDEXER_URL = "https://testnet-idx.algonode.cloud" if NETWORK == "testnet" else "https://mainnet-idx.algonode.cloud"
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"
FEE_BPS = 500  # 5% fee for BOTH Featured and Survival. Winners split 95%, fee goes to ADMIN_ADDR.
ADMIN_ADDR = "6WK3X6RWA6MJOTIXXT7NVHLHR2Z5WY7IVXLVT7MZFJJJ762P3GMFIHDY24"  # creator commission

VIRTUAL_TEAMS = ["Lions","Tigers","Eagles","Sharks","Wolves","Bears","Falcons","Panthers",
                 "Hawks","Cobras","Rhinos","Leopards","Vipers","Stallions","Jaguars",
                 "Cheetahs","Bulls","Foxes","Owls","Dragons"]

# ---------- turso ----------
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

def iarg(n): return {"type": "integer", "value": str(int(n))}
def targ(s): return {"type": "text", "value": "" if s is None else str(s)}

def turso_rows(sql, args=None):
    return rows_of(turso_query(sql, args))

def ensure_tables():
    turso_query("CREATE TABLE IF NOT EXISTS vault_joins (txid TEXT PRIMARY KEY, wallet TEXT, pool_type INTEGER, tier INTEGER, season INTEGER, mw1 INTEGER, mw2 INTEGER, pick1 INTEGER, pick2 INTEGER, joined_at INTEGER, paid INTEGER DEFAULT 0, settled INTEGER DEFAULT 0, paid_amount INTEGER DEFAULT 0, paid_tx TEXT DEFAULT '')")
    turso_query("CREATE TABLE IF NOT EXISTS vault_payouts (id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT, pool_key TEXT, amount INTEGER, reason TEXT, txid TEXT, paid_at INTEGER)")
    # UNIQUE guard against double-pay if keeper crashes between Pay and flag update.
    # V57: payouts are per ENTRY, not per wallet+pool. Old UNIQUE (wallet, pool_key) would block a 2nd winning entry for same wallet.
    # Drop it, add join_txid column, UNIQUE on (join_txid, pool_key, wallet) so each chain entry pays once, but 2 entries for same wallet pay twice.
    try: turso_query("ALTER TABLE vault_payouts ADD COLUMN join_txid TEXT DEFAULT ''")
    except Exception: pass
    try: turso_query("DROP INDEX IF EXISTS vault_payouts_wallet_key")
    except Exception: pass
    try: turso_query("CREATE UNIQUE INDEX IF NOT EXISTS vault_payouts_join_entry ON vault_payouts (join_txid, pool_key, wallet)")
    except Exception: pass
    turso_query("CREATE TABLE IF NOT EXISTS vault_settled (pool_key TEXT PRIMARY KEY, season INTEGER, pool_type INTEGER, tier INTEGER, mw1 INTEGER, mw2 INTEGER, result1 INTEGER, result2 INTEGER, total_pot INTEGER, winners INTEGER, paid_at INTEGER)")
    turso_query("CREATE TABLE IF NOT EXISTS vault_fees (pool_key TEXT PRIMARY KEY, season INTEGER, pool_type INTEGER, tier INTEGER, mw1 INTEGER, mw2 INTEGER, fee_amount INTEGER, txid TEXT, paid_at INTEGER)")
    # Paid/settled flags for vault_joins if table was created by an older run without them.
    for col, ddl in [("settled", "ALTER TABLE vault_joins ADD COLUMN settled INTEGER DEFAULT 0"),
                     ("paid_amount", "ALTER TABLE vault_joins ADD COLUMN paid_amount INTEGER DEFAULT 0"),
                     ("paid_tx", "ALTER TABLE vault_joins ADD COLUMN paid_tx TEXT DEFAULT ''")]:
        try: turso_query(ddl)
        except Exception: pass

# ---------- id parsing / featured / result (mirrors app) ----------
def season_from_id(mid):
    try:
        m = re.match(r"S(\d+)-MW(\d+)-", mid or "")
        return int(m.group(1)) if m else 0
    except Exception: return 0

def week_from_id(mid):
    try:
        m = re.match(r"S(\d+)-MW(\d+)-", mid or "")
        return int(m.group(2)) if m else 0
    except Exception: return 0

def parse_score(hs, aws):
    try: return int(hs), int(aws)
    except Exception: return None

def result_for_team(m, team):
    # m = dict with homeTeam, awayTeam, homeScore, awayScore. Returns 2=W, 1=D, 0=L, -1=no score.
    sc = parse_score(m["homeScore"], m["awayScore"])
    if sc is None: return -1
    hg, ag = sc
    if team == m["homeTeam"]:
        return 2 if hg > ag else (1 if hg == ag else 0)
    if team == m["awayTeam"]:
        return 2 if ag > hg else (1 if ag == hg else 0)
    return -1

def table_before_mw(matches, season, before_week):
    tbl = {tm: [0,0,0,0,0,0,0,0] for tm in VIRTUAL_TEAMS}  # P,W,D,L,GF,GA,GD,Pts
    for m in matches:
        if season_from_id(m["id"]) != season: continue
        if week_from_id(m["id"]) >= before_week: continue
        if m["status"] not in ("FINISHED", "SETTLED"): continue
        sc = parse_score(m["homeScore"], m["awayScore"])
        if sc is None: continue
        hg, ag = sc
        h, a = tbl.get(m["homeTeam"]), tbl.get(m["awayTeam"])
        if h is None or a is None: continue
        h[0] += 1; a[0] += 1; h[4] += hg; h[5] += ag; a[4] += ag; a[5] += hg
        if hg > ag: h[1] += 1; a[3] += 1; h[7] += 3
        elif hg < ag: a[1] += 1; h[3] += 1; a[7] += 3
        else: h[2] += 1; a[2] += 1; h[7] += 1; a[7] += 1
        h[6] = h[4] - h[5]; a[6] = a[4] - a[5]
    return tbl

def wins_last5(matches, team, season, before_week):
    lst = [m for m in matches
           if season_from_id(m["id"]) == season and week_from_id(m["id"]) < before_week
           and m["status"] in ("FINISHED", "SETTLED") and result_for_team(m, team) != -1]
    lst.sort(key=lambda m: (week_from_id(m["id"]), m["id"]))
    return sum(1 for m in lst[-5:] if result_for_team(m, team) == 2)

def featured_for_mw(matches, season, mw):
    tbl = table_before_mw(matches, season, mw)
    best = None; best_key = None
    for m in matches:
        if season_from_id(m["id"]) != season: continue
        if week_from_id(m["id"]) != mw: continue
        h, a = tbl.get(m["homeTeam"]), tbl.get(m["awayTeam"])
        if h is None or a is None: continue
        pts_diff = abs(h[7] - a[7])
        form_diff = abs(wins_last5(matches, m["homeTeam"], season, mw) - wins_last5(matches, m["awayTeam"], season, mw))
        combined = h[7] + a[7]
        # App: smallest pts gap, then smallest form gap, then highest combined.
        # Final tie-break (home, away) makes it deterministic regardless of Turso row order.
        key = (pts_diff, form_diff, -combined, m["homeTeam"], m["awayTeam"])
        if best_key is None or key < best_key:
            best_key = key; best = m
    return best

def fixture_result(matches, season, mw, home, away):
    for m in matches:
        if season_from_id(m["id"]) != season: continue
        if week_from_id(m["id"]) != mw: continue
        if m["homeTeam"] != home or m["awayTeam"] != away: continue
        sc = parse_score(m["homeScore"], m["awayScore"])
        if sc is None: return 0  # no score yet = not finished
        return 1 if sc[0] > sc[1] else (3 if sc[0] < sc[1] else 2)
    return 0  # fixture not found = not finished

# ---------- sync joins ----------
def sync_from_turso():
    # V57: App writes 1 row per JOIN to my_pool_entries (entry_id PK). Old my_pool_joins (pool_id PK) kept as fallback for pre-V57 joins.
    # Turso rows are TEMPORARY: dedupe_turso_vs_chain() deletes them once the matching chain row arrives, so 1 join never counts twice.
    # txid uses entry_id, so 2 joins in same tier by same wallet get 2 different txids, not 1.
    try:
        rows = turso_rows("SELECT entry_id, pool_id, pool_type, tier, season, mw1, mw2, pick1, pick2, joined_at, wallet FROM my_pool_entries")
        from_entries = True
    except Exception:
        rows = []
        from_entries = False
    if not from_entries:
        try:
            rows = turso_rows("SELECT pool_id, pool_type, tier, season, mw1, mw2, pick1, pick2, joined_at, wallet FROM my_pool_joins")
        except Exception as e:
            print("my_pool_joins read failed:", e); return 0
    n = 0
    for r in rows:
        try:
            if from_entries:
                entry_id, pool_id, ptype, tier, season, mw1, mw2, pick1, pick2, joined_at, wallet = (
                    int(v(r[0]) or 0), int(v(r[1])), int(v(r[2])), int(v(r[3])), int(v(r[4])),
                    int(v(r[5])), int(v(r[6])), int(v(r[7])), int(v(r[8]) or 0), int(v(r[9]) or 0), str(v(r[10]) or ""))
            else:
                entry_id = 0
                pool_id, ptype, tier, season, mw1, mw2, pick1, pick2, joined_at, wallet = (
                    int(v(r[0])), int(v(r[1])), int(v(r[2])), int(v(r[3])), int(v(r[4])),
                    int(v(r[5])), int(v(r[6])), int(v(r[7])), int(v(r[8]) or 0), str(v(r[9]) or ""))
            if not wallet or pool_id < 900000000: continue  # only vault synthetic ids (>=900M)
            if not (1 <= pick1 <= 3): continue
            txid = f"turso-entry-{entry_id}-{wallet}" if from_entries and entry_id > 0 else f"turso-{pool_id}-{wallet}"
            turso_query(
                "INSERT OR IGNORE INTO vault_joins (txid, wallet, pool_type, tier, season, mw1, mw2, pick1, pick2, joined_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [targ(txid), targ(wallet), iarg(ptype), iarg(tier), iarg(season), iarg(mw1), iarg(mw2), iarg(pick1), iarg(pick2), iarg(joined_at)])
            n += 1
        except Exception as e:
            print("  turso join row skipped:", e)
    print(f"Synced {n} vault joins from Turso my_pool_entries")
    return n

def _norm_ts(ts):
    # App writes Turso joined_at in MILLISECONDS (System.currentTimeMillis), chain round-time is SECONDS.
    try: ts = int(ts or 0)
    except Exception: return 0
    if ts > 10000000000: return ts // 1000
    return ts

def season_for_wallet_mw(wallet, mw1, ptype, tier=None, pick1=None, pick2=None, mw2=None, chain_time=None):
    # V58: Season for a chain join. Chain args carry NO season (Pool.joinVault: join, type, tier, mw1, mw2, pick1, pick2).
    # Turso my_pool_entries DOES carry the true season. Old code did LIMIT 1 on (wallet, mw1, type) with no
    # tier/pick/time filter, so a new S23 MW3 $3 chain join could pick up an old S21 MW3 $0.30 row's season=21.
    # New: only accept a Turso row that matches tier + pick1 (+ mw2/pick2 for Survival) AND is closest in time
    # to the chain tx. If no confident match, return 0 -> caller SKIPS the chain row (Turso row already covers it).
    # Never guess max season: guessing is what paid S23 bets with S21 results.
    try:
        cands = []
        for tbl in ("my_pool_entries", "my_pool_joins"):
            try:
                rows = turso_rows(f"SELECT season, tier, pick1, pick2, mw2, joined_at FROM {tbl} WHERE wallet=? AND mw1=? AND pool_type=?",
                                   [targ(wallet), iarg(mw1), iarg(ptype)])
            except Exception:
                rows = []
            for r in rows:
                try:
                    s, tr, pk1, pk2, m2, ja = int(v(r[0]) or 0), int(v(r[1]) or 0), int(v(r[2]) or 0), int(v(r[3]) or 0), int(v(r[4]) or 0), _norm_ts(v(r[5]))
                except Exception:
                    continue
                if s <= 0: continue
                # Exact-match filter when caller supplied tier/pick (all current callers do).
                if tier is not None and tr != int(tier): continue
                if pick1 is not None and pk1 != int(pick1): continue
                if mw2 is not None and m2 != int(mw2): continue
                if ptype == 1 and pick2 is not None and pk2 != int(pick2): continue
                cands.append((s, ja))
            if cands:
                break  # my_pool_entries wins; only fall back to my_pool_joins if entries has no match
        if not cands:
            return 0
        if chain_time:
            ct = _norm_ts(chain_time)
            # Closest in time wins. Reject if even the closest is > 2h away - that is a different season's join, not this one.
            best_s, best_ja = min(cands, key=lambda x: abs(x[1] - ct) if x[1] else 10**9)
            if best_ja and abs(best_ja - ct) > 7200:
                return 0
            return int(best_s)
        # No chain time: most recent wins (new joins are the ones keeper is syncing now).
        return int(max(cands, key=lambda x: x[1])[0])
    except Exception:
        return 0

def sync_from_indexer():
    # Chain is truth for WHO joined. Indexer: all Join app-calls to the vault app.
    # App-call args (see Pool.joinVault): ["join", pool_type, tier, mw1, mw2, pick1, pick2], ints 8-byte big-endian.
    n = 0; next_token = None
    for _page in range(20):  # 20 x 1000 = 20k joins max per run, plenty
        url = f"{INDEXER_URL}/v2/transactions?application-id={VAULT_APP_ID}&tx-type=appl&limit=1000"
        if next_token: url += f"&next={next_token}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url), timeout=30) as resp:
                data = json.loads(resp.read())
        except Exception as e:
            print("Indexer read failed:", e); break
        for tx in data.get("transactions", []):
            try:
                app_txn = tx.get("application-transaction") or {}
                raw_args = app_txn.get("application-args") or []
                if not raw_args: continue
                args = [base64.b64decode(a) for a in raw_args]
                if not args or args[0] != b"join": continue
                if len(args) < 7: continue
                def be(b): return int.from_bytes(b, "big")
                ptype, tier, mw1, mw2, pick1, pick2 = be(args[1]), be(args[2]), be(args[3]), be(args[4]), be(args[5]), be(args[6])
                wallet = tx.get("sender", "")
                if not wallet or tier not in (300000, 1000000, 3000000): continue
                if ptype not in (0, 1) or not (1 <= pick1 <= 3): continue
                if ptype == 1 and not (1 <= pick2 <= 3): continue
                chain_time = int(tx.get("round-time", 0) or 0)
                season = season_for_wallet_mw(wallet, mw1, ptype, tier=tier, pick1=pick1, pick2=pick2, mw2=mw2, chain_time=chain_time)
                if season <= 0:
                    # V58: no confident Turso twin (tier+pick+time). Do NOT guess a season - the Turso row
                    # already covers this join, and a guessed season creates a duplicate S21 row that pays
                    # with the wrong season's result. Skipped chain rows are retried next run when Turso exists.
                    print(f"  indexer txn skipped: no Turso twin for wallet {wallet[:6]}... mw{mw1} tier {tier} pick {pick1} - season unknown, Turso row covers it")
                    continue
                turso_query(
                    "INSERT OR IGNORE INTO vault_joins (txid, wallet, pool_type, tier, season, mw1, mw2, pick1, pick2, joined_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [targ(tx.get("id", "")), targ(wallet), iarg(ptype), iarg(tier), iarg(season), iarg(mw1), iarg(mw2), iarg(pick1), iarg(pick2), iarg(int(tx.get("round-time", 0) or 0))])
                n += 1
            except Exception as e:
                print("  indexer txn skipped:", e)
        next_token = data.get("next-token")
        if not next_token: break
    print(f"Synced {n} vault joins from chain Indexer")
    return n

def dedupe_turso_vs_chain():
    # V57 DEDUPE: 1 join must count once, even though it appears twice (Turso row + chain row).
    # Count-aware: for each (wallet, type, tier, season, mw, pick) group, if there are C chain rows and T Turso rows,
    # delete min(T, C) oldest Turso rows. That keeps the count right when only some chain rows have arrived yet.
    # Example: 2 real joins, 2 Turso + 1 chain arrived -> delete 1 Turso, leave 1 Turso + 1 chain = 2. Next run chain 2 arrives -> delete last Turso, leave 2 chain = 2.
    # Existing duplicate (e.g. $0.30 counted twice: 1 Turso + 1 chain) is cleaned on next run: delete 1 Turso, leave 1 chain = 1.
    try:
        groups = turso_rows("SELECT wallet, pool_type, tier, season, mw1, mw2, pick1, pick2, COUNT(*) as c FROM vault_joins WHERE settled=0 AND txid NOT LIKE 'turso-%' GROUP BY wallet, pool_type, tier, season, mw1, mw2, pick1, pick2")
    except Exception as e:
        print("dedupe read failed:", e); return 0
    deleted = 0
    for g in groups:
        try:
            wallet, ptype, tier, season, mw1, mw2, pick1, pick2, chain_c = str(v(g[0]) or ""), int(v(g[1])), int(v(g[2])), int(v(g[3])), int(v(g[4])), int(v(g[5])), int(v(g[6])), int(v(g[7])), int(v(g[8]) or 0)
            if chain_c <= 0: continue
            turso_rows_list = turso_rows("SELECT txid FROM vault_joins WHERE settled=0 AND txid LIKE 'turso-%' AND wallet=? AND pool_type=? AND tier=? AND season=? AND mw1=? AND mw2=? AND pick1=? AND pick2=? ORDER BY joined_at ASC, txid ASC",
                                          [targ(wallet), iarg(ptype), iarg(tier), iarg(season), iarg(mw1), iarg(mw2), iarg(pick1), iarg(pick2)])
            to_delete = min(len(turso_rows_list), chain_c)
            for i in range(to_delete):
                turso_query("DELETE FROM vault_joins WHERE txid=?", [targ(str(v(turso_rows_list[i][0]) or ""))])
                deleted += 1
        except Exception as e:
            print("  dedupe group skipped:", e)
    if deleted:
        print(f"Deduped {deleted} Turso row(s) that already had a matching chain row")
    return deleted


def repair_mislabeled_chain_rows():
    # V58 one-time repair for the S21/S23 mislabel bug.
    # A chain row whose season was guessed wrong looks like: same wallet/type/tier/mw1/mw2/pick1/pick2 as a
    # Turso row, DIFFERENT season, joined_at within ~1h (same real join). A real S21 join vs a real S23 join
    # for the same MW are days/weeks apart, so the 1h window never merges two real joins.
    # - Chain unsettled -> delete chain row, keep correct Turso row (it will settle with the right season's result).
    # - Chain already paid + Turso unsettled -> transfer the payment to the Turso row (mark it settled+paid),
    #   move payout + fee records to the Turso pool_key, delete bogus settled for the chain pool if no joins
    #   remain there, delete chain row. This stops the S23 rows paying a SECOND time when S23 finishes.
    # - Both paid -> double-pay already happened, cannot claw back. Keep payout history, delete chain row, log it.
    try:
        all_rows = turso_rows("SELECT txid, wallet, pool_type, tier, season, mw1, mw2, pick1, pick2, joined_at, paid, settled, paid_amount, paid_tx FROM vault_joins")
    except Exception as e:
        print("repair read failed:", e); return 0
    def _row(r):
        return {"txid": str(v(r[0]) or ""), "wallet": str(v(r[1]) or ""), "ptype": int(v(r[2]) or 0), "tier": int(v(r[3]) or 0),
                "season": int(v(r[4]) or 0), "mw1": int(v(r[5]) or 0), "mw2": int(v(r[6]) or 0),
                "pick1": int(v(r[7]) or 0), "pick2": int(v(r[8]) or 0), "joined_at": _norm_ts(v(r[9])),
                "paid": int(v(r[10]) or 0), "settled": int(v(r[11]) or 0),
                "paid_amount": int(v(r[12]) or 0), "paid_tx": str(v(r[13]) or "")}
    turso_list = [_row(r) for r in all_rows if str(v(r[0]) or "").startswith("turso-")]
    chain_list = [_row(r) for r in all_rows if not str(v(r[0]) or "").startswith("turso-")]
    repaired = 0
    for ch in chain_list:
        # Find closest Turso twin: same join identity, different season, close in time.
        best = None; best_dt = None
        for tu in turso_list:
            if tu["wallet"] != ch["wallet"]: continue
            if tu["ptype"] != ch["ptype"] or tu["tier"] != ch["tier"]: continue
            if tu["mw1"] != ch["mw1"] or tu["mw2"] != ch["mw2"]: continue
            if tu["pick1"] != ch["pick1"] or tu["pick2"] != ch["pick2"]: continue
            if tu["season"] == ch["season"]: continue
            if not tu["joined_at"] or not ch["joined_at"]: continue
            dt = abs(tu["joined_at"] - ch["joined_at"])
            if dt > 3600: continue
            if best_dt is None or dt < best_dt: best, best_dt = tu, dt
        if best is None: continue
        ch_key = f"{ch['season']}-{ch['ptype']}-{ch['tier']}-{ch['mw1']}-{ch['mw2']}"
        tu_key = f"{best['season']}-{best['ptype']}-{best['tier']}-{best['mw1']}-{best['mw2']}"
        try:
            if ch["settled"] or ch["paid"]:
                if not best["settled"] and not best["paid"]:
                    # Transfer payment to the correct Turso row so it never pays again.
                    turso_query("UPDATE vault_joins SET settled=1, paid=?, paid_amount=?, paid_tx=? WHERE txid=?",
                                [iarg(ch["paid"] or 1), iarg(ch["paid_amount"]), targ(ch["paid_tx"]), targ(best["txid"])])
                    turso_query("UPDATE vault_payouts SET pool_key=?, join_txid=? WHERE join_txid=? AND pool_key=?",
                                [targ(tu_key), targ(best["txid"]), targ(ch["txid"]), targ(ch_key)])
                    # Fee: move it to the true pool if the true pool has no fee row yet.
                    try:
                        has_fee = turso_rows("SELECT pool_key FROM vault_fees WHERE pool_key=? LIMIT 1", [targ(tu_key)])
                        if not has_fee:
                            turso_query("UPDATE vault_fees SET pool_key=?, season=? WHERE pool_key=?",
                                        [targ(tu_key), iarg(best["season"]), targ(ch_key)])
                    except Exception: pass
                    print(f"  REPAIR paid chain {ch_key} -> Turso {tu_key} wallet {ch['wallet'][:6]}... amount ${ch['paid_amount']/1000000:.2f} (already paid, S{best['season']} row now marked paid, will NOT pay again)")
                else:
                    print(f"  REPAIR DOUBLE-PAY already happened: chain {ch_key} + Turso {tu_key} both settled - keeping payout history, deleting duplicate chain row")
            else:
                print(f"  REPAIR unsettled chain {ch_key} -> Turso {tu_key} wallet {ch['wallet'][:6]}... deleting wrong-season chain row")
            # Delete the wrong-season chain row.
            turso_query("DELETE FROM vault_joins WHERE txid=?", [targ(ch["txid"])])
            # Bogus settled row for the chain pool: delete only if no joins remain for that pool.
            try:
                left = turso_rows("SELECT COUNT(*) FROM vault_joins WHERE season=? AND pool_type=? AND tier=? AND mw1=? AND mw2=?",
                                  [iarg(ch["season"]), iarg(ch["ptype"]), iarg(ch["tier"]), iarg(ch["mw1"]), iarg(ch["mw2"])])
                if left and int(v(left[0][0]) or 0) == 0:
                    turso_query("DELETE FROM vault_settled WHERE pool_key=?", [targ(ch_key)])
                    print(f"  REPAIR deleted bogus settled {ch_key} (no real joins left there)")
            except Exception: pass
            repaired += 1
            # This Turso row is now handled - remove it from further matching this run.
            turso_list = [x for x in turso_list if x["txid"] != best["txid"]]
        except Exception as e:
            print(f"  repair pair skipped {ch_key} -> {tu_key}: {e}")
    if repaired:
        print(f"Repaired {repaired} mislabeled chain row(s) (wrong season, Turso season kept)")
    return repaired

# ---------- pay ----------
def main():
    if not os.environ.get("DEPLOYER_MNEMONIC") or len(os.environ["DEPLOYER_MNEMONIC"].split()) != 25:
        print("ERROR: DEPLOYER_MNEMONIC must be 25 words"); return
    if not os.environ.get("TURSO_URL") or not os.environ.get("TURSO_TOKEN"):
        print("ERROR: TURSO_URL / TURSO_TOKEN missing"); return
    if VAULT_APP_ID == 0:
        print("ERROR: VAULT_APP_ID missing (set secret VAULT_APP_ID, e.g. 781757663 testnet)"); return
    print(f"Keeper-vault: network={NETWORK} vault_app={VAULT_APP_ID} dry_run={DRY_RUN}")

    from algosdk import account, mnemonic, encoding
    from algosdk.v2client import algod
    from algosdk.transaction import ApplicationCallTxn, wait_for_confirmation

    ensure_tables()
    sync_from_turso()
    sync_from_indexer()
    dedupe_turso_vs_chain()  # V57: 1 chain tx = 1 entry. Turso rows that already have a chain row are deleted.
    repair_mislabeled_chain_rows()  # V58: chain rows with guessed wrong season (e.g. S23 filed as S21) - delete / transfer payment to correct Turso row.

    # Matches (source of results) - only saved scores count.
    try:
        mrows = turso_rows("SELECT id, homeTeam, awayTeam, homeScore, awayScore, status FROM matches LIMIT 20000")
    except Exception as e:
        print("matches read failed:", e); return
    matches = []
    for r in mrows:
        matches.append({"id": str(v(r[0]) or ""), "homeTeam": str(v(r[1]) or ""), "awayTeam": str(v(r[2]) or ""),
                        "homeScore": str(v(r[3]) or ""), "awayScore": str(v(r[4]) or ""),
                        "status": str(v(r[5]) or "")})
    print(f"Loaded {len(matches)} matches from Turso")

    # Unsettled joins, grouped by (season, pool_type, tier, mw1, mw2) = one pot.
    try:
        jrows = turso_rows("SELECT txid, wallet, pool_type, tier, season, mw1, mw2, pick1, pick2 FROM vault_joins WHERE settled=0")
    except Exception as e:
        print("vault_joins read failed:", e); return
    groups = defaultdict(list)
    for r in jrows:
        j = {"txid": str(v(r[0]) or ""), "wallet": str(v(r[1]) or ""), "pool_type": int(v(r[2])),
             "tier": int(v(r[3])), "season": int(v(r[4])), "mw1": int(v(r[5])), "mw2": int(v(r[6])),
             "pick1": int(v(r[7])), "pick2": int(v(r[8]))}
        if not j["wallet"]: continue
        groups[(j["season"], j["pool_type"], j["tier"], j["mw1"], j["mw2"])].append(j)
    if not groups:
        print("Keeper-vault: nothing unsettled."); return

    m = " ".join(os.environ["DEPLOYER_MNEMONIC"].split())
    sk = mnemonic.to_private_key(m); addr = account.address_from_private_key(sk)
    client = algod.AlgodClient("", ALGOD_URL)
    # Vault app address = sha512_256("appID" || app_id)
    # Old code used logic.address(app_id) which fails on new py-algorand-sdk
    # (it expects bytes, not int -> TypeError: can't concat int to bytes).
    # Compute it directly with hashlib so it works on any SDK version.
    import hashlib
    vault_addr = encoding.encode_address(hashlib.new("sha512_256", b"appID" + int(VAULT_APP_ID).to_bytes(8, "big")).digest())
    print(f"Vault address: {vault_addr}  Admin: {addr}")

    def vault_usdc_balance():
        try:
            info = client.account_info(vault_addr)
            for a in info.get("assets", []):
                if a.get("asset-id") == USDC_ID: return int(a.get("amount", 0))
        except Exception as e:
            print("  vault balance read failed:", e)
        return 0

    def pay_fee(pool_key, season, ptype, tier, mw1, mw2, fee_amount):
        # Pays creator commission to ADMIN_ADDR once per pool. Idempotent via vault_fees.
        # Returns True if paid or already paid, False if skipped / failed (will retry next run).
        if fee_amount <= 0:
            return True
        try:
            already = turso_rows("SELECT pool_key FROM vault_fees WHERE pool_key=? LIMIT 1", [targ(pool_key)])
            if already:
                print(f"  Fee already paid for {pool_key} - skipping")
                return True
        except Exception:
            pass
        if DRY_RUN:
            print(f"  [DRY RUN] would pay fee ${fee_amount/1000000:.5f} to admin for {pool_key}")
            return True
        # Balance check - vault must still hold the fee after winners were paid.
        bal = vault_usdc_balance()
        if bal < fee_amount:
            print(f"  FEE SKIP {pool_key}: vault balance ${bal/1000000:.2f} < fee ${fee_amount/1000000:.5f} - will retry next run")
            return False
        try:
            params = client.suggested_params(); params.fee = 2000; params.flat_fee = True
            txn = ApplicationCallTxn(sender=addr, sp=params, index=VAULT_APP_ID, on_complete=0,
                app_args=[b"pay", encoding.decode_address(ADMIN_ADDR), int(fee_amount).to_bytes(8, "big")],
                foreign_assets=[USDC_ID])
            txid = client.send_transaction(txn.sign(sk)); wait_for_confirmation(client, txid, 10)
            print(f"  FEE PAID {pool_key} ${fee_amount/1000000:.5f} to admin tx {txid}")
            turso_query("INSERT OR IGNORE INTO vault_fees (pool_key, season, pool_type, tier, mw1, mw2, fee_amount, txid, paid_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [targ(pool_key), iarg(season), iarg(ptype), iarg(tier), iarg(mw1), iarg(mw2), iarg(int(fee_amount)), targ(txid), iarg(int(time.time()))])
            return True
        except Exception as e:
            print(f"  FEE FAILED {pool_key} ${fee_amount/1000000:.5f}: {e} - will retry next run")
            return False

    for (season, ptype, tier, mw1, mw2), joins in sorted(groups.items()):
        pool_key = f"{season}-{ptype}-{tier}-{mw1}-{mw2}"
        label = f"S{season} MW{mw1}" + (f"+MW{mw2}" if ptype == 1 else "") + f" {'FEATURED' if ptype == 0 else 'SURVIVAL'} ${tier/1000000:.2f}"
        # --- result ---
        feat1 = featured_for_mw(matches, season, mw1)
        if feat1 is None:
            print(f"SKIP {label}: no featured fixture for MW{mw1} yet"); continue
        r1 = fixture_result(matches, season, mw1, feat1["homeTeam"], feat1["awayTeam"])
        if r1 == 0:
            print(f"SKIP {label}: MW{mw1} featured {feat1['homeTeam']} vs {feat1['awayTeam']} has no score yet"); continue
        r2 = 0
        if ptype == 1:
            feat2 = featured_for_mw(matches, season, mw2)
            if feat2 is None:
                print(f"SKIP {label}: no featured fixture for MW{mw2} yet"); continue
            r2 = fixture_result(matches, season, mw2, feat2["homeTeam"], feat2["awayTeam"])
            if r2 == 0:
                print(f"SKIP {label}: MW{mw2} featured {feat2['homeTeam']} vs {feat2['awayTeam']} has no score yet"); continue
        total_pot = sum(j["tier"] for j in joins)
        winners = [j for j in joins if j["pick1"] == r1 and (ptype == 0 or j["pick2"] == r2)]
        print(f"SETTLE {label}: pot ${total_pot/1000000:.2f} ({len(joins)} entries) result {r1}/{r2} winners {len(winners)}")
        if DRY_RUN:
            print(f"  [DRY RUN] would pay {len(winners)} winner(s), settle group, no txns sent"); continue

        # --- no winners: mark settled, money stays in vault (becomes surplus for future pots) ---
        if not winners:
            turso_query("INSERT OR IGNORE INTO vault_settled (pool_key, season, pool_type, tier, mw1, mw2, result1, result2, total_pot, winners, paid_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [targ(pool_key), iarg(season), iarg(ptype), iarg(tier), iarg(mw1), iarg(mw2), iarg(r1), iarg(r2), iarg(total_pot), iarg(0), iarg(int(time.time()))])
            for j in joins:
                turso_query("UPDATE vault_joins SET settled=1 WHERE txid=?", [targ(j["txid"])])
            print(f"  No winners - settled, ${total_pot/1000000:.2f} stays in vault"); continue

        # --- winners: split pot minus 5% fee ---
        winners_share = total_pot * (10000 - FEE_BPS) // 10000
        per_winner = winners_share // len(winners)
        if per_winner <= 0:
            print(f"  ERROR {label}: per-winner payout is 0, skipping (pot too small for {len(winners)} winners)"); continue
        balance = vault_usdc_balance()
        need = per_winner * len(winners)
        if balance < need:
            print(f"  ERROR {label}: vault USDC balance ${balance/1000000:.2f} < needed ${need/1000000:.2f} - skipping, will retry next run"); continue
        for j in winners:
            # V57 Idempotency: skip if THIS ENTRY (join txid) was already paid, not if the WALLET was paid for this pot.
            # Same wallet can have 2 winning entries in same pot - both must be paid. Old check by (wallet, pool_key) would skip the 2nd.
            try:
                paid_rows = turso_rows("SELECT id FROM vault_payouts WHERE join_txid=? AND pool_key=? AND wallet=? LIMIT 1",
                                       [targ(j["txid"]), targ(pool_key), targ(j["wallet"])])
                if paid_rows:
                    print(f"  Already paid entry {j['txid'][:8]}... for {pool_key} - skipping, marking settled")
                    turso_query("UPDATE vault_joins SET settled=1, paid=1, paid_amount=? WHERE txid=?",
                                [iarg(per_winner), targ(j["txid"])])
                    continue
            except Exception: pass
            try:
                params = client.suggested_params(); params.fee = 2000; params.flat_fee = True
                txn = ApplicationCallTxn(sender=addr, sp=params, index=VAULT_APP_ID, on_complete=0,
                    app_args=[b"pay", encoding.decode_address(j["wallet"]), per_winner.to_bytes(8, "big")],
                    foreign_assets=[USDC_ID])
                txid = client.send_transaction(txn.sign(sk)); wait_for_confirmation(client, txid, 10)
                print(f"  PAID {j['wallet']} ${per_winner/1000000:.2f} tx {txid}")
                turso_query("INSERT OR IGNORE INTO vault_payouts (wallet, pool_key, amount, reason, txid, paid_at, join_txid) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            [targ(j["wallet"]), targ(pool_key), iarg(per_winner), targ("win"), targ(txid), iarg(int(time.time())), targ(j["txid"])])
                turso_query("UPDATE vault_joins SET settled=1, paid=1, paid_amount=?, paid_tx=? WHERE txid=?",
                            [iarg(per_winner), targ(txid), targ(j["txid"])])
            except Exception as e:
                print(f"  PAY FAILED {j['wallet']} ${per_winner/1000000:.2f}: {e} - will retry next run")
                # Do not mark settled - next run retries this winner.
        # Losers: settled, no pay.
        for j in joins:
            if j not in winners:
                turso_query("UPDATE vault_joins SET settled=1 WHERE txid=?", [targ(j["txid"])])
        # --- fee: 5% for BOTH Featured and Survival, paid to admin in same run ---
        fee_amount = total_pot - need  # = 5% + integer-division remainder, so vault never keeps dust
        if fee_amount > 0:
            pay_fee(pool_key, season, ptype, tier, mw1, mw2, fee_amount)
        else:
            print(f"  No fee for {pool_key} (fee_amount={fee_amount})")
        turso_query("INSERT OR IGNORE INTO vault_settled (pool_key, season, pool_type, tier, mw1, mw2, result1, result2, total_pot, winners, paid_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [targ(pool_key), iarg(season), iarg(ptype), iarg(tier), iarg(mw1), iarg(mw2), iarg(r1), iarg(r2), iarg(total_pot), iarg(len(winners)), iarg(int(time.time()))])
        print(f"  Done {label}: {len(winners)} winner(s) x ${per_winner/1000000:.2f} = ${need/1000000:.2f} paid, fee ${fee_amount/1000000:.5f} to admin")
    # --- backfill: old settled pools with winners but no fee row yet (e.g. Owls $0.015) ---
    try:
        settled_rows = turso_rows("SELECT pool_key, season, pool_type, tier, mw1, mw2, total_pot, winners FROM vault_settled WHERE winners > 0")
        for r in settled_rows:
            try:
                b_pool_key = str(v(r[0]) or "")
                b_season, b_ptype, b_tier, b_mw1, b_mw2 = int(v(r[1])), int(v(r[2])), int(v(r[3])), int(v(r[4])), int(v(r[5]))
                b_total, b_winners = int(v(r[6])), int(v(r[7]))
                already = turso_rows("SELECT pool_key FROM vault_fees WHERE pool_key=? LIMIT 1", [targ(b_pool_key)])
                if already:
                    continue
                # fee = total_pot - sum already paid to winners for this pool
                prow = turso_rows("SELECT amount FROM vault_payouts WHERE pool_key=?", [targ(b_pool_key)])
                paid_sum = sum(int(v(x[0]) or 0) for x in prow)
                b_fee = b_total - paid_sum
                if b_fee <= 0:
                    print(f"  Backfill skip {b_pool_key}: fee={b_fee}")
                    continue
                print(f"  Backfill fee {b_pool_key}: pot ${b_total/1000000:.2f} paid ${paid_sum/1000000:.2f} fee ${b_fee/1000000:.5f}")
                if DRY_RUN:
                    print(f"  [DRY RUN] would pay backfill fee ${b_fee/1000000:.5f} for {b_pool_key}")
                    continue
                pay_fee(b_pool_key, b_season, b_ptype, b_tier, b_mw1, b_mw2, b_fee)
            except Exception as e:
                print(f"  Backfill fee failed for row: {e}")
    except Exception as e:
        print(f"  Backfill scan failed: {e}")
    print("Keeper-vault done.")

if __name__ == "__main__":
    main()
