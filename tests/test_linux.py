"""Exercise the documented build and run the emitted programs directly."""

import select
import socket
import struct
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build"


class LinuxHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, "build.py", "src/check.goose", "src/loopback.goose"],
                       cwd=ROOT, check=True, timeout=180)

    def test_artifacts(self):
        for name in ("loopback", "check"):
            wasm = (OUT / f"{name}.wasm").read_bytes()
            self.assertEqual(wasm[:8], b"\0asm\1\0\0\0")
            for symbol in (b"wt_socket", b"wt_ctl", b"wt_recv", b"wt_send"):
                self.assertIn(symbol, wasm)
            elf = (OUT / f"{name}.elf").read_bytes()
            self.assertEqual(elf[:6], b"\x7fELF\x02\x01")
            self.assertEqual(struct.unpack_from("<HH", elf, 16), (2, 62))  # EXEC, x86-64
            offset, = struct.unpack_from("<Q", elf, 32)
            size, count = struct.unpack_from("<HH", elf, 54)
            types = {struct.unpack_from("<I", elf, offset + i * size)[0] for i in range(count)}
            self.assertIn(1, types)
            self.assertTrue(types.isdisjoint({2, 3}), "unexpected PT_DYNAMIC or PT_INTERP")

    def test_host_calls(self):
        subprocess.run([OUT / "check.elf"], check=True, timeout=10)

    def test_kernel_contract(self):
        result = subprocess.run(["strace", "-qq", "-e", "trace=network,poll,close",
                                 OUT / "check.elf"], check=True, timeout=15,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertRegex(result.stderr, r"socket\(AF_INET, SOCK_STREAM.*SOCK_CLOEXEC.*SOCK_NONBLOCK")
        self.assertRegex(result.stderr, r"socket\(AF_INET6, SOCK_STREAM.*SOCK_CLOEXEC.*SOCK_NONBLOCK")
        self.assertRegex(result.stderr, r'connect\(.*AF_INET6.*"::1"')
        self.assertRegex(result.stderr, r"accept4\(.*SOCK_CLOEXEC.*SOCK_NONBLOCK.*= [0-9]+")
        self.assertRegex(result.stderr, r"sendto\(.*MSG_NOSIGNAL.*= -1 EAGAIN")
        self.assertRegex(result.stderr, r"poll\(.*POLLOUT.*= 1")
        self.assertEqual(sum("recvmsg(" in line and "SCM_RIGHTS" in line and "MSG_CMSG_CLOEXEC" in line
                             for line in result.stderr.splitlines()), 24)

    def exchange(self, chunks, reply, status):
        with subprocess.Popen([OUT / "loopback.elf"], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as server:
            try:
                self.assertTrue(select.select([server.stdout], [], [], 5)[0])
                line = server.stdout.readline()
                self.assertRegex(line, rb"^127\.0\.0\.1:[1-9][0-9]*\n$")
                port = int(line.split(b":")[1])
                with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
                    for part in chunks[:-1]:
                        client.sendall(part)
                        self.assertFalse(select.select([client], [], [], 0.05)[0])
                    client.sendall(chunks[-1])
                    if status:
                        client.shutdown(socket.SHUT_WR)
                    with client.makefile("rb") as stream:
                        self.assertEqual(stream.read(), reply)  # includes the EOF check
                self.assertEqual(server.wait(timeout=3), status, server.stderr.read())
            finally:
                if server.poll() is None:
                    server.kill()

    def test_split_frame(self):
        self.exchange([b"pi", b"ng\n"], b"pong\n", 0)

    def test_malformed(self):
        self.exchange([b"oops\n"], b"", 1)

    def test_premature_eof(self):
        self.exchange([b"pi"], b"", 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
