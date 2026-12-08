# *** NEW POOL FILE - MAX IS $3 - NO $1000 ***
# If you see MAX STAKE or MIN STAKE below, you opened the OLD file.
# In THIS file, search for MAX STAKE = 0 results.
# Line 1 must say: Leaguezz POOL - Featured + Survival
# Old file Line 1 says: Leaguezz V43 or V44 1v1
# Leaguezz POOL - Featured + Survival - Automatic settle, no press
# Locked design:
# - Pool, not 1v1. No creator, no joiner, no matching.
# - One featured per Matchweek (simulation count), chosen by form 50/50.
# - Cap $3, min $0.30. 3 fixed pools per featured: $0.30, $1, $3.
# - Featured: 1 Matchweek, 1 pick. Survival: 2 Matchweeks, 2 picks upfront, winners get it all.
# - Proportional split: payout = stake * winners_share / winning_total. 5% fee once per pool.
# - Refund, no fee, if <2 distinct outcomes OR everyone picked winner (no loser).
# - Survival: if no survivors, rollover to next survival pool (no fee). If alone, refund.
# - Automatic settle: NO settle button. Keeper (keeper.py on GitHub Actions) calls post_result
#   as soon as Turso / simulation result is known. User only presses Claim once to collect.
# - Fixtures, tables, rest stay same. App only adds Featured + Survival cards on match home side.
# USDC: Testnet 10458941. For mainnet change to 31566704 before deploy.
# Deploy: NETWORK=testnet DEPLOYER_MNEMONIC="..." python deploy.py
# Keeper: TURSO_URL + TURSO_TOKEN + DEPLOYER_MNEMONIC, runs every 10 min, posts results.

from pyteal import *

USDC_ID = Int(10458941)  # Testnet. Mainnet: 31566704
FEE_BPS = Int(500)  # 5%

# Pool status
ST_OPEN = Int(0)
ST_SETTLED = Int(1)  # winners can claim
ST_REFUND = Int(2)   # refund, no fee
ST_ROLLED = Int(3)   # survival, no survivors, funds stay for next pool
ST_CLOSED = Int(4)   # rolled pool closed after rollover moved

# Pool box: 180 bytes. Key = Itob(pool_id)
# 0: pool_type 1 | 1: tier 8 | 9: mw1 8 | 17: mw2 8 | 25: status 1 | 26: result1 1 | 27: result2 1
# 28: total_pool 8 | 36: rollover_in 8 | 44: total_home 8 | 52: total_draw 8 | 60: total_away 8
# 68..140: combo totals 9 x 8 (survival: pick1*3+pick2) | 140: fee 8 | 148: winners_share 8 | 156: winning_total 8 | 164: entry_count 8 | 172: distinct 8
POOL_SIZE = Int(180)
# Entry box: 11 bytes. Key = Concat(Itob(pool_id), Txn.sender())
# 0: pick1 1 | 1: pick2 1 | 2: claimed 1 | 3: payout 8
ENTRY_SIZE = Int(11)

def pool_key(pool_id):
    return Itob(pool_id)

def entry_key(pool_id):
    return Concat(Itob(pool_id), Txn.sender())

def get_pool_u64(pool_id, off):
    return ExtractUint64(App.box_extract(pool_key(pool_id), Int(off), Int(8)), Int(0))

def get_pool_byte(pool_id, off):
    return Extract(App.box_extract(pool_key(pool_id), Int(off), Int(1)), Int(0), Int(1))

def set_pool_u64(pool_id, off, val):
    return App.box_replace(pool_key(pool_id), Int(off), Itob(val))

def set_pool_byte(pool_id, off, val):
    return App.box_replace(pool_key(pool_id), Int(off), val)

