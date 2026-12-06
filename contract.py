# Leaguezz - V43 FINAL - BOTH AGREE PAYOUT - GitHub Deploy
# Everything works in the APP. GitHub contract ONLY pays.
# App reads Turso score, both players propose same winner in app, contract pays winner address.
# Contract never reads Turso, never decides winner. It only needs the winner ADDRESS to pay.
# Deploy on GitHub: push this file + deploy-V43-FINAL.py, GitHub Action runs deploy with DEPLOYER_MNEMONIC secret.
# Agreed design: NO automatic helper. NO separate admin app. One app.
# Both creator and joiner have SETTLE button. Button shows score from Turso, not from person who pressed.
# Payout ONLY after BOTH agree on same Turso score. Admin steps in only if they disagree.
#
# How it works, in plain words:
#   1. Creator creates, joiner joins, money in safe box. Status = matched.
#   2. Match finishes, score in Turso, e.g. 2-1 = HOME.
#   3. Creator taps SETTLE, app shows Turso score + winner. Creator proposes: winner = creator.
#      Contract stores: proposedWinner = creator, proposer = creator. No money moves yet. Waiting.
#   4. Joiner taps SETTLE, app shows SAME Turso score. Joiner proposes: winner = creator.
#      Contract sees: second person agrees with first. NOW it pays creator. Status = settled.
#   5. If joiner proposes a DIFFERENT winner, contract sets status = disputed. No money moves.
#      Admin taps ADMIN SETTLE, checks Turso score, pays real winner.
#   6. Refund both = winnerCode 2. Both must agree on 2. Then each gets stake back, no fee.
#
# Box layout (112 bytes) - V42 was 96, V43 adds 16 for proposal:
#   0-31   creator address (32)
#   32-63  joiner address (32, zeros if none)
#   64-71  creatorPick uint64 (0=HOME, 1=DRAW, 2=AWAY)
#   72-79  joinerPick uint64 (255 = none)
#   80-87  stakeMicro uint64
#   88-95  status uint64 (0=OPEN, 1=MATCHED, 2=SETTLED, 3=REFUNDED, 4=DISPUTED)
#   96-103 proposedWinner uint64 (255 = none, 0=creator, 1=joiner, 2=refund)
#   104-111 proposerCode uint64 (255 = none, 0=creator proposed, 1=joiner proposed)
# Globals: bet_count, admin, fee_receiver
# Methods:
#   create      : ["create", pickStr, stakeMicro] + Group[1] USDC pay to app
#   join        : ["join", betId, pickStr] + Group[1] USDC pay to app
#   propose     : ["propose", betId, winnerCode] - creator OR joiner only, matched only. First propose stores, second same = payout, second different = disputed.
#   admin_settle: ["admin_settle", betId, winnerCode] - ADMIN ONLY, matched or disputed. Pays winner. Used when disagree or one never confirms.
#   payout      : ["payout", betId, winnerCode] - ADMIN ONLY alias to admin_settle, for old app compat.
#   refund      : ["refund", betId] - OPEN only, creator only, no fee. Matched bets use propose mode 2.
#   set_admin   : ["set_admin", newAdminAddr] - ADMIN ONLY
#   set_fee     : ["set_fee", newFeeAddr] - ADMIN ONLY
# $0.30 min, $1000 max, 5% fee on winner payout, no fee on refund.
# For Mainnet: USDC_ID = 31566704. For Testnet: 10458941. Change ONE line below before deploy.

from pyteal import *

USDC_ID = Int(10458941)  # TESTNET USDC. For MAINNET change to Int(31566704)
MIN_STAKE = Int(300000)      # $0.30
MAX_STAKE = Int(1000000000)  # $1000
NO_PICK = Int(255)
NO_PROPOSAL = Int(255)

def pick_from_str(s):
    return If(s == Bytes("HOME"), Int(0),
           If(s == Bytes("DRAW"), Int(1),
           If(s == Bytes("AWAY"), Int(2), Int(99))))

def is_valid_pick(p):
    return And(p >= Int(0), p <= Int(2))

