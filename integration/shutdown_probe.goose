import std;
import os;
import platform.process;
import platform.tcp;
import linux.termination;

fn main() {
    process::install_signals();
    let fd = termination::event;
    process::install_signals();
    assert(fd >= 0 && termination::event == fd && !process::interrupted());
    var poll = tcp::PollSet {};
    let listener = tcp::listen("127.0.0.1:0");
    assert(listener > 0);
    tcp::watch(poll, listener, false);
    assert(tcp::wait(poll, 0) == 0 && !process::interrupted());
    write_stdout("ready\n");
    var line: u8[>..] = [];
    assert(read_line(line));
    assert(tcp::wait(poll, -1) == 0 && process::interrupted());
    assert(tcp::wait(poll, -1) == 0 && process::interrupted());
    tcp::close(listener);
    process::exit(37);
}
