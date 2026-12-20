#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int64_t clock_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static void emit_result(const char *name, int64_t ns, uint64_t check) {
    printf("%s\t%lld\t%llu\n", name, (long long)ns, (unsigned long long)check);
}

static void bench_fma64(void) {
    volatile double va = 1.0000001;
    double a = va, b = 0.9999999, c = 0.123456789;
    int64_t t0 = clock_ns();
    for (int i = 0; i < 2000000; i++) {
        c = fma(a, b, c);
        if (c > 1000.0) c -= 1000.0;
    }
    int64_t dt = clock_ns() - t0;
    uint64_t bits;
    memcpy(&bits, &c, 8);
    emit_result("fma64_2m", dt, bits);
}

static void bench_fma32(void) {
    volatile float va = 1.0001f;
    float a = va, b = 0.9999f, c = 0.12345f;
    int64_t t0 = clock_ns();
    for (int i = 0; i < 2000000; i++) {
        c = fmaf(a, b, c);
        if (c > 1000.0f) c -= 1000.0f;
    }
    int64_t dt = clock_ns() - t0;
    uint32_t bits;
    memcpy(&bits, &c, 4);
    emit_result("fma32_2m", dt, bits);
}

static void bench_files(void) {
    int fd = open("bench.dat", O_RDWR);
    if (fd < 0) abort();
    uint8_t page[4096];
    uint64_t sum = 0;
    int64_t t0 = clock_ns();
    for (int i = 0; i < 20000; i++) {
        off_t off = (off_t)((i * 131) & 1023) * 4096;
        if (pread(fd, page, 4096, off) != 4096) abort();
        sum += page[0] + page[4095];
    }
    emit_result("pread4k_20k", clock_ns() - t0, sum);

    uint8_t *big = malloc(8388608);
    if (!big) abort();
    uint64_t bsum = 0;
    int64_t t1 = clock_ns();
    for (int i = 0; i < 20; i++) {
        size_t done = 0;
        while (done < 8388608) {
            ssize_t n = pread(fd, big + done, 8388608 - done, done);
            if (n <= 0) abort();
            done += (size_t)n;
        }
        bsum += big[0] + big[8388607];
    }
    emit_result("pread8m_20", clock_ns() - t1, bsum);
    free(big);

    int64_t t2 = clock_ns();
    for (int i = 0; i < 20000; i++) {
        off_t off = (off_t)((i * 131) & 1023) * 4096;
        page[0] = (uint8_t)(i & 255);
        if (pwrite(fd, page, 4096, off) != 4096) abort();
    }
    emit_result("pwrite4k_20k", clock_ns() - t2, 20000);

    int64_t t3 = clock_ns();
    for (int i = 0; i < 50000; i++) {
        struct flock fl = { .l_type = F_RDLCK, .l_whence = SEEK_SET, .l_start = 123, .l_len = 1, .l_pid = 0 };
        if (fcntl(fd, F_OFD_SETLK, &fl) != 0) abort();
        fl.l_type = F_UNLCK;
        if (fcntl(fd, F_OFD_SETLK, &fl) != 0) abort();
    }
    emit_result("ofd_lock_50k", clock_ns() - t3, 50000);
    close(fd);

    int shm = open("bench.shm", O_RDWR);
    if (shm < 0) abort();
    uint8_t *reg = mmap(NULL, 32768, PROT_READ | PROT_WRITE, MAP_SHARED, shm, 0);
    if (reg == MAP_FAILED) abort();
    _Atomic uint32_t *words = (_Atomic uint32_t *)reg;

    uint64_t lsum = 0;
    int64_t t4 = clock_ns();
    for (int i = 0; i < 500000; i++) {
        lsum += atomic_load_explicit(&words[i & 15], memory_order_acquire);
    }
    emit_result("shm_load_500k", clock_ns() - t4, lsum);

    int64_t t5 = clock_ns();
    for (int i = 0; i < 500000; i++) {
        atomic_store_explicit(&words[i & 15], (uint32_t)i, memory_order_release);
    }
    emit_result("shm_store_500k", clock_ns() - t5, 500000);

    uint8_t hdr[96];
    uint64_t hsum = 0;
    int64_t t6 = clock_ns();
    for (int i = 0; i < 200000; i++) {
        memcpy(hdr, reg, 96);
        asm volatile("" : "+m"(hdr) :: "memory");
        atomic_thread_fence(memory_order_acquire);
        hsum += hdr[0] + hdr[95];
    }
    emit_result("shm_copy96_200k", clock_ns() - t6, hsum);

    uint8_t chunk[4096];
    uint64_t csum = 0;
    int64_t t7 = clock_ns();
    for (int i = 0; i < 100000; i++) {
        memcpy(chunk, reg + (i & 7) * 4096, 4096);
        asm volatile("" : "+m"(chunk) :: "memory");
        atomic_thread_fence(memory_order_acquire);
        csum += chunk[0] + chunk[4095];
    }
    emit_result("shm_copy4k_100k", clock_ns() - t7, csum);

    munmap(reg, 32768);
    close(shm);
}