def payout_seq(winner_code, creator, joiner, stake, fee_recv, box):
    # Pays winner or refunds both. Sets status 2 (settled) or 3 (refunded).
    # winner_code: 0=creator, 1=joiner, 2=refund both
    total = stake * Int(2)
    fee = total * Int(5) / Int(100)
    winner_amount = total - fee
    return If(winner_code == Int(0),
        Seq(
            InnerTxnBuilder.Begin(),
            InnerTxnBuilder.SetFields({
                TxnField.type_enum: TxnType.AssetTransfer,
                TxnField.xfer_asset: USDC_ID,
                TxnField.asset_receiver: creator,
                TxnField.asset_amount: winner_amount,
                TxnField.fee: Int(0),
            }),
            InnerTxnBuilder.Submit(),
            InnerTxnBuilder.Begin(),
            InnerTxnBuilder.SetFields({
                TxnField.type_enum: TxnType.AssetTransfer,
                TxnField.xfer_asset: USDC_ID,
                TxnField.asset_receiver: fee_recv,
                TxnField.asset_amount: fee,
                TxnField.fee: Int(0),
            }),
            InnerTxnBuilder.Submit(),
            BoxReplace(box, Int(88), Itob(Int(2))),
            Approve(),
        ),
        If(winner_code == Int(1),
            Seq(
                InnerTxnBuilder.Begin(),
                InnerTxnBuilder.SetFields({
                    TxnField.type_enum: TxnType.AssetTransfer,
                    TxnField.xfer_asset: USDC_ID,
                    TxnField.asset_receiver: joiner,
                    TxnField.asset_amount: winner_amount,
                    TxnField.fee: Int(0),
                }),
                InnerTxnBuilder.Submit(),
                InnerTxnBuilder.Begin(),
                InnerTxnBuilder.SetFields({
                    TxnField.type_enum: TxnType.AssetTransfer,
                    TxnField.xfer_asset: USDC_ID,
                    TxnField.asset_receiver: fee_recv,
                    TxnField.asset_amount: fee,
                    TxnField.fee: Int(0),
                }),
                InnerTxnBuilder.Submit(),
                BoxReplace(box, Int(88), Itob(Int(2))),
                Approve(),
            ),
            Seq(
                InnerTxnBuilder.Begin(),
                InnerTxnBuilder.SetFields({
                    TxnField.type_enum: TxnType.AssetTransfer,
                    TxnField.xfer_asset: USDC_ID,
                    TxnField.asset_receiver: creator,
                    TxnField.asset_amount: stake,
                    TxnField.fee: Int(0),
                }),
                InnerTxnBuilder.Submit(),
                InnerTxnBuilder.Begin(),
                InnerTxnBuilder.SetFields({
                    TxnField.type_enum: TxnType.AssetTransfer,
                    TxnField.xfer_asset: USDC_ID,
                    TxnField.asset_receiver: joiner,
                    TxnField.asset_amount: stake,
                    TxnField.fee: Int(0),
                }),
                InnerTxnBuilder.Submit(),
                BoxReplace(box, Int(88), Itob(Int(3))),
                Approve(),
            ),
        ),
    )

