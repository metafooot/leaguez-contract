# Leaguezz VAULT - Way 2 - One vault, no pools on chain
# Turso decides everything. Contract only holds and pays money.
# - Join: anyone sends $0.30 / $1 / $3 USDC to vault. Turso records pick. Contract just checks amount is a valid tier.
# - Pay: ONLY keeper (admin) can pay. Keeper reads Turso, then tells vault "pay this wallet this amount".
#   Used for wins, refunds, and fee withdrawal - all the same pay method.
# - No create_pool. No settle. No pool objects. No waiting for keeper to create a pool.
# USDC: Testnet 10458941. Mainnet 31566704 - change before mainnet deploy.
# Deploy: NETWORK=testnet DEPLOYER_MNEMONIC="..." python deploy-vault.py (next step)

from pyteal import *

USDC_ID = Int(10458941)  # Testnet. Mainnet: 31566704

def approval():
    is_admin = Txn.sender() == App.globalGet(Bytes("admin"))

    # CREATE: admin = deployer, fee_receiver = deployer
    on_create = Seq([
        App.globalPut(Bytes("admin"), Txn.sender()),
        App.globalPut(Bytes("fee_receiver"), Txn.sender()),
        Approve(),
    ])

    # OPTIN USDC: admin only. Call once after deploy so vault can hold USDC.
    # Args: ["optin"]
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

    # JOIN: anyone. Must be in a group of 2 txns:
    #   Txn 0 = USDC transfer from user to vault address, amount = tier, note = "LEAGUEZZ S18 MW1 FEATURED HOME ..."
    #   Txn 1 = this app call, args: ["join", pool_type, tier, mw1, mw2, pick1, pick2]
    # Contract does NOT store pick. Turso stores it. Contract only checks money is a valid tier.
    # pool_type: 0 = FEATURED, 1 = SURVIVAL
    # tier: 300000 ($0.30) or 1000000 ($1) or 3000000 ($3)
    # pick1: 1=HOME, 2=DRAW, 3=AWAY. pick2: 0 for Featured, 1-3 for Survival.
    on_join = Seq([
        Assert(Txn.group_index() == Int(1)),
        Assert(Gtxn[0].type_enum() == TxnType.AssetTransfer),
        Assert(Gtxn[0].xfer_asset() == USDC_ID),
        Assert(Gtxn[0].sender() == Txn.sender()),
        Assert(Gtxn[0].asset_receiver() == Global.current_application_address()),
        # Tier must be one of the 3 fixed tiers, and must match the USDC amount sent
        Assert((Btoi(Txn.application_args[2]) == Int(300000)) | (Btoi(Txn.application_args[2]) == Int(1000000)) | (Btoi(Txn.application_args[2]) == Int(3000000))),
        Assert(Gtxn[0].asset_amount() == Btoi(Txn.application_args[2])),
        Assert((Btoi(Txn.application_args[1]) == Int(0)) | (Btoi(Txn.application_args[1]) == Int(1))),
        Assert(Btoi(Txn.application_args[5]) >= Int(1)),
        Assert(Btoi(Txn.application_args[5]) <= Int(3)),
        # pick2: 0 for Featured, 1-3 for Survival - we allow 0-3, Turso is source of truth
        Assert(Btoi(Txn.application_args[6]) <= Int(3)),
        Approve(),
    ])

    # PAY: admin (keeper) only. Keeper reads Turso, then pays.
    # Args: ["pay", receiver_address_32_bytes, amount_micro]
    # Used for: winner payout, refund (full stake), fee withdrawal.
    # Example: Featured pot $10, fee 5% = $0.50 stays in vault, winners share $9.50 split among winners.
    # Keeper calls pay once per winner, with that winner's share.
    on_pay = Seq([
        Assert(is_admin),
        Assert(Len(Txn.application_args[1]) == Int(32)),
        Assert(Btoi(Txn.application_args[2]) > Int(0)),
        InnerTxnBuilder.Begin(),
        InnerTxnBuilder.SetFields({
            TxnField.type_enum: TxnType.AssetTransfer,
            TxnField.xfer_asset: USDC_ID,
            TxnField.asset_amount: Btoi(Txn.application_args[2]),
            TxnField.asset_receiver: Txn.application_args[1],
            TxnField.fee: Int(0),
        }),
        InnerTxnBuilder.Submit(),
        Approve(),
    ])

    program = Cond(
        [Txn.application_id() == Int(0), on_create],
        [Txn.on_completion() == OnComplete.NoOp, Seq([
            Cond(
                [Txn.application_args[0] == Bytes("optin"), on_optin],
                [Txn.application_args[0] == Bytes("join"), on_join],
                [Txn.application_args[0] == Bytes("pay"), on_pay],
            ),
            Reject(),
        ])],
        [Txn.on_completion() == OnComplete.OptIn, Approve()],
        [Txn.on_completion() == OnComplete.CloseOut, Approve()],
        [Txn.on_completion() == OnComplete.UpdateApplication, Assert(is_admin)],
        [Txn.on_completion() == OnComplete.DeleteApplication, Assert(is_admin)],
    )
    return program

def clear():
    return Approve()
