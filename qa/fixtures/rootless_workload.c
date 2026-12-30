/* SPDX-License-Identifier: GPL-3.0-or-later */
/* A bounded workload with no network or pool access. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void expire(int signo)
{
    (void)signo;
    _exit(0);
}

static long host_pid(void)
{
    char path[32] = {0};
    ssize_t size = readlink("/proc/self", path, sizeof(path) - 1);
    return size > 0 ? strtol(path, NULL, 10) : -1;
}

static int validate_config(const char *path)
{
    static const char prefix[] = "/proc/self/fd/";
    const int required = F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE;
    char data[8192] = {0};
    if (strncmp(path, prefix, sizeof(prefix) - 1) != 0)
        return 0;
    int fd = atoi(path + sizeof(prefix) - 1);
    int seals = fcntl(fd, F_GET_SEALS);
    if (seals < 0 || (seals & required) != required ||
        pread(fd, data, sizeof(data) - 1, 0) <= 0 ||
        strstr(data, "fixture.invalid:3333") == NULL)
        return 0;
    return pwrite(fd, "x", 1, 0) == -1 && errno == EPERM;
}

static int unprivileged(void)
{
    FILE *status = fopen("/proc/self/status", "r");
    char line[256];
    unsigned long long caps = 1;
    if (status == NULL)
        return 0;
    while (fgets(line, sizeof(line), status) != NULL) {
        if (sscanf(line, "CapEff: %llx", &caps) == 1)
            break;
    }
    fclose(status);
    return getuid() != 0 && geteuid() == getuid() && caps == 0;
}

static void wait_for_cleanup(void)
{
    alarm(30);
    for (;;)
        pause();
}

static int spawn(const char *role, int separate_session)
{
    pid_t pid = fork();
    if (pid != 0)
        return pid > 0;
    if (separate_session && setsid() != getpid())
        _exit(1);
    dprintf(STDOUT_FILENO, "%s %ld %ld %ld\n", role, host_pid(),
            (long)getpid(), (long)getsid(0));
    wait_for_cleanup();
    return 0;
}

int main(int argc, char **argv)
{
    if (signal(SIGALRM, expire) == SIG_ERR)
        return 1;
    alarm(30);
    if (argc != 3 || strcmp(argv[1], "--config") != 0 || getpid() != 1 ||
        !unprivileged() || !validate_config(argv[2])) {
        fprintf(stderr, "fixture failed PID, UID, capabilities or sealed config check\n");
        return 1;
    }
    dprintf(STDOUT_FILENO, "miner %ld %ld %ld\n",
            host_pid(), (long)getpid(), (long)geteuid());
    if (!spawn("child", 0) || !spawn("session", 1))
        return 1;
    wait_for_cleanup();
    return 0;
}