def approval():
    on_create = Seq(
        App.globalPut(Bytes("bet_count"), Int(0)),
        App.globalPut(Bytes("admin"), Txn.sender()),
        App.globalPut(Bytes("fee_receiver"), Txn.sender()),
        Approve(),
    )
    on_optin = Seq(
        InnerTxnBuilder.Begin(),
        InnerTxnBuilder.SetFields({
            TxnField.type_enum: TxnType.AssetTransfer,
            TxnField.xfer_asset: USDC_ID,
            TxnField.asset_receiver: Global.current_application_address(),
            TxnField.asset_amount: Int(0),
            TxnField.fee: Int(0),
        }),
        InnerTxnBuilder.Submit(),
        Approve(),
    )

    # ---- CREATE ----
    create_pick = pick_from_str(Txn.application_args[1])
    create_stake = Btoi(Txn.application_args[2])
    create_bet_id = App.globalGet(Bytes("bet_count"))
    create_box = Itob(create_bet_id)
    create_value = Concat(
        Txn.sender(),
        BytesZero(Int(32)),
        Itob(create_pick),
        Itob(NO_PICK),
        Itob(create_stake),
        Itob(Int(0)),
        Itob(NO_PROPOSAL),
        Itob(NO_PROPOSAL),
    )
    create_box_len = BoxLen(create_box)
    on_create_bet = Seq(
        create_box_len,
        Assert(Txn.application_args.length() == Int(3)),
        Assert(is_valid_pick(create_pick)),
        Assert(And(create_stake >= MIN_STAKE, create_stake <= MAX_STAKE)),
        Assert(Global.group_size() == Int(2)),
        Assert(Gtxn[1].type_enum() == TxnType.AssetTransfer),
        Assert(Gtxn[1].xfer_asset() == USDC_ID),
        Assert(Gtxn[1].sender() == Txn.sender()),
        Assert(Gtxn[1].asset_receiver() == Global.current_application_address()),
        Assert(Gtxn[1].asset_amount() == create_stake),
        Assert(Not(create_box_len.hasValue())),
        Pop(BoxCreate(create_box, Int(112))),
        BoxPut(create_box, create_value),
        App.globalPut(Bytes("bet_count"), create_bet_id + Int(1)),
        Approve(),
    )

    # ---- JOIN ----
    join_bet_id = Btoi(Txn.application_args[1])
    join_pick = pick_from_str(Txn.application_args[2])
    join_box = Itob(join_bet_id)
    join_box_val = BoxGet(join_box)
    join_creator = Extract(join_box_val.value(), Int(0), Int(32))
    join_status = Btoi(Extract(join_box_val.value(), Int(88), Int(8)))
    join_creator_pick = Btoi(Extract(join_box_val.value(), Int(64), Int(8)))
    join_stake = Btoi(Extract(join_box_val.value(), Int(80), Int(8)))
    on_join = Seq(
        join_box_val,
        Assert(Txn.application_args.length() == Int(3)),
        Assert(is_valid_pick(join_pick)),
        Assert(join_box_val.hasValue()),
        Assert(join_status == Int(0)),
        Assert(Txn.sender() != join_creator),
        Assert(join_pick != join_creator_pick),
        Assert(Global.group_size() == Int(2)),
        Assert(Gtxn[1].type_enum() == TxnType.AssetTransfer),
        Assert(Gtxn[1].xfer_asset() == USDC_ID),
        Assert(Gtxn[1].sender() == Txn.sender()),
        Assert(Gtxn[1].asset_receiver() == Global.current_application_address()),
        Assert(Gtxn[1].asset_amount() == join_stake),
        BoxReplace(join_box, Int(32), Txn.sender()),
        BoxReplace(join_box, Int(72), Itob(join_pick)),
        BoxReplace(join_box, Int(88), Itob(Int(1))),
        Approve(),
    )

    # ---- PROPOSE - both agree, then payout. No admin needed unless disagree. ----
    prop_bet_id = Btoi(Txn.application_args[1])
    prop_code = Btoi(Txn.application_args[2])
    prop_box = Itob(prop_bet_id)
    prop_val = BoxGet(prop_box)
    prop_creator = Extract(prop_val.value(), Int(0), Int(32))
    prop_joiner = Extract(prop_val.value(), Int(32), Int(32))
    prop_stake = Btoi(Extract(prop_val.value(), Int(80), Int(8)))
    prop_status = Btoi(Extract(prop_val.value(), Int(88), Int(8)))
    prop_prev_winner = Btoi(Extract(prop_val.value(), Int(96), Int(8)))
    prop_prev_proposer = Btoi(Extract(prop_val.value(), Int(104), Int(8)))
    prop_fee_recv = App.globalGet(Bytes("fee_receiver"))
    # 0 = creator called, 1 = joiner called. Caller must be creator or joiner.
    prop_caller_code = If(Txn.sender() == prop_creator, Int(0), Int(1))
    on_propose = Seq(
        prop_val,
        Assert(Txn.application_args.length() == Int(3)),
        Assert(prop_val.hasValue()),
        Assert(prop_status == Int(1)),  # ONLY matched. Open -> refund. Disputed -> admin_settle.
        Assert(Or(Txn.sender() == prop_creator, Txn.sender() == prop_joiner)),
        Assert(Or(Or(prop_code == Int(0), prop_code == Int(1)), prop_code == Int(2))),
        Assert(Global.group_size() == Int(1)),
        If(prop_prev_proposer == NO_PROPOSAL,
            # First propose: store it, wait for other. No money moves.
            Seq(
                BoxReplace(prop_box, Int(96), Itob(prop_code)),
                BoxReplace(prop_box, Int(104), Itob(prop_caller_code)),
                Approve(),
            ),
            If(prop_prev_proposer == prop_caller_code,
                # Same person again: allow changing mind before other confirms.
                Seq(
                    BoxReplace(prop_box, Int(96), Itob(prop_code)),
                    Approve(),
                ),
                If(prop_prev_winner == prop_code,
                    # Second person agrees with first: PAY NOW.
                    payout_seq(prop_code, prop_creator, prop_joiner, prop_stake, prop_fee_recv, prop_box),
                    # Second person disagrees: DISPUTED. No money moves. Admin steps in.
                    Seq(
                        BoxReplace(prop_box, Int(88), Itob(Int(4))),
                        Approve(),
                    ),
                ),
            ),
        ),
    )

    # ---- ADMIN SETTLE - only when matched or disputed. Pays winner. ----
    admin_bet_id = Btoi(Txn.application_args[1])
    admin_code = Btoi(Txn.application_args[2])
    admin_box = Itob(admin_bet_id)
    admin_val = BoxGet(admin_box)
    admin_creator = Extract(admin_val.value(), Int(0), Int(32))
    admin_joiner = Extract(admin_val.value(), Int(32), Int(32))
    admin_stake = Btoi(Extract(admin_val.value(), Int(80), Int(8)))
    admin_status = Btoi(Extract(admin_val.value(), Int(88), Int(8)))
    admin_addr = App.globalGet(Bytes("admin"))
    admin_fee_recv = App.globalGet(Bytes("fee_receiver"))
    on_admin_settle = Seq(
        admin_val,
        Assert(Txn.application_args.length() == Int(3)),
        Assert(admin_val.hasValue()),
        Assert(Txn.sender() == admin_addr),
        Assert(Or(admin_status == Int(1), admin_status == Int(4))),
        Assert(Or(Or(admin_code == Int(0), admin_code == Int(1)), admin_code == Int(2))),
        Assert(Global.group_size() == Int(1)),
        payout_seq(admin_code, admin_creator, admin_joiner, admin_stake, admin_fee_recv, admin_box),
    )

    # ---- PAYOUT alias - admin only, same as admin_settle, for old app compat ----
    on_payout_alias = Seq(
        admin_val,
        Assert(Txn.application_args.length() == Int(3)),
        Assert(admin_val.hasValue()),
        Assert(Txn.sender() == admin_addr),
        Assert(Or(admin_status == Int(1), admin_status == Int(4))),
        Assert(Or(Or(admin_code == Int(0), admin_code == Int(1)), admin_code == Int(2))),
        Assert(Global.group_size() == Int(1)),
        payout_seq(admin_code, admin_creator, admin_joiner, admin_stake, admin_fee_recv, admin_box),
    )

    # ---- REFUND - OPEN only, creator only, no fee ----
    refund_bet_id = Btoi(Txn.application_args[1])
    refund_box = Itob(refund_bet_id)
    refund_val = BoxGet(refund_box)
    refund_creator = Extract(refund_val.value(), Int(0), Int(32))
    refund_stake = Btoi(Extract(refund_val.value(), Int(80), Int(8)))
    refund_status = Btoi(Extract(refund_val.value(), Int(88), Int(8)))
    on_refund = Seq(
        refund_val,
        Assert(Txn.application_args.length() == Int(2)),
        Assert(refund_val.hasValue()),
        Assert(refund_status == Int(0)),
        Assert(Txn.sender() == refund_creator),
        Assert(Global.group_size() == Int(1)),
        InnerTxnBuilder.Begin(),
        InnerTxnBuilder.SetFields({
            TxnField.type_enum: TxnType.AssetTransfer,
            TxnField.xfer_asset: USDC_ID,
            TxnField.asset_receiver: refund_creator,
            TxnField.asset_amount: refund_stake,
            TxnField.fee: Int(0),
        }),
        InnerTxnBuilder.Submit(),
        BoxReplace(refund_box, Int(88), Itob(Int(3))),
        Approve(),
    )

    on_set_admin = Seq(
        Assert(Txn.application_args.length() == Int(2)),
        Assert(Txn.sender() == App.globalGet(Bytes("admin"))),
        App.globalPut(Bytes("admin"), Txn.application_args[1]),
        Approve(),
    )
    on_set_fee = Seq(
        Assert(Txn.application_args.length() == Int(2)),
        Assert(Txn.sender() == App.globalGet(Bytes("admin"))),
        App.globalPut(Bytes("fee_receiver"), Txn.application_args[1]),
        Approve(),
    )

    method = Txn.application_args[0]
    program = Cond(
        [Txn.application_id() == Int(0), on_create],
        [Txn.on_completion() == OnComplete.OptIn, Approve()],
        [Txn.on_completion() == OnComplete.CloseOut, Approve()],
        [Txn.on_completion() == OnComplete.UpdateApplication, Reject()],
        [Txn.on_completion() == OnComplete.DeleteApplication, Reject()],
        [Txn.on_completion() == OnComplete.ClearState, Approve()],
        [method == Bytes("optin"), on_optin],
        [method == Bytes("create"), on_create_bet],
        [method == Bytes("join"), on_join],
        [method == Bytes("propose"), on_propose],
        [method == Bytes("admin_settle"), on_admin_settle],
        [method == Bytes("payout"), on_payout_alias],
        [method == Bytes("refund"), on_refund],
        [method == Bytes("set_admin"), on_set_admin],
        [method == Bytes("set_fee"), on_set_fee],
    )
    return program

def clear():
    return Approve()

if __name__ == "__main__":
    import sys
    print(compileTeal(approval(), mode=Mode.Application, version=8))
    print("---CLEAR---", file=sys.stderr)
    print(compileTeal(clear(), mode=Mode.Application, version=8), file=sys.stderr)
