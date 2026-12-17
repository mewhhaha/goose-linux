"""Probe the staged RPC row validator with independent byte fixtures."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import dd


def fixtures():
    empty = struct.pack("<IIBBqB",1,3,0,1,2**63-1,0)
    yield empty,True
    fields = bytearray()
    for tag,b in [(3,b""),(4,b"\0\xff"),(3,b"v1")]:
        fields.extend(struct.pack("<BI",tag,len(b))+b)
    frame = struct.pack("<I",2)+empty[4:]+fields
    yield frame,True
    for end in range(len(frame)):
        yield frame[:end],False
    yield frame+b"!",False
    for offset,value in [(0,0),(0,3),(4,2),(8,1),(9,2),(17,255),(18,4),(19,0),(24,1),(31,2)]:
        yield frame[:offset]+bytes([value])+frame[offset+1:],False
    for offset in (0,4,20,25,32):
        yield frame[:offset]+b"\xff"*4+frame[offset+4:],False


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        common = (dd.unpack_dd(root)/"src/dd_common.goose").read_text()
        start = common.index("fn get_u32_le(")
        end = common.index("\n}",common.index("fn get_i64_le(",start))+2
        code = ["import std;",common[start:end],Path(__file__).with_name("row_validation.goose").read_text(),"fn main() {"]
        for i,(sample,ok) in enumerate(fixtures()):
            code.extend([f"    let sample_{i}: u8[{len(sample)+1}] = {list(sample)+[0]};",
                         f"    assert(snapshot_rows_valid(sample_{i}[..{len(sample)}]) == {str(ok).lower()});"])
        entry = root/"row_probe.goose"
        entry.write_text("\n".join(code+["}",""]))
        subprocess.run([sys.executable,"build.py",entry],cwd=dd.ROOT,check=True)
        subprocess.run([dd.OUT/"row_probe.elf"],timeout=10,check=True)
        print("PASS",i+1,"row framing probes")
