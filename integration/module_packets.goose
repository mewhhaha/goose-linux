// Cold modules are sent between turns. A single producer owns a lane,
// which is empty before this request, apart from at most one eviction.
// 48 pages plus the invocation fit the 64-entry inbox even before a read.
const MODULE_PART: i64 = 49152;
const COLD_MAX: i64 = MODULE_PART*48;
const CODE_PART: i64 = -4;
fn script_send(lane: i64, msg: const ScriptTask&) {
    if msg.code_len == 0 { send_packet(lane,msg); return; }
    assert(msg.key > 0 && msg.code_len <= COLD_MAX && msg.data.len-msg.code_len <= MODULE_PART);
    var part = ScriptTask { lane: lane, key: CODE_PART, code_len: msg.code_len, .. };
    var pos: i64 = 0;
    while pos < msg.code_len {
        part.status = pos;
        let end = min(pos+MODULE_PART,msg.code_len);
        part.data.clear();
        part.data.append(msg.data[pos..end]);
        send_packet(lane,part);
        pos = end;
    }
    var call = ScriptTask { lane: lane, key: msg.key, status: msg.status, code_len: msg.code_len,
        token: msg.token, warm: msg.warm, deadline: msg.deadline, .. };
    call.data.append(msg.data[msg.code_len..]);
    send_packet(lane,call);
}

fn script_receive(lane: i64) -> ScriptTask {
    var part = receive_packet(lane);
    if part.key != CODE_PART { assert(part.code_len == 0); return part; }
    let size = part.code_len;
    assert(size > 0 && size <= COLD_MAX);
    var bytes: u8[>..] = [];
    while bytes.len < size {
        assert(part.key == CODE_PART && part.lane == lane && part.code_len == size);
        assert(part.status == bytes.len && part.data.len == min(size-bytes.len,MODULE_PART));
        bytes.append(part.data);
        part = receive_packet(lane);
    }
    assert(part.lane == lane && part.key > 0 && part.code_len == size && part.data.len <= MODULE_PART);
    bytes.append(part.data);
    part.data.clear();
    part.data.append(bytes);
    return part;
}
