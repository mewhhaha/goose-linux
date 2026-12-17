"""DD Memory read view parity including observable iteration and Map construction."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

import read_cost as io

WORKER = r"""export default {async fetch(req,env) {
 const stub=env.M.get("73");
 const read=()=>stub.read(tx=>tx.get("k1000"));
 const seen=[];
 seen.push(await read());
 const original=Map.prototype.set;
 let assigned=0;
 Map.prototype.set=function(k,v) {
   if (k==="k1000") { assigned++; v=v.replace("1000","9000"); }
   return original.call(this,k,v);
 };
 try { seen.push(await read()); } finally { Map.prototype.set=original; }
 const next=Array.prototype[Symbol.iterator];
 let rows=0;
 Array.prototype[Symbol.iterator]=function() {
   if (this.length===10 && this[0].k==="k0991") rows++;
   return next.call(this);
 };
 try { seen.push(await read()); } finally { Array.prototype[Symbol.iterator]=next; }
 seen.push(await read());
 return Response.json([seen,assigned,rows]);
}};"""


def verify(stock, executable):
    if not __debug__ or sqlite3.sqlite_version!="3.46.1" or sha256(stock.read_bytes()).hexdigest()!=io.STOCK:
        raise SystemExit("requires assertions, pinned DD and SQLite")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        io.prepare(base,stock,"default",10,deployment=dict(io.command("default"),source=WORKER))
        value = io.value(1000).decode()
        for reference,binary in ((True,stock),(False,executable)):
            with tempfile.TemporaryDirectory() as copy:
                root = Path(copy)/"data"
                shutil.copytree(base/"data",root)
                with io.serve(binary,root,reference,None) as port:
                    for _ in range(3):
                        status,body = io.call(port,"read")
                        assert status==200 and json.loads(body)==[
                            [value,value.replace("1000","9000"),value,value],1,1
                        ],(status,body[-200:])
                print("PASS",binary.name,"ordinary, custom Map.set, array iterator, restored")


if __name__=="__main__":
    verify(*(Path(p).resolve() for p in sys.argv[1:]))
