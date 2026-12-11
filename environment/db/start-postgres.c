#define _GNU_SOURCE
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>

int main(void) {
    uid_t puid = geteuid();
    gid_t pgid = getegid();

    if (puid == 0) {
        fprintf(stderr, "refusing to run as root\n");
        return 1;
    }

    {
        struct stat st;
        if (stat("/var/lib/retirement", &st) != 0) {
            fprintf(stderr, "stat /var/lib/retirement: %s\n", strerror(errno));
            return 1;
        }
        if (st.st_uid != puid) {
            fprintf(stderr, "refusing: euid differs from owner of /var/lib/retirement\n");
            return 1;
        }
    }

    if (setresgid(pgid, pgid, pgid) != 0 || setresuid(puid, puid, puid) != 0) {
        fprintf(stderr, "setresuid/setresgid failed: %s\n", strerror(errno));
        return 1;
    }

    if (getuid() != puid || geteuid() != puid || getgid() != pgid || getegid() != pgid) {
        fprintf(stderr, "identity assertion failed\n");
        return 1;
    }

    if (chdir("/var/lib/retirement") != 0) {
        fprintf(stderr, "chdir /var/lib/retirement: %s\n", strerror(errno));
        return 1;
    }

    close(0);
    if (open("/dev/null", O_RDONLY) != 0) {
        fprintf(stderr, "open /dev/null: %s\n", strerror(errno));
        return 1;
    }

    close_range(3, ~0U, 0);

    char *envp[] = {"PATH=/usr/bin:/bin", "HOME=/var/lib/postgresql", NULL};
    execle("/opt/retirement/db/do-start", "/opt/retirement/db/do-start", (char *)NULL, envp);
    fprintf(stderr, "exec failed: %s\n", strerror(errno));
    return 1;
}
