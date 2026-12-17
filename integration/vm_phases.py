"""Instrument the real staged DD VM, leaving ordinary builds uninstrumented."""
from hashlib import sha256
from pathlib import Path
import sqlite3
import sys
import tempfile

from event_loop import replace
import read_cost as io


def install(src, direct):
    path = src / "dd_isolates.goose"
    code = path.read_text()
    start = code.index("fn snapshot_text(")
    body = code[start:]
    body = replace(body, "    let start = es.units.len;", """    let alloc = clock_ns();
    let start = es.units.len;""")
    body = replace(body, "    var i = 0;", """    let convert = clock_ns();
    var i = 0;""")
    body = replace(body, """    if es.gc_host || es.gc_floor > 0 { return v_str(js_tail(es,start)); }
    return v_str(str_from_tail(es,start));""", """    let intern = clock_ns();
    let text = if es.gc_host || es.gc_floor > 0 { js_tail(es,start) } else { str_from_tail(es,start) };
    let done = clock_ns();
    resize_time += convert-alloc;
    convert_time += intern-convert;
    string_time += done-intern;
    return v_str(text);""")
    prefix = ""
    if direct:
        prefix,body = body.split("fn snapshot_map(")
        prefix += "fn snapshot_map("
    body = replace(body, "    if !snapshot_rows_valid(data)", """    resize_time = 0;
    convert_time = 0;
    string_time = 0;
    let units = es.units.len;
    let strings = es.strs.len;
    let objects = es.objs.len;
    let props = es.props.len;
    let began = clock_ns();
    if !snapshot_rows_valid(data)""")
    body = replace(body, "    let count: i64", """    let validated = clock_ns();
    let count: i64""")
    result = "    return v_obj(result);" if direct else "    return v_obj(root);"
    body = replace(body, result, r"""    let ended = clock_ns();
    let residual = ended-validated-resize_time-convert_time-string_time;
    var timer: i64 = 0;
    for _ in 100 {
        let a = clock_ns();
        timer += clock_ns()-a;
    }
    var msg: u8[>..] = [];
    format(msg,"PHASE ",count-1," ",validated-began," ",resize_time," ",convert_time," ",string_time," ",residual);
    format(msg," ",timer," ",es.units.len-units," ",es.strs.len-strings," ",es.objs.len-objects," ",es.props.len-props,"\n");
    write_stdout(msg);
    flush_stdout();
"""+result)
    path.write_text(code[:start]+"""var resize_time: i64 = 0;
var convert_time: i64 = 0;
var string_time: i64 = 0;
"""+prefix+body)


def measure(stock, rows, direct):
    if not __debug__ or sqlite3.sqlite_version!="3.46.1" or sha256(stock.read_bytes()).hexdigest()!=io.STOCK:
        raise SystemExit("requires assertions, pinned DD and SQLite")
    digests = {exe:sha256(exe.read_bytes()).hexdigest() for exe in (rows,direct)}
    assert len(set(digests.values()))==2
    print("arm round fields turn validate_ns resize_ns convert_ns string_ns materialize_residual_ns "
          "timer_100_ns units strings objects props elf_sha256".replace(" ","\t"))
    for size in (10,257,997,1000):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = io.prepare(root,stock,"default",size)
            for run,order in enumerate(((rows,direct),(direct,rows))):
                for exe in order:
                    events = []
                    status,_,_ = io.run(root,exe,False,"default",size,files,33,None,21,events=events)
                    assert status == 200 and len(events)==23
                    for turn,line in enumerate(events):
                        tag,*values = line.split()
                        assert tag==b"PHASE" and len(values)==11
                        fields,*metrics = map(int,values)
                        assert fields==size and min(metrics[:6])>0
                        assert metrics[-1]==(0 if exe==direct else 3*size+2)
                        if exe==direct:
                            assert 0<=metrics[-2]<=1
                        print("map" if exe==direct else "rows",run,size,turn,*metrics,digests[exe],sep="\t",flush=True)


if __name__=="__main__":
    if len(sys.argv)!=4:
        raise SystemExit("usage: vm_phases.py STOCK_DD ROWS_PHASE_ELF MAP_PHASE_ELF")
    measure(*(Path(p).resolve() for p in sys.argv[1:]))
