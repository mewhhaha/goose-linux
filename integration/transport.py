"""Staged DD process lanes and a public dd_fetch ABI fixture."""
from pathlib import Path
import runpy
import struct

HERE = Path(__file__).resolve().parent


def guest(src):
    """Return eight copies of the input. Invert the second copy for long matches."""
    helpers = runpy.run_path(src.parent / "tests/e2e.py")
    section, vec, name, size = (helpers[k] for k in ("wasm_section", "wasm_vec", "wasm_str", "leb_u32"))
    header = struct.pack("<IIIII", 200, 1, 0, 12, 10) + b"content-typetext/plain"
    # dd_alloc reserves the last 64 KiB. Output starts at zero. DD's
    # public dd_fetch frame ends with its body and stores its size at +12.
    def const(n):
        assert 0 <= n < 64
        return bytes([0x41, n])

    op = bytes.fromhex
    fetch = (op("01 03 7f") +  # three i32 locals, n, source and offset
             op("2000 28020c 2102 2000 2001 6a 2002 6b 2103") +
             op("4108 2002 4108 6c 360200"))
    for i in range(8):
        fetch += (const(len(header))+op("2002")+const(i)+op("6c 6a 2003 2002 fc0a0000"))
    # The fixture accepts only positive multiples of eight. Vary one
    # block so even a large-window codec must transfer multiple packets.
    fetch += (const(len(header))+op("2002 6a 2104 03 40 2004 2004 290300 427f 85 370300 "
              "2004 4108 6a 2204")+const(len(header))+op("2002 4102 6c 6a 49 0d00 0b") +
              const(len(header))+op("2002 4108 6c 6a ad 4220 86 0b"))
    funcs = [op("00 4100 0b"), op("00 41808020 0b"), op("00 4101 0b"), fetch]
    exports = [name("memory")+b"\x02\0"]
    exports += [name(k)+bytes([0, i]) for i, k in enumerate(("dd_init", "dd_alloc", "dd_state", "dd_fetch"))]
    return (b"\0asm\1\0\0\0" + section(1, vec([op(t) for t in
            ["6000017f", "60017f017f", "60027f7f017e"]])) +
            section(3, vec([bytes([i]) for i in [0, 1, 1, 2]])) + section(5, b"\1\0\x09") +
            section(7, vec(exports)) + section(10, vec([size(len(f))+f for f in funcs])) +
            section(11, vec([op("00 4100 0b")+size(len(header))+header])))


def expected(body):
    return body + bytes(x ^ 255 for x in body) + body*6


def stage(src, interpreted, representation=None):
    host = interpreted(src)

    def change(old, new):
        nonlocal host
        if host.count(old) != 1:
            raise ValueError("DD Scriptw changed at "+old)
        host = host.replace(old, new)

    # Tag every queue result, including guest errors, with DD's full handle.
    # The current generation lives only in the worker process.
    change("struct ScriptResult {", "struct ScriptResult {\n    handle: i64,")
    change("ScriptResult { lane, op,", "ScriptResult { owner, lane, op,")
    change("start_turn(io,task,out);", """start_turn(io,task,out);
                owner = task.status;
                var req = HttpRequest {};
                assert(http_parse_request(task.data[task.code_len..],49152,req) == 1);
                var input: u8[>..] = [];
                pack(req,input);""")
    change("script_execute(eng,module,lane,task.data[task.code_len..],",
           "script_execute(eng,module,lane,input,")
    change("finish_turn(lane,io,out,e);", "finish_turn(lane,io,out,e,req);")
    change("out: u8[>..]&, e: wtype::Error) {", "out: u8[>..]&, e: wtype::Error, req: const HttpRequest&) {")
    change("    script_publish(lane,op,io.local_reads", """    if op != -1 {
        assert(out.len == 42+8*req.body.len && binary::u32le(out,0) == 200);
        assert(binary::u32le(out,4) == 1 && binary::u32le(out,8) == out.len-42);
        assert(binary::u32le(out,12) == 12 && binary::u32le(out,16) == 10);
        assert(out[20..42] == "content-typetext/plain");
        deliver(lane,req,"content-type: text/plain\\n",out[42..]);
        return;
    }
    script_publish(lane,op,io.local_reads""")
    wasm = guest(src)
    driver = (HERE / "transport.goose").read_text().replace(
        "// GUEST", f"let wasm: u8[{len(wasm)}] = {list(wasm)};")
    if representation is None:
        representation = (HERE / "identity.goose").read_text()
    entry = src / "transport.goose"
    entry.write_text(host + "\n" + driver + "\n" + representation)
    return entry
