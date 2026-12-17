"""Stock-generated Memory fixtures for DD and its SQLite provider. Disposable only."""
from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

import read_cost as io

# Pin the exact projection, including the NULL-key revision row, independently
# of the JS result. Do not implement it at the Linux boundary.
QUERY = "SELECT NULL AS item_key,COALESCE((SELECT max_version FROM memory_meta WHERE worker=?1 AND binding=?2 AND entity_key=?3),0),NULL UNION ALL SELECT item_key,value,encoding FROM memory_state WHERE worker=?1 AND binding=?2 AND entity_key=?3 AND deleted=0 ORDER BY item_key"
JS = '''export default {async fetch(req,env) {
 const m=env.M.get("73");
 let expired;
 const result=await m.read(tx=>{
   expired=tx;
   const v=tx.get("k1000");
   return [v,tx.get("k1000"),tx.get("absent"),tx.get("dead"),
     tx.list({prefix:"k099",reverse:true,limit:2}),tx.list({limit:0}),tx.list().length];
 });
 let stale=false;
 try {expired.get("k1000");} catch(e) {stale=e.message==="memory snapshot handle has expired";}
 let sync=false;
 try {await m.read(tx=>Promise.resolve(1));} catch(e) {sync=e.message==="memory.read callback must be synchronous";}
 let thrown=false;
 try {await m.read(tx=>{throw new Error("callback");});} catch(e) {thrown=e.message==="callback";}
 const last=await m.read(tx=>tx.get("k0999"));
 return Response.json([result,stale,sync,thrown,last]);
}};'''


def fixture(directory,stock,mode):
    files = io.prepare(directory,stock,mode,1000)
    assert files == ["shard-12.db"]
    if mode=="default":
        with io.stock(stock,directory) as (_,_,post):
            post("/v1/deploy",dict(io.command(mode),source=JS))
    path = directory/"data/state"/files[0]
    with closing(sqlite3.connect(path)) as db,db:
        db.execute("INSERT INTO memory_state VALUES(?,?,?,?,?,?,?,?)",
                   ("w","M","73","dead",io.encoded(1),"v1",1,1))
        rows = db.execute(QUERY,("w","M","73")).fetchall()
        assert rows[0] == (None,1,None)
        assert rows[1:] == [(f"k{i:04d}",io.encoded(i),"v1") for i in range(1,1001)]
        assert db.execute(QUERY,("w","M","empty")).fetchall() == [(None,0,None)]
        assert db.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        layout = db.execute("SELECT name,pagetype,count(*) FROM dbstat WHERE name LIKE '%memory_state%' GROUP BY 1,2 ORDER BY 1,2").fetchall()
        assert (pages <= 128) == (mode=="compact")
        assert {table for table,kind,_ in layout if kind=="internal"} == {
            "memory_state","sqlite_autoindex_memory_state_1"}
        print(mode,"pages",pages,layout,flush=True)
    return path


