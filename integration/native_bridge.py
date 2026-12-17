"""Construct the pinned Scriptw bridge shape without foreign host imports."""
from pathlib import Path


def fixture():
    def vector(data):
        assert len(data) < 128
        return bytes([len(data)])+data

    def section(tag, data):
        return bytes([tag])+vector(data)

    wasm = b"\0asm\x01\0\0\0"
    # dd_fetch(i32,i32) -> i64 and dd_bridge(i32 x 7) -> i32
    wasm += section(1, bytes.fromhex("02 60 02 7f 7f 01 7e 60 07 7f 7f 7f 7f 7f 7f 7f 01 7f"))
    wasm += section(3, b"\x01\0")
    wasm += section(5, b"\x01\0\x01")
    wasm += section(13, bytes.fromhex("01 00 01"))
    wasm += section(7, b"\x03"+vector(b"dd_fetch")+b"\0\0"+vector(b"dd_bridge")+b"\x04\0"+
                    vector(b"memory")+b"\x02\0")
    # suspend(7,ptr,len,3,4,5,6) then suspend(0,17,0,0,0,0,0).
    # The first reply stays on the operand stack across the second yield.
    body = bytes.fromhex("00 41 07 20 00 20 01 41 03 41 04 41 05 41 06 e2 00 "
                         "41 00 41 11 41 00 41 00 41 00 41 00 41 00 e2 00 6a ad 0b")
    return wasm+section(10, b"\x01"+vector(body))


def entry():
    wasm = fixture()
    text = Path(__file__).with_name("bridge_probe.goose").read_text()
    return text.replace("// MODULE", f"let wasm: u8[{len(wasm)}] = {list(wasm)};")
