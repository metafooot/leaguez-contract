name: Keeper Vault - Pay Vault Winners
on:
  schedule:
    - cron: '*/10 * * * *'
  workflow_dispatch:
    inputs:
      dry_run:
        description: '1 = log only, send no payouts. 0 = real payouts.'
        required: false
        default: '0'
jobs:
  keeper-vault:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: '3.11' }
      - run: pip install py-algorand-sdk
      - run: NETWORK=${{ vars.NETWORK || 'testnet' }} VAULT_APP_ID=${{ secrets.VAULT_APP_ID || vars.VAULT_APP_ID }} DEPLOYER_MNEMONIC="${{ secrets.DEPLOYER_MNEMONIC }}" TURSO_URL="${{ secrets.TURSO_URL }}" TURSO_TOKEN="${{ secrets.TURSO_TOKEN }}" DRY_RUN=${{ inputs.dry_run || '0' }} python keeper-vault.py
