"""Report process startup and one verified request per process."""
import platform
import statistics
import time
from test_linux import LinuxHost

case = LinuxHost()
times = []
for _ in range(50):
    start = time.perf_counter_ns()
    case.exchange([b"ping\n"], b"pong\n", 0)
    times.append((time.perf_counter_ns() - start) / 1e6)
print(platform.platform(), "50 startup + exchange samples, ms",
      "median", round(statistics.median(times), 3), "p95", round(sorted(times)[47], 3))
