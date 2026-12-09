# Deploy Leaguezz POOL - GitHub Deploy
# GitHub: Secrets DEPLOYER_MNEMONIC + NETWORK=testnet, run workflow deploy.yml
# Local: NETWORK=testnet DEPLOYER_MNEMONIC="..." python deploy.py
# After deploy, paste New App ID + Address into Pool.java (POOL_APP_ID / POOL_APP_ADDRESS)
# Old Apps stay for old bets. Do NOT delete them.
# V50 is POOL only. V44 1v1 stays on old App, not touched.
import os, sys, base64
sys.path.insert(0, ".")
import importlib.util
_spec = importlib.util.spec_from_file_location("contract_v50", os.path.join(os.path.dirname(__file__), "contract.py"))
_mod = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_mod)
approval = _mod.approval; clear = _mod.clear
from pyteal import compileTeal, Mode
from algosdk import account, mnemonic
from algosdk.v2client import algod
from algosdk.transaction import ApplicationCreateTxn, ApplicationCallTxn, PaymentTxn, wait_for_confirmation, StateSchema

def main():
    network = os.environ.get("NETWORK", "testnet").strip().lower()
    if network not in ("testnet","mainnet"):
        print("ERROR: NETWORK must be testnet or mainnet"); return
    if network == "testnet":
        algod_url = "https://testnet-api.algonode.cloud"; usdc_id = 10458941
    else:
        algod_url = "https://mainnet-api.algonode.cloud"; usdc_id = 31566704
    m = os.environ.get("DEPLOYER_MNEMONIC","").strip().replace('"','').replace("'","")
    m = " ".join(m.split())
    if not m: raise SystemExit("ERROR: DEPLOYER_MNEMONIC is empty")
    wc = len(m.split()); print(f"Secret word count: {wc} (must be 25)")
    if wc != 25: raise SystemExit(f"ERROR: DEPLOYER_MNEMONIC has {wc} words, not 25.")
    sk = mnemonic.to_private_key(m); addr = account.address_from_private_key(sk)
    print(f"Network: {network}"); print("Deployer (will become admin + fee_receiver):", addr); print(f"USDC_ID: {usdc_id}")
    if network=="mainnet":
        print("CHECK: contract.py USDC_ID must be 31566704 for mainnet. If it is still 10458941, stop and fix it.")
    client = algod.AlgodClient("", algod_url)
    params = client.suggested_params(); params.fee = 3000; params.flat_fee = True
    approval_teal = compileTeal(approval(), mode=Mode.Application, version=8)
    clear_teal = compileTeal(clear(), mode=Mode.Application, version=8)
    comp_approval = client.compile(approval_teal); comp_clear = client.compile(clear_teal)
    approval_prog = base64.b64decode(comp_approval["result"]); clear_prog = base64.b64decode(comp_clear["result"])
    # Global: 1 byte (admin) + 2 uint (fee_bps, pool_count). Use keywords - positional order differs by SDK version and caused bytes=0 before.
    txn = ApplicationCreateTxn(sender=addr, sp=params, on_complete=0, approval_program=approval_prog, clear_program=clear_prog, global_schema=StateSchema(num_uints=2, num_byte_slices=1), local_schema=StateSchema(num_uints=0, num_byte_slices=0))
    signed = txn.sign(sk); txid = client.send_transaction(signed); print("Create tx:", txid)
    res = wait_for_confirmation(client, txid, 10); app_id = res["application-index"]
    try:
        from algosdk.logic import address as logic_address; app_addr = logic_address(app_id)
    except Exception:
        from algosdk import encoding; import hashlib
        app_addr = encoding.encode_address(hashlib.new('sha512_256', b'appID' + app_id.to_bytes(8,'big')).digest())
    print(f"New App ID: {app_id}"); print(f"New App Address: {app_addr}")
    print("Funding app with 5 ALGO...")
    params2 = client.suggested_params(); params2.fee = 1000; params2.flat_fee = True
    fund = PaymentTxn(addr, params2, app_addr, 5_000_000); txid2 = client.send_transaction(fund.sign(sk)); wait_for_confirmation(client, txid2, 10); print("Funded.")
    print("Opting app into USDC...")
    params3 = client.suggested_params(); params3.fee = 2000; params3.flat_fee = True
    optin = ApplicationCallTxn(sender=addr, sp=params3, index=app_id, on_complete=0, app_args=[b"optin"], foreign_assets=[usdc_id])
    txid3 = client.send_transaction(optin.sign(sk)); wait_for_confirmation(client, txid3, 10); print("Opted into USDC.")
    print("\n=== DONE ==="); print(f"Network: {network}"); print(f"New App ID: {app_id}"); print(f"New App Address: {app_addr}"); print(f"Admin = Deployer: {addr}")
    print("\nPaste into Pool.java:")
    if network=="testnet":
        print(f"  TESTNET_POOL_APP_ID = {app_id}L;"); print(f'  TESTNET_POOL_APP_ADDRESS = "{app_addr}";')
    else:
        print(f"  MAINNET_POOL_APP_ID = {app_id}L;"); print(f'  MAINNET_POOL_APP_ADDRESS = "{app_addr}";')
    print("Old Apps stay for old bets. Test $0.30 join on NEW App before mainnet.")
    try:
        with open(f"DEPLOY-{network}.txt","w") as f:
            f.write(f"Network: {network}\nNew App ID: {app_id}\nNew App Address: {app_addr}\nAdmin = Deployer: {addr}\n")
            if network=="testnet": f.write(f"TESTNET_POOL_APP_ID = {app_id}L;\nTESTNET_POOL_APP_ADDRESS = \"{app_addr}\";\nTESTNET_ADMIN_ADDRESS = \"{addr}\";\n")
            else: f.write(f"MAINNET_POOL_APP_ID = {app_id}L;\nMAINNET_POOL_APP_ADDRESS = \"{app_addr}\";\nMAINNET_ADMIN_ADDRESS = \"{addr}\";\n")
        print(f"Saved to DEPLOY-{network}.txt")
    except Exception as e: print("Could not save file:", e)

if __name__ == "__main__": main()
