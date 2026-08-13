from scanner.rpc.client import RpcError
from scanner.store import ZERO_ADDRESS
from scanner.tokens import (
    NAME_SELECTOR,
    SYMBOL_SELECTOR,
    decode_abi_string,
    fetch_token_meta,
)


def abi_string(text: str) -> bytes:
    raw = text.encode()
    pad = (32 - len(raw) % 32) % 32
    return (32).to_bytes(32, "big") + len(raw).to_bytes(32, "big") + raw + b"\x00" * pad


def test_decode_abi_string():
    assert decode_abi_string(abi_string("USD Coin")) == "USD Coin"


def test_decode_bytes32_right_stripped():
    assert decode_abi_string(b"USDT" + b"\x00" * 28) == "USDT"


def test_decode_empty_or_garbage_is_none():
    assert decode_abi_string(b"") is None
    assert decode_abi_string(b"\x00" * 32) is None
    assert decode_abi_string(bytes(range(64))) is None


async def test_fetch_zero_address_skips_rpc():
    class Boom:
        async def eth_call(self, *a, **k):
            raise AssertionError("native token must not call RPC")

    name, symbol, ok = await fetch_token_meta(Boom(), ZERO_ADDRESS)
    assert (name, symbol, ok) == ("Native", "ETH", 1)


async def test_fetch_revert_stores_ok_zero():
    class Reverting:
        async def eth_call(self, *a, **k):
            raise RpcError(-32000, "execution reverted")

    name, symbol, ok = await fetch_token_meta(Reverting(), "0x" + "11" * 20)
    assert ok == 0
    assert name == ""
    assert symbol == ""


async def test_fetch_name_and_symbol():
    class Client:
        async def eth_call(self, to, data, block="latest"):
            if data == NAME_SELECTOR:
                return abi_string("USD Coin")
            if data == SYMBOL_SELECTOR:
                return abi_string("USDC")
            return b""

    name, symbol, ok = await fetch_token_meta(Client(), "0x" + "11" * 20)
    assert (name, symbol, ok) == ("USD Coin", "USDC", 1)
