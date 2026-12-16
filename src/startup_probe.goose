// One captured vector. The compiler encodes its length in eight bytes.
import std;
import os;

var payload: u8[>..] = [];
struct Blob { data: u8[>..] }

thread_fn deliver() {
    write_stdout(payload);
}

fn main() {
    read_stdin(payload);
    let id = thread_spawn(deliver);
    // Overwrite every byte before join. A queue retains its own smaller cap.
    let n = payload.len;
    for i in n { payload[i] = 0; }
    var msg = Blob { copy(payload) };
    assert(qput(msg) == (n <= 65528));
    if n <= 65528 {
        let item = qget<Blob>();
        assert(item.data.len == n);
    }
    thread_wait(id);
}
