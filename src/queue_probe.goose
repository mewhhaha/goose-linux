// Readiness gate only. A passed affinity query cannot establish queue support.
import std;
import os;

struct Message {
    id: i64,
    payload: u8[>..] = [],
}

thread_fn receive() {
    let item = qget<Message>();
    assert(item.id == 17 && item.payload[..] == "owned");
    write_stdout("received\n");
}

fn main() {
    qlimit<Message>(2);
    let id = thread_spawn(receive);
    var item = Message { id: 17, .. };
    item.payload.append("owned");
    assert(qput(item));
    thread_wait(id);
}
