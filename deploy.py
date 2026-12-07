# Deploy Leaguezz V44 ONE-PRESS - GitHub Deploy
# Everything in app. Contract only pays winner address.
# GitHub: set Secrets DEPLOYER_MNEMONIC + NETWORK=testnet, run workflow deploy-v43.yml
# Local: NETWORK=testnet DEPLOYER_MNEMONIC="..." python deploy-V43-FINAL.py
# Agreed design: NO automatic helper. NO separate admin app. One app.
# Both creator and joiner have SETTLE button. Button shows score from Turso.
# Payout ONLY after BOTH agree on same Turso score. Admin steps in only if disagree.
# Usage:
#   NETWORK=testnet DEPLOYER_MNEMONIC="..." python deploy-V43.py
#   NETWORK=mainnet DEPLOYER_MNEMONIC="..." python deploy-V43.py
# Mainnet: also edit contract.py USDC_ID to 31566704 before deploy.
# After deploy, paste New App ID + App Address into LeaguezzContract-V43.java
# Testnet App ID goes to TESTNET_APP_ID, Mainnet App ID goes to MAINNET_APP_ID.
# Old App 777291718 stays for old bets. Do NOT delete it.
import os, sys, base64
sys.path.insert(0, ".")
import importlib.util
_spec = importlib.util.spec_from_file_location("contract_simple", os.path.join(os.path.dirname(__file__), "contract.py"))
_mod = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_mod)
approval = _mod.approval; clear = _mod.clear
from pyteal import compileTeal, Mode
from algosdk import account, mnemonic
from algosdk.v2client import algod
from algosdk.transaction import ApplicationCreateTxn, ApplicationCallTxn, PaymentTxn, wait_for_confirmation, StateSchema

def main():
    network = os.environ.get("NETWORK", "testnet").strip().lower()
    if network not in ("testnet", "mainnet"):
        print("ERROR: NETWORK must be testnet or mainnet")
        return
    if network == "testnet":
        algod_url = "https://testnet-api.algonode.cloud"
        usdc_id = 10458941
    else:
        algod_url = "https://mainnet-api.algonode.cloud"
        usdc_id = 31566704
    m = os.environ.get("DEPLOYER_MNEMONIC", "").strip().replace('"','').replace("'","")
    # Normalize: collapse newlines / extra spaces to single spaces - GitHub secrets often have a trailing newline
    m = " ".join(m.split())
    if not m:
        raise SystemExit("ERROR: DEPLOYER_MNEMONIC is empty")
    wc = len(m.split())
    print(f"Secret word count: {wc} (must be 25)")
    if wc != 25:
        raise SystemExit(f"ERROR: DEPLOYER_MNEMONIC has {wc} words, not 25.")
    sk = mnemonic.to_private_key(m)
    addr = account.address_from_private_key(sk)
    print(f"Network: {network}")
    print("Deployer (will become admin + fee_receiver):", addr)
    print(f"USDC_ID: {usdc_id} - make sure contract.py uses same ID")
    client = algod.AlgodClient("", algod_url)
    params = client.suggested_params()
    params.fee = 3000
    params.flat_fee = True
    approval_teal = compileTeal(approval(), mode=Mode.Application, version=8)
    clear_teal = compileTeal(clear(), mode=Mode.Application, version=8)
    comp_approval = client.compile(approval_teal)
    comp_clear = client.compile(clear_teal)
    approval_prog = base64.b64decode(comp_approval["result"])
    clear_prog = base64.b64decode(comp_clear["result"])
    # Global: 1 uint (bet_count) + 2 bytes (admin, fee_receiver)
    txn = ApplicationCreateTxn(sender=addr, sp=params, on_complete=0, approval_program=approval_prog, clear_program=clear_prog, global_schema=StateSchema(1, 2), local_schema=StateSchema(0, 0))
    signed = txn.sign(sk)
    txid = client.send_transaction(signed)
    print("Create tx:", txid)
    res = wait_for_confirmation(client, txid, 10)
    app_id = res["application-index"]
    try:
        from algosdk.logic import address as logic_address
        app_addr = logic_address(app_id)
    except Exception:
        from algosdk import encoding
        import hashlib
        app_addr = encoding.encode_address(hashlib.new('sha512_256', b'appID' + app_id.to_bytes(8, 'big')).digest())
    print(f"New App ID: {app_id}")
    print(f"New App Address: {app_addr}")
    print("Funding app with 5 ALGO...")
    params2 = client.suggested_params(); params2.fee = 1000; params2.flat_fee = True
    fund = PaymentTxn(addr, params2, app_addr, 5_000_000)
    txid2 = client.send_transaction(fund.sign(sk))
    wait_for_confirmation(client, txid2, 10)
    print("Funded.")
    print("Opting app into USDC...")
    params3 = client.suggested_params(); params3.fee = 2000; params3.flat_fee = True
    optin = ApplicationCallTxn(sender=addr, sp=params3, index=app_id, on_complete=0, app_args=[b"optin"], foreign_assets=[usdc_id])
    txid3 = client.send_transaction(optin.sign(sk))
    wait_for_confirmation(client, txid3, 10)
    print("Opted into USDC.")
    print("\n=== DONE ===")
    print(f"Network: {network}")
    print(f"New App ID: {app_id}")
    print(f"New App Address: {app_addr}")
    print(f"Admin = Deployer: {addr}")
    print(f"\nPaste into LeaguezzContract-V43.java:")
    if network == "testnet":
        print(f"  TESTNET_APP_ID = {app_id}L;")
        print(f'  TESTNET_APP_ADDRESS = "{app_addr}";')
    else:
        print(f"  MAINNET_APP_ID = {app_id}L;")
        print(f'  MAINNET_APP_ADDRESS = "{app_addr}";')
    print("Old App 777291718 stays for old bets. Test $0.30 create on NEW App before mainnet.")
    # Save result so you can copy it without scrolling
    try:
        with open(f"V44-DEPLOY-{network}.txt","w") as f:
            f.write(f"Network: {network}\nNew App ID: {app_id}\nNew App Address: {app_addr}\nAdmin = Deployer: {addr}\n")
            if network=="testnet":
                f.write(f"TESTNET_APP_ID = {app_id}L;\nTESTNET_APP_ADDRESS = \"{app_addr}\";\nTESTNET_ADMIN_ADDRESS = \"{addr}\";\n")
            else:
                f.write(f"MAINNET_APP_ID = {app_id}L;\nMAINNET_APP_ADDRESS = \"{app_addr}\";\nMAINNET_ADMIN_ADDRESS = \"{addr}\";\n")
        print(f"Saved to V44-DEPLOY-{network}.txt")
    except Exception as e:
        print("Could not save file:", e)

if __name__ == "__main__":
    main()