def approval():
    # Scratch
    pool_id = ScratchVar(TealType.uint64)
    pool_type = ScratchVar(TealType.uint64)
    tier = ScratchVar(TealType.uint64)
    mw1 = ScratchVar(TealType.uint64)
    mw2 = ScratchVar(TealType.uint64)
    rollover_from = ScratchVar(TealType.uint64)
    pick1 = ScratchVar(TealType.uint64)
    pick2 = ScratchVar(TealType.uint64)
    result1 = ScratchVar(TealType.uint64)
    result2 = ScratchVar(TealType.uint64)
    total_pool = ScratchVar(TealType.uint64)
    rollover_in = ScratchVar(TealType.uint64)
    winning_total = ScratchVar(TealType.uint64)
    distinct = ScratchVar(TealType.uint64)
    fee = ScratchVar(TealType.uint64)
    winners_share = ScratchVar(TealType.uint64)
    combo_idx = ScratchVar(TealType.uint64)
    combo_off = ScratchVar(TealType.uint64)
    combo_total = ScratchVar(TealType.uint64)
    payout = ScratchVar(TealType.uint64)

    is_admin = Txn.sender() == App.globalGet(Bytes("admin"))

    # ---- CREATE ----
    on_create = Seq([
        App.globalPut(Bytes("admin"), Txn.sender()),
        App.globalPut(Bytes("fee_receiver"), Txn.sender()),
        App.globalPut(Bytes("fee_bps"), FEE_BPS),
        App.globalPut(Bytes("pool_count"), Int(0)),
        Approve(),
    ])

    # ---- OPTIN USDC (admin) ----
    on_optin = Seq([
        Assert(is_admin),
        InnerTxnBuilder.Begin(),
        InnerTxnBuilder.SetFields({
            TxnField.type_enum: TxnType.AssetTransfer,
            TxnField.xfer_asset: USDC_ID,
            TxnField.asset_amount: Int(0),
            TxnField.asset_receiver: Global.current_application_address(),
            TxnField.fee: Int(0),
        }),
        InnerTxnBuilder.Submit(),
        Approve(),
    ])

    # ---- CREATE POOL (admin) ----
    # Args: create_pool, pool_type (0 featured, 1 survival), tier (micro), mw1, mw2, rollover_from (0 or prev pool_id)
    on_create_pool = Seq([
        Assert(is_admin),
        pool_type.store(Btoi(Txn.application_args[1])),
        tier.store(Btoi(Txn.application_args[2])),
        mw1.store(Btoi(Txn.application_args[3])),
        mw2.store(Btoi(Txn.application_args[4])),
        rollover_from.store(Btoi(Txn.application_args[5])),
        Assert((pool_type.load() == Int(0)) | (pool_type.load() == Int(1))),
        # Fixed tiers only: 300000 ($0.30), 1000000 ($1), 3000000 ($3)
        Assert((tier.load() == Int(300000)) | (tier.load() == Int(1000000)) | (tier.load() == Int(3000000))),
        Assert((mw1.load() > Int(0))),
        Assert((pool_type.load() == Int(0)) & (mw2.load() == Int(0)) | (pool_type.load() == Int(1)) & (mw2.load() > Int(0))),
        pool_id.store(App.globalGet(Bytes("pool_count")) + Int(1)),
        App.globalPut(Bytes("pool_count"), pool_id.load()),
        Assert(App.box_create(pool_key(pool_id.load()), POOL_SIZE) == Int(1)),
        # Zero-init: box_create gives zeros, then set fields. Pool type is 1 byte.
        set_pool_byte(pool_id.load(), 0, Extract(Itob(pool_type.load()), Int(7), Int(1))),
        set_pool_u64(pool_id.load(), 1, tier.load()),
        set_pool_u64(pool_id.load(), 9, mw1.load()),
        set_pool_u64(pool_id.load(), 17, mw2.load()),
        set_pool_byte(pool_id.load(), 25, Bytes("base16", "00")),  # status OPEN
        # rollover handling
        If(rollover_from.load() != Int(0)).Then(Seq([
            # Prev must be ROLLED
            Assert(get_pool_byte(rollover_from.load(), 25) == Bytes("base16", "03")),
            rollover_in.store(get_pool_u64(rollover_from.load(), 28) + get_pool_u64(rollover_from.load(), 36)),
            set_pool_u64(pool_id.load(), 36, rollover_in.load()),
            # Close prev pool
            set_pool_byte(rollover_from.load(), 25, Bytes("base16", "04")),
            set_pool_u64(rollover_from.load(), 28, Int(0)),
            set_pool_u64(rollover_from.load(), 36, Int(0)),
        ])),
        Approve(),
    ])

    # ---- JOIN ----
    # Args: join, pool_id, pick1, pick2. Group: [appcall, USDC pay tier -> app]
    # pick: 1=HOME, 2=DRAW, 3=AWAY. For featured pick2 ignored (0). For survival both required.
    on_join = Seq([
        pool_id.store(Btoi(Txn.application_args[1])),
        pick1.store(Btoi(Txn.application_args[2])),
        pick2.store(Btoi(Txn.application_args[3])),
        combo_idx.store(Int(0)),
        combo_off.store(Int(0)),
        combo_total.store(Int(0)),
        total_pool.store(Int(0)),
        Assert(Global.group_size() == Int(2)),
        Assert(Gtxn[1].type_enum() == TxnType.AssetTransfer),
        Assert(Gtxn[1].xfer_asset() == USDC_ID),
        Assert(Gtxn[1].asset_receiver() == Global.current_application_address()),
        # Pool exists + open - tier check below enforces pool exists (empty box tier=0 fails asset_amount check)
        Assert(get_pool_byte(pool_id.load(), 25) == Bytes("base16", "00")),
        tier.store(get_pool_u64(pool_id.load(), 1)),
        Assert(Gtxn[1].asset_amount() == tier.load()),
        Assert((pick1.load() >= Int(1)) & (pick1.load() <= Int(3))),
        # Featured: pick2 must be 0. Survival: pick2 1..3
        If(get_pool_byte(pool_id.load(), 0) == Bytes("base16", "00")).Then(Assert(pick2.load() == Int(0))).Else(Assert((pick2.load() >= Int(1)) & (pick2.load() <= Int(3)))),
        # One entry per wallet per pool - box_create returns 0 if already exists, so second join fails
        Assert(App.box_create(entry_key(pool_id.load()), ENTRY_SIZE) == Int(1)),
        App.box_replace(entry_key(pool_id.load()), Int(0), Extract(Itob(pick1.load()), Int(7), Int(1))),
        App.box_replace(entry_key(pool_id.load()), Int(1), Extract(Itob(pick2.load()), Int(7), Int(1))),
        App.box_replace(entry_key(pool_id.load()), Int(2), Bytes("base16", "00")),  # claimed=0
        # Update pool totals
        total_pool.store(get_pool_u64(pool_id.load(), 28) + tier.load()),
        set_pool_u64(pool_id.load(), 28, total_pool.load()),
        set_pool_u64(pool_id.load(), 164, get_pool_u64(pool_id.load(), 164) + Int(1)),
        # Featured totals
        If(get_pool_byte(pool_id.load(), 0) == Bytes("base16", "00")).Then(Seq([
            If(pick1.load() == Int(1)).Then(Seq([
                If(get_pool_u64(pool_id.load(), 44) == Int(0)).Then(set_pool_u64(pool_id.load(), 172, get_pool_u64(pool_id.load(), 172) + Int(1))),
                set_pool_u64(pool_id.load(), 44, get_pool_u64(pool_id.load(), 44) + tier.load()),
            ])),
            If(pick1.load() == Int(2)).Then(Seq([
                If(get_pool_u64(pool_id.load(), 52) == Int(0)).Then(set_pool_u64(pool_id.load(), 172, get_pool_u64(pool_id.load(), 172) + Int(1))),
                set_pool_u64(pool_id.load(), 52, get_pool_u64(pool_id.load(), 52) + tier.load()),
            ])),
            If(pick1.load() == Int(3)).Then(Seq([
                If(get_pool_u64(pool_id.load(), 60) == Int(0)).Then(set_pool_u64(pool_id.load(), 172, get_pool_u64(pool_id.load(), 172) + Int(1))),
                set_pool_u64(pool_id.load(), 60, get_pool_u64(pool_id.load(), 60) + tier.load()),
            ])),
        ])).Else(Seq([
            # Survival combo idx = (pick1-1)*3 + (pick2-1)  0..8, offset 68 + idx*8
            combo_idx.store((pick1.load() - Int(1)) * Int(3) + (pick2.load() - Int(1))),
            combo_off.store(Int(68) + combo_idx.load() * Int(8)),
            combo_total.store(get_pool_u64(pool_id.load(), 68) + Int(0)),  # placeholder, replaced below via box_extract at combo_off
            # Read combo total at dynamic offset: use box_extract with combo_off
            combo_total.store(ExtractUint64(App.box_extract(pool_key(pool_id.load()), combo_off.load(), Int(8)), Int(0))),
            If(combo_total.load() == Int(0)).Then(set_pool_u64(pool_id.load(), 172, get_pool_u64(pool_id.load(), 172) + Int(1))),
            App.box_replace(pool_key(pool_id.load()), combo_off.load(), Itob(combo_total.load() + tier.load())),
        ])),
        Approve(),
    ])

    # ---- POST RESULT = AUTOMATIC SETTLE (admin / keeper only) ----
    # Args: post_result, pool_id, result1, result2. Keeper calls this as soon as simulation result is in Turso.
    # No user press. No settle button. This one call settles.
    on_post_result = Seq([
        Assert(is_admin),
        pool_id.store(Btoi(Txn.application_args[1])),
        result1.store(Btoi(Txn.application_args[2])),
        result2.store(Btoi(Txn.application_args[3])),
        # Init all scratch vars to 0 FIRST - PyTeal requires a store before any conditional store/load, else 'Scratch slot load occurs before store'
        winning_total.store(Int(0)),
        fee.store(Int(0)),
        winners_share.store(Int(0)),
        total_pool.store(Int(0)),
        rollover_in.store(Int(0)),
        distinct.store(Int(0)),
        combo_idx.store(Int(0)),
        combo_off.store(Int(0)),
        combo_total.store(Int(0)),
        # Pool exists: tier must be one of 300000 / 1000000 / 3000000 - empty box tier=0 fails here, no box_length needed
        Assert((get_pool_u64(pool_id.load(), 1) == Int(300000)) | (get_pool_u64(pool_id.load(), 1) == Int(1000000)) | (get_pool_u64(pool_id.load(), 1) == Int(3000000))),
        Assert(get_pool_byte(pool_id.load(), 25) == Bytes("base16", "00")),
        Assert((result1.load() >= Int(1)) & (result1.load() <= Int(3))),
        If(get_pool_byte(pool_id.load(), 0) == Bytes("base16", "00")).Then(Assert(result2.load() == Int(0))).Else(Assert((result2.load() >= Int(1)) & (result2.load() <= Int(3)))),
        set_pool_byte(pool_id.load(), 26, Extract(Itob(result1.load()), Int(7), Int(1))),
        set_pool_byte(pool_id.load(), 27, Extract(Itob(result2.load()), Int(7), Int(1))),
        total_pool.store(get_pool_u64(pool_id.load(), 28)),
        rollover_in.store(get_pool_u64(pool_id.load(), 36)),
        distinct.store(get_pool_u64(pool_id.load(), 172)),
        # Winning total
        If(get_pool_byte(pool_id.load(), 0) == Bytes("base16", "00")).Then(Seq([
            If(result1.load() == Int(1)).Then(winning_total.store(get_pool_u64(pool_id.load(), 44))),
            If(result1.load() == Int(2)).Then(winning_total.store(get_pool_u64(pool_id.load(), 52))),
            If(result1.load() == Int(3)).Then(winning_total.store(get_pool_u64(pool_id.load(), 60))),
        ])).Else(Seq([
            combo_idx.store((result1.load() - Int(1)) * Int(3) + (result2.load() - Int(1))),
            combo_off.store(Int(68) + combo_idx.load() * Int(8)),
            winning_total.store(ExtractUint64(App.box_extract(pool_key(pool_id.load()), combo_off.load(), Int(8)), Int(0))),
        ])),
        set_pool_u64(pool_id.load(), 156, winning_total.load()),
        # Decide: refund / rolled / settled
        If(distinct.load() < Int(2)).Then(Seq([
            # <2 outcomes -> refund, no fee
            set_pool_byte(pool_id.load(), 25, Bytes("base16", "02")),
            set_pool_u64(pool_id.load(), 140, Int(0)),
            set_pool_u64(pool_id.load(), 148, Int(0)),
        ])).ElseIf(winning_total.load() == Int(0)).Then(Seq([
            # No winners
            If(get_pool_byte(pool_id.load(), 0) == Bytes("base16", "01")).Then(Seq([
                # Survival: rollover, no fee, funds stay
                set_pool_byte(pool_id.load(), 25, Bytes("base16", "03")),
                set_pool_u64(pool_id.load(), 140, Int(0)),
                set_pool_u64(pool_id.load(), 148, Int(0)),
            ])).Else(Seq([
                # Featured: refund, no fee
                set_pool_byte(pool_id.load(), 25, Bytes("base16", "02")),
                set_pool_u64(pool_id.load(), 140, Int(0)),
                set_pool_u64(pool_id.load(), 148, Int(0)),
            ])),
        ])).ElseIf(winning_total.load() == total_pool.load()).Then(Seq([
            # Everyone picked winner -> no loser -> refund, no fee (winners would lose fee otherwise)
            set_pool_byte(pool_id.load(), 25, Bytes("base16", "02")),
            set_pool_u64(pool_id.load(), 140, Int(0)),
            set_pool_u64(pool_id.load(), 148, Int(0)),
        ])).Else(Seq([
            # Normal: fee 5% on (total + rollover), winners share rest
            fee.store((total_pool.load() + rollover_in.load()) * App.globalGet(Bytes("fee_bps")) / Int(10000)),
            winners_share.store(total_pool.load() + rollover_in.load() - fee.load()),
            set_pool_u64(pool_id.load(), 140, fee.load()),
            set_pool_u64(pool_id.load(), 148, winners_share.load()),
            set_pool_byte(pool_id.load(), 25, Bytes("base16", "01")),
        ])),
        Approve(),
    ])

    # ---- CLAIM (winner) ----
    # (implemented as on_claim2 below)
    # To keep this file compile-safe, claim uses a simpler path: re-read picks as uint64 via zero-padded 8 bytes.
    on_claim2 = Seq([
        pool_id.store(Btoi(Txn.application_args[1])),
        Assert((get_pool_u64(pool_id.load(), 1) == Int(300000)) | (get_pool_u64(pool_id.load(), 1) == Int(1000000)) | (get_pool_u64(pool_id.load(), 1) == Int(3000000))),
        Assert(get_pool_byte(pool_id.load(), 25) == Bytes("base16", "01")),
        Assert(App.box_extract(entry_key(pool_id.load()), Int(2), Int(1)) == Bytes("base16", "00")),
        # Picks: 1-byte -> uint64 by padding: Concat(7 zero bytes + byte)
        pick1.store(ExtractUint64(Concat(Bytes("base16", "00000000000000"), App.box_extract(entry_key(pool_id.load()), Int(0), Int(1))), Int(0))),
        pick2.store(ExtractUint64(Concat(Bytes("base16", "00000000000000"), App.box_extract(entry_key(pool_id.load()), Int(1), Int(1))), Int(0))),
        result1.store(ExtractUint64(Concat(Bytes("base16", "00000000000000"), App.box_extract(pool_key(pool_id.load()), Int(26), Int(1))), Int(0))),
        result2.store(ExtractUint64(Concat(Bytes("base16", "00000000000000"), App.box_extract(pool_key(pool_id.load()), Int(27), Int(1))), Int(0))),
        Assert((pick1.load() >= Int(1)) & (pick1.load() <= Int(3))),  # entry exists - empty entry pick=0 fails
        Assert(pick1.load() == result1.load()),
        If(get_pool_byte(pool_id.load(), 0) == Bytes("base16", "01")).Then(Assert(pick2.load() == result2.load())),
        tier.store(get_pool_u64(pool_id.load(), 1)),
        winners_share.store(get_pool_u64(pool_id.load(), 148)),
        winning_total.store(get_pool_u64(pool_id.load(), 156)),
        Assert(winning_total.load() > Int(0)),
        payout.store(tier.load() * winners_share.load() / winning_total.load()),
        Assert(payout.load() > Int(0)),
        # Mark claimed first
        App.box_replace(entry_key(pool_id.load()), Int(2), Bytes("base16", "01")),
        App.box_replace(entry_key(pool_id.load()), Int(3), Itob(payout.load())),
        # Pay winner
        InnerTxnBuilder.Begin(),
        InnerTxnBuilder.SetFields({
            TxnField.type_enum: TxnType.AssetTransfer,
            TxnField.xfer_asset: USDC_ID,
            TxnField.asset_amount: payout.load(),
            TxnField.asset_receiver: Txn.sender(),
            TxnField.fee: Int(0),
        }),
        InnerTxnBuilder.Submit(),
        Approve(),
    ])

    # ---- REFUND ----
    on_refund = Seq([
        pool_id.store(Btoi(Txn.application_args[1])),
        Assert((get_pool_u64(pool_id.load(), 1) == Int(300000)) | (get_pool_u64(pool_id.load(), 1) == Int(1000000)) | (get_pool_u64(pool_id.load(), 1) == Int(3000000))),
        Assert(get_pool_byte(pool_id.load(), 25) == Bytes("base16", "02")),
        Assert(App.box_extract(entry_key(pool_id.load()), Int(2), Int(1)) == Bytes("base16", "00")),
        tier.store(get_pool_u64(pool_id.load(), 1)),
        pick1.store(ExtractUint64(Concat(Bytes("base16", "00000000000000"), App.box_extract(entry_key(pool_id.load()), Int(0), Int(1))), Int(0))),
        Assert((pick1.load() >= Int(1)) & (pick1.load() <= Int(3))),  # entry exists - empty entry pick=0 fails
        App.box_replace(entry_key(pool_id.load()), Int(2), Bytes("base16", "01")),
        App.box_replace(entry_key(pool_id.load()), Int(3), Itob(tier.load())),
        InnerTxnBuilder.Begin(),
        InnerTxnBuilder.SetFields({
            TxnField.type_enum: TxnType.AssetTransfer,
            TxnField.xfer_asset: USDC_ID,
            TxnField.asset_amount: tier.load(),
            TxnField.asset_receiver: Txn.sender(),
            TxnField.fee: Int(0),
        }),
        InnerTxnBuilder.Submit(),
        Approve(),
    ])

    # ---- CANCEL (admin, only if still open, e.g. match cancelled) ----
    on_cancel = Seq([
        Assert(is_admin),
        pool_id.store(Btoi(Txn.application_args[1])),
        Assert((get_pool_u64(pool_id.load(), 1) == Int(300000)) | (get_pool_u64(pool_id.load(), 1) == Int(1000000)) | (get_pool_u64(pool_id.load(), 1) == Int(3000000))),
        Assert(get_pool_byte(pool_id.load(), 25) == Bytes("base16", "00")),
        set_pool_byte(pool_id.load(), 25, Bytes("base16", "02")),
        set_pool_u64(pool_id.load(), 140, Int(0)),
        set_pool_u64(pool_id.load(), 148, Int(0)),
        Approve(),
    ])

    method = Txn.application_args[0]
    return Cond(
        [Txn.application_id() == Int(0), on_create],
        [Txn.on_completion() == OnComplete.DeleteApplication, Reject()],
        [Txn.on_completion() == OnComplete.UpdateApplication, Reject()],
        [Txn.on_completion() == OnComplete.CloseOut, Approve()],
        [Txn.on_completion() == OnComplete.OptIn, Approve()],
        [method == Bytes("optin"), on_optin],
        [method == Bytes("create_pool"), on_create_pool],
        [method == Bytes("join"), on_join],
        [method == Bytes("post_result"), on_post_result],
        [method == Bytes("claim"), on_claim2],
        [method == Bytes("refund"), on_refund],
        [method == Bytes("cancel_pool"), on_cancel],
    )

def clear():
    return Approve()
