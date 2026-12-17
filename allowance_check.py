# allowance_check.py
from web3 import Web3
import json

def check_allowances(private_key):
    w3 = Web3(Web3.HTTPProvider("https://testnet-rpc.iopn.tech"))
    account = w3.eth.account.from_key(private_key)
    
    ERC20_ABI = [{
        "constant": True,
        "inputs": [
            {"name": "_owner", "type": "address"},
            {"name": "_spender", "type": "address"}
        ],
        "name": "allowance",
        "outputs": [{"name": "remaining", "type": "uint256"}],
        "type": "function"
    }]
    
    router = "0xB489bce5c9c9364da2D1D1Bc5CE4274F63141885"
    
    tokens = {
        "WOPN": "0xbc022c9deb5af250a526321d16ef52e39b4dbd84",
        "OPNT": "0x2aEc1Db9197Ff284011A6A1d0752AD03F5782B0d",
    }
    
    for name, address in tokens.items():
        try:
            token = w3.eth.contract(address=address, abi=ERC20_ABI)
            allowance = token.functions.allowance(account.address, router).call()
            print(f"{name} allowance for router: {allowance}")
        except Exception as e:
            print(f"Error checking {name}: {e}")

check_allowances("ВАШ_ПРИВАТНЫЙ_КЛЮЧ")