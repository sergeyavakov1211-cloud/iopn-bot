# contracts_info.py
from web3 import Web3

def check_contracts():
    w3 = Web3(Web3.HTTPProvider("https://testnet-rpc.iopn.tech"))
    
    router = "0xB489bce5c9c9364da2D1D1Bc5CE4274F63141885"
    
    # Проверяем код контракта
    print("=== КОНТРАКТ РОУТЕРА ===")
    code = w3.eth.get_code(router)
    print(f"Code length: {len(code)} bytes")
    print(f"Is contract: {len(code) > 2}")
    
    # Проверяем методы
    print("\n=== ПРОВЕРКА МЕТОДОВ ===")
    try:
        # Попробуем вызвать простой view метод
        call_data = w3.eth.call({
            'to': router,
            'data': '0x06fdde03'  # name() signature
        })
        print(f"Router response: {call_data.hex()}")
    except Exception as e:
        print(f"Error calling router: {e}")
    
    print("\n=== ПРОВЕРКА WETH ===")
    weth = "0x4200000000000000000000000000000000000006"
    weth_code = w3.eth.get_code(weth)
    print(f"WETH code length: {len(weth_code)} bytes")

check_contracts()