def verify(stock,elf):
    assert sha256(stock.read_bytes()).hexdigest()==io.STOCK
    name = io.value(1000).decode()
    prev = io.value(999).decode()
    page = [dict(key=f"k{i:04d}",value=io.value(i).decode()) for i in (999,998)]
    expected = [[name,name,None,None,page,[],1000],True,True,True,prev]
    for mode in ("default","compact"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = fixture(root,stock,mode)
            for reference,binary in ((True,stock),(False,elf)):
                with tempfile.TemporaryDirectory() as copy, ExitStack() as servers, ExitStack() as readers:
                    data = Path(copy)/"data"
                    shutil.copytree(root/"data",data)
                    readers.enter_context(io.pinned(data/"state"/db.name,33))
                    port = servers.enter_context(io.serve(binary,data,reference,None))
                    for _ in range(2):
                        status,body=io.call(port,"read")
                        assert status==200,body[:200]
                        if mode=="default":
                            assert json.loads(body)==expected,body[:180]
                        else:
                            assert body==name.encode()
                    assert io.call(port,"healthz")== (200,b'{"ok":true}')
                    print(mode,"stock" if reference else "direct",status,flush=True)


def snapshot_limits(stock,exe):
    # The SQLite cap counts projected bytes. A backslash is escaped again
    # when DD wraps the structured BLOB in its outer JSON string.
    for raw in ("a"*440, "\\"*220, "b"*510):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            io.prepare(root,stock,"default",1000)
            data = root/"data"
            db = data/"state/shard-12.db"
            blob = json.dumps({"$dd":1,"o":[],"r":raw},separators=(",",":")).encode()
            projected = 1000*(7+len(blob))
            expected = json.dumps(dict(version="1",items=[
                dict(k=f"k{i:04d}",v=blob.decode(),e="v1") for i in range(1,1001)
            ]),separators=(",",":"))
            assert (projected>524288)==(len(raw)==510)
            with closing(sqlite3.connect(db)) as conn, conn:
                assert conn.execute("UPDATE memory_state SET value=?",(blob,)).rowcount==1000
                assert conn.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
            for ref,binary in [(True,stock),(False,exe)]:
                with tempfile.TemporaryDirectory() as clone:
                    copy = Path(clone)/"data"
                    shutil.copytree(data,copy)
                    with io.serve(binary,copy,ref,None) as port:
                        for _ in range(2):
                            status,body=io.call(port,"read")
                            if projected>524288 and not ref:
                                assert status==500 and b"memory snapshot load failed" in body
                            else:
                                assert status==200 and body==raw.encode(),(status,body[:100])
                            assert io.call(port,"healthz")== (200,b'{"ok":true}')
                        print("snapshot projected/JSON bytes",projected,len(expected),
                              "stock" if ref else "direct",status,flush=True)



def json_edges(stock, exe):
    # Exercise long RPC text with an initial ASCII run, non-BMP scalars,
    # escaped controls and quotes. Also check JSON.parse rejects invalid
    # spans, including a control immediately after an ordinary span.
    source = r'''export default {async fetch(req,env) {
 const text=await env.M.get("73").read(tx=>tx.get("k1000"));
 const v=JSON.parse(JSON.stringify(text));
 const invalid=['"abc\nxyz"','"abc\\x"','"abc\\u000q"','"abc','"abc\\'];
 let errors=0;
 for(const item of invalid) {
   try { JSON.parse(item); } catch(e) { if(e.name==="SyntaxError") errors++; }
 }
 const doc='{"n":1,"n":"last","\\u006b":"escaped","k":"winner","2":2,"1":1,"__proto__":{"ok":true},"nested":[{"n":"child"}]}';
 const result=JSON.parse(doc,(key,value)=>key==="n" ? value+"!" : value);
 const many="p".repeat(129);
 const tail=JSON.parse('{"'+many+'":"long","":"empty","emoji":"\\uD83E\\uDEBF"}');
 const additional=['{"n": "one" "n": "two"}','{"n":"bad\\uD8X0"}','{"n":1,}','{"n":"abc\\'] ;
 for(const item of additional) {
   try { JSON.parse(item); } catch(e) { if(e.name==="SyntaxError") errors++; }
 }
 // Repeat a key prefix, then change its order or spelling. Include
 // nested values so the next object completes before the outer one.
 const shapes=JSON.parse('[{"a":1,"b":2},{"a":3,"b":4,"a":5},{"a":6,"\\u0062":7},'+
  '{"b":8,"a":{"a":9,"b":10}},{"a":false,"b":null},{"a":true,"b":[]}]');
 const special=JSON.parse('[{"__proto__":9,"2":3,"":1},{"__proto__":2,"2":5,"":4}]');
 const names=JSON.parse('[{"\\u0061":0,"\\u0001":1},{"a":1,"\\u0001":2},{"🪿":4},{"🪿":5}]');
 const bad=['[{"a":1},{"a":}]','[{"abc":1},{"abc":1,}]','[{"\\u0001":1},{"\u0001":0}]',
  '[{"a":1},{"a":false "a":1}]','[{"a":1},{"a" 2}]'];
 for(const item of bad) {
   try { JSON.parse(item); } catch(e) { if(e.name==="SyntaxError") errors++; }
 }
 return Response.json([text,v,errors,result.n,result.k,result.__proto__.ok,result.nested[0].n,
                       Object.keys(result),tail[many],tail[""],tail.emoji,JSON.parse(doc).n,
                       shapes,special[1].__proto__,Object.keys(special[1]),names]);
}};'''
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        spec = dict(io.command("default"),source=source)
        io.prepare(root,stock,"default",1000,deployment=spec)
        value = 'a'*256+'é字🪿\n"\t\\\x00'+'z'*128
        blob = json.dumps({"$dd":1,"o":[],"r":value},ensure_ascii=False,separators=(",",":")).encode()
        with closing(sqlite3.connect(root/"data/state/shard-12.db")) as db,db:
            assert db.execute("UPDATE memory_state SET value=? WHERE item_key='k1000'",(blob,)).rowcount==1
            assert db.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
        for reference,binary in ((True,stock),(False,exe)):
            with tempfile.TemporaryDirectory() as tmpcopy:
                copy = Path(tmpcopy)/"data"
                shutil.copytree(root/"data",copy)
                with io.serve(binary,copy,reference,None) as port:
                    for _ in range(3):
                        status,body = io.call(port,"read")
                        assert status==200 and json.loads(body)==[
                            value,value,14,"last!","winner",True,"child!",
                            ["1","2","n","k","__proto__","nested"],"long","empty","🪿","last",
                            [{"a":1,"b":2},{"a":5,"b":4},{"a":6,"b":7},
                             {"b":8,"a":{"a":9,"b":10}},{"a":False,"b":None},{"a":True,"b":[]}],
                            2,["2","__proto__",""],
                            [{"a":0,"\x01":1},{"a":1,"\x01":2},{"🪿":4},{"🪿":5}]
                        ],(status,body[-100:])
                    print("JSON text and errors","stock" if reference else "direct",status,flush=True)



def snapshot_fallback(stock,exe):
    # A guest can observe the exact JSON text. A getter must run once
    # per original parse access. Do not speculatively invoke it.
    source = r'''export default {async fetch(req,env) {
 const read = () => env.M.get("73").read(tx=>tx.get("k1000"));
 const original = JSON.parse;
 let gets=0;
 const seen=[];
 function observe(s,...args) {
    if(typeof s==='string' && s.startsWith('{"version":"')) seen.push(s);
    return original(s,...args);
 }
 const first = await read();
 JSON.parse = observe;
 const second = await read();
 Object.defineProperty(JSON,"parse",{configurable:true,get(){gets++;return observe;}});
 const third = await read();
 Object.defineProperty(JSON,"parse",{configurable:true,writable:true,value:original});
 const fourth = await read();
 return Response.json([first,second,third,fourth,gets,seen]);
}};'''
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        spec = dict(io.command("default"),source=source)
        io.prepare(root,stock,"default",10,deployment=spec)
        with closing(sqlite3.connect(root/"data/state/shard-12.db")) as db,db:
            assert db.execute("UPDATE memory_meta SET max_version=9007199254740993").rowcount==1
        expected = None
        for reference,binary in ((True,stock),(False,exe)):
            with tempfile.TemporaryDirectory() as tmpcopy:
                copy = Path(tmpcopy)/"data"
                shutil.copytree(root/"data",copy)
                with io.serve(binary,copy,reference,None) as port:
                    for _ in range(3):
                        status,body = io.call(port,"read")
                        assert status==200,(status,body[:120])
                        result = json.loads(body)
                        assert result[:4]==[io.value(1000).decode()]*4 and result[4]>=1,result[:5]
                        a,b = result[5]
                        assert a==b and json.loads(a)["version"]=="9007199254740993"
                        if expected is None:
                            expected = body
                        assert body==expected
                    print("JSON override and getter","stock" if reference else "direct",status,result[4],flush=True)


if __name__=="__main__":
    if not __debug__ or sqlite3.sqlite_version!="3.46.1":
        raise SystemExit("requires assertions and SQLite 3.46.1")
    if len(sys.argv)==4 and sys.argv[1]=="--export":
        stock,dest=map(Path,sys.argv[2:])
        assert sha256(stock.read_bytes()).hexdigest()==io.STOCK
        dest.mkdir()
        for mode in ("compact","default"):
            root=dest/mode
            root.mkdir()
            print(fixture(root,stock.resolve(),mode))
        raise SystemExit(0)
    if len(sys.argv)!=3:
        raise SystemExit("requires pinned SQLite, stock DD and the registered server")
    stock,indexed=map(Path,sys.argv[1:])
    verify(stock,indexed)
    snapshot_limits(stock,indexed)
    json_edges(stock,indexed)
    snapshot_fallback(stock,indexed)