static void bench_tcp_poll(void) {
    int srv = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK), .sin_port = 0 };
    if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) != 0) abort();
    if (listen(srv, 16) != 0) abort();
    socklen_t slen = sizeof(addr);
    if (getsockname(srv, (struct sockaddr *)&addr, &slen) != 0) abort();

    int cli = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    int cr = connect(cli, (struct sockaddr *)&addr, sizeof(addr));
    if (cr != 0 && errno != EINPROGRESS) abort();
    struct pollfd pfd = { .fd = srv, .events = POLLIN };
    poll(&pfd, 1, 1000);
    int peer = accept4(srv, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    if (peer < 0) abort();
    pfd.fd = cli; pfd.events = POLLOUT;
    poll(&pfd, 1, 1000);

    uint64_t psum = 0;
    int64_t t0 = clock_ns();
    for (int i = 0; i < 100000; i++) {
        struct pollfd p = { .fd = cli, .events = POLLIN, .revents = 0 };
        int r = poll(&p, 1, 0);
        if (r < 0) abort();
        psum += (uint64_t)p.revents;
    }
    emit_result("poll_one_100k", clock_ns() - t0, psum);

    uint8_t msg[64], rbuf[64];
    memset(msg, 42, 64);
    uint64_t tsum = 0;
    int64_t t1 = clock_ns();
    for (int i = 0; i < 5000; i++) {
        msg[0] = (uint8_t)(i & 255);
        if (send(cli, msg, 64, MSG_NOSIGNAL) != 64) abort();
        size_t got = 0;
        while (got < 64) {
            ssize_t n = recv(peer, rbuf + got, 64 - got, 0);
            if (n < 0 && errno == EAGAIN) { struct pollfd p = { .fd = peer, .events = POLLIN }; poll(&p, 1, 1000); continue; }
            if (n <= 0) abort();
            got += (size_t)n;
        }
        if (send(peer, rbuf, 64, MSG_NOSIGNAL) != 64) abort();
        got = 0;
        while (got < 64) {
            ssize_t n = recv(cli, rbuf + got, 64 - got, 0);
            if (n < 0 && errno == EAGAIN) { struct pollfd p = { .fd = cli, .events = POLLIN }; poll(&p, 1, 1000); continue; }
            if (n <= 0) abort();
            got += (size_t)n;
        }
        tsum += rbuf[0];
    }
    emit_result("tcp_ping64_5k", clock_ns() - t1, tsum);

    uint8_t *big_tx = malloc(65536), *big_rx = malloc(65536);
    memset(big_tx, 7, 65536);
    uint64_t bsum = 0;
    int64_t t2 = clock_ns();
    for (int i = 0; i < 1000; i++) {
        big_tx[0] = (uint8_t)(i & 255);
        size_t sent = 0, got = 0;
        while (got < 65536) {
            if (sent < 65536) {
                ssize_t n = send(cli, big_tx + sent, 65536 - sent, MSG_NOSIGNAL);
                if (n > 0) sent += (size_t)n;
            }
            ssize_t r = recv(peer, big_rx + got, 65536 - got, 0);
            if (r > 0) got += (size_t)r;
            else if (r < 0 && errno == EAGAIN && sent == 65536) {
                struct pollfd p = { .fd = peer, .events = POLLIN };
                poll(&p, 1, 1000);
            }
        }
        bsum += big_rx[0] + big_rx[65535];
    }
    emit_result("tcp_64k_1k", clock_ns() - t2, bsum);
    free(big_tx); free(big_rx);
    close(cli); close(peer); close(srv);
}

static void bench_queue(void) {
    int p2c[2], c2p[2];
    if (pipe(p2c) != 0 || pipe(c2p) != 0) abort();
    pid_t pid = fork();
    if (pid == 0) {
        close(p2c[1]); close(c2p[0]);
        int64_t buf[8];
        while (read(p2c[0], buf, 64) == 64) {
            if (buf[0] < 0) break;
            if (write(c2p[1], buf, 64) != 64) _exit(1);
        }
        _exit(0);
    }
    close(p2c[0]); close(c2p[1]);
    int64_t msg[8] = {0}, rep[8] = {0};
    uint64_t sum = 0;
    int64_t t0 = clock_ns();
    for (int i = 0; i < 20000; i++) {
        msg[0] = i;
        if (write(p2c[1], msg, 64) != 64) abort();
        if (read(c2p[0], rep, 64) != 64) abort();
        if (rep[0] != i) abort();
        sum += (uint64_t)rep[0];
    }
    emit_result("queue_ipc_20k", clock_ns() - t0, sum);
    msg[0] = -1;
    if (write(p2c[1], msg, 64) != 64) abort();
    int st = 0;
    waitpid(pid, &st, 0);
    close(p2c[1]); close(c2p[0]);

    int sib_pipe[2];
    if (pipe(sib_pipe) != 0) abort();
    pid_t sib = fork();
    if (sib == 0) {
        close(sib_pipe[1]);
        char b;
        ssize_t _ = read(sib_pipe[0], &b, 1);
        (void)_;
        _exit(0);
    }
    close(sib_pipe[0]);
    uint64_t jsum = 0;
    int64_t t1 = clock_ns();
    for (int i = 0; i < 20; i++) {
        int rpipe[2];
        if (pipe(rpipe) != 0) abort();
        pid_t w = fork();
        if (w == 0) {
            close(rpipe[0]);
            int64_t v = i;
            if (write(rpipe[1], &v, 8) != 8) _exit(1);
            _exit(0);
        }
        close(rpipe[1]);
        int64_t v = -1;
        if (read(rpipe[0], &v, 8) != 8 || v != i) abort();
        close(rpipe[0]);
        waitpid(w, &st, 0);
        jsum += (uint64_t)v;
    }
    emit_result("worker_join_20", clock_ns() - t1, jsum);
    if (write(sib_pipe[1], "x", 1) != 1) abort();
    waitpid(sib, &st, 0);
    close(sib_pipe[1]);
}

int main(void) {
    bench_fma64();
    bench_fma32();
    bench_files();
    bench_tcp_poll();
    bench_queue();
    return 0;
}
