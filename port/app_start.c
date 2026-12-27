// The app's own program (port/app.py). It lets port/play.py get everything ready and then becomes the game's program, so
// that macOS sees one program, with the app's name and icon.
//
// port/play.py runs as a child and not in place of this program: macOS then asks in the app's name whether it may read the
// user's Documents folder, where the original's saves are (the first time).
#include <CoreFoundation/CoreFoundation.h>
#include <mach-o/dyld.h>
#include <fcntl.h>
#include <limits.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

static int show_fault(const char *text) {
    fprintf(stderr, "%s\n", text);
    CFStringRef message = CFStringCreateWithCString(NULL, text, kCFStringEncodingUTF8);
    CFOptionFlags answer;
    CFUserNotificationDisplayAlert(0, kCFUserNotificationStopAlertLevel, NULL, NULL, NULL,
                                   CFSTR("The Witcher 3 can't start"), message, NULL, NULL, NULL, &answer);
    return 1;
}

// The app's folder, three steps above its program: X.app/Contents/MacOS/PROGRAM
static int find_app(char *app) {
    char program[PATH_MAX];
    uint32_t size = sizeof program;
    if (_NSGetExecutablePath(program, &size) || !realpath(program, app))
        return 0;
    for (int k = 0; k < 3; k++) {
        char *slash = strrchr(app, '/');
        if (!slash)
            return 0;
        *slash = 0;
    }
    return 1;
}

// Runs a program. Returns its exit code and the last part of what it wrote, without the end of the last line.
static int run(char **arguments, char *output, size_t size) {
    int ends[2];
    if (pipe(ends))
        return -1;
    posix_spawn_file_actions_t files;
    posix_spawn_file_actions_init(&files);
    posix_spawn_file_actions_addopen(&files, 0, "/dev/null", O_RDONLY, 0);
    posix_spawn_file_actions_adddup2(&files, ends[1], 1);
    posix_spawn_file_actions_adddup2(&files, ends[1], 2);
    posix_spawn_file_actions_addclose(&files, ends[0]);
    posix_spawn_file_actions_addclose(&files, ends[1]);
    pid_t child;
    int fault = posix_spawn(&child, arguments[0], &files, NULL, arguments, environ);
    close(ends[1]);
    if (fault) {
        snprintf(output, size, "%s: %s", arguments[0], strerror(fault));
        return -1;
    }
    size_t used = 0;
    for (;;) {
        if (used == size - 1) {         // full: forget the first half
            memmove(output, output + size / 2, used - size / 2);
            used -= size / 2;
        }
        ssize_t got = read(ends[0], output + used, size - 1 - used);
        if (got <= 0)
            break;
        used += (size_t)got;
    }
    close(ends[0]);
    while (used && output[used - 1] == '\n')
        used--;
    output[used] = 0;
    int status;
    waitpid(child, &status, 0);
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

int main(int count, char **options) {
    char app[PATH_MAX], output[8192];
    if (!find_app(app))
        return show_fault("The app doesn't know where it is.");
    char *arguments[count + 4];
    size_t n = 0;
    arguments[n++] = PYTHON;
    arguments[n++] = PLAY;
    arguments[n++] = "--app";
    arguments[n++] = app;
    for (int k = 1; k < count; k++)
        arguments[n++] = options[k];
    arguments[n] = NULL;
    if (run(arguments, output, sizeof output))
        return show_fault(output);
    char *line = strrchr(output, '\n');         // the last line: a script that starts the game in place of the shell
    char *script = line ? line + 1 : output;
    execl("/bin/sh", "sh", script, NULL);
    return show_fault("macOS can't start /bin/sh.");
}
