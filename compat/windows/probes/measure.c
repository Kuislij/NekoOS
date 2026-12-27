/* Linux QA only. Keep the high-water mark of the Python driver out of wait4. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static long long now_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) == -1)
        _exit(1);
    return ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

int main(int argc, char **argv)
{
    int sink = open("/dev/null", O_WRONLY | O_CLOEXEC);
    if (sink < 0 || (argc > 1 && argv[1][0] != '/'))
        return 2;
    long long start = now_ns();
    pid_t pid = fork();
    if (pid < 0)
        return 3;
    if (pid == 0) {
        if (dup2(sink, STDOUT_FILENO) == -1)
            _exit(4);
        close(sink);
        if (argc == 1)
            _exit(0);
        execv(argv[1], argv + 1);
        _exit(5);
    }
    int status;
    struct rusage usage;
    pid_t done;
    do {
        done = wait4(pid, &status, 0, &usage);
    } while (done < 0 && errno == EINTR);
    long long elapsed = now_ns() - start;
    if (done != pid || !WIFEXITED(status) || WEXITSTATUS(status))
        return 6;
    printf("%lld %ld\n", elapsed / 1000, usage.ru_maxrss);
    return 0;
}
