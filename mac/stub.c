/* Kairokee.app/Contents/MacOS/Kairokee - the program macOS starts when you open Kairokee.app.
 *
 * It runs the Python that is inside the app (Contents/Resources/python) in this same process, so macOS
 * sees one app called Kairokee (its name in the menu bar, its icon in the Dock) and not "Python".
 *   - Opened from Finder (no arguments): runs Contents/Resources/app/desktop_app.py (the window and the server).
 *   - With arguments: behaves exactly like the python command. The app starts its helper programs this way
 *     (sys.executable is this program), for example: Kairokee server.py, Kairokee -m pip ...
 * Never writes .pyc files: the app must not change itself (that would break its signature).
 *
 * Built by tools/build_mac_app.sh:  clang ... -lpython3.11 -Wl,-rpath,@executable_path/../Resources/python/lib
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void fail(PyConfig *config, PyStatus status) {
    PyConfig_Clear(config);
    Py_ExitStatusException(status);
}

int main(int argc, char **argv) {
    char exe[PATH_MAX], real[PATH_MAX], contents[PATH_MAX], home[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) != 0 || realpath(exe, real) == NULL) {
        fprintf(stderr, "Kairokee: cannot find its own location\n");
        return 70;
    }
    /* real = .../Kairokee.app/Contents/MacOS/Kairokee  ->  contents = .../Kairokee.app/Contents */
    strncpy(contents, real, sizeof(contents) - 1);
    contents[sizeof(contents) - 1] = 0;
    for (int i = 0; i < 2; i++) {
        char *slash = strrchr(contents, '/');
        if (slash) *slash = 0;
    }
    snprintf(home, sizeof(home), "%s/Resources/python", contents);
    snprintf(script, sizeof(script), "%s/Resources/app/desktop_app.py", contents);

    PyPreConfig pre;
    PyPreConfig_InitPythonConfig(&pre);
    pre.utf8_mode = 1;                        /* song titles in any language */
    PyStatus status = Py_PreInitialize(&pre);
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);

    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.write_bytecode = 0;
    config.user_site_directory = 0;
    status = PyConfig_SetBytesString(&config, &config.home, home);
    if (PyStatus_Exception(status)) fail(&config, status);
    status = PyConfig_SetBytesString(&config, &config.executable, real);
    if (PyStatus_Exception(status)) fail(&config, status);

    /* Finder may add a "-psn_..." argument on old systems: that still means "opened from Finder" */
    int as_app = (argc < 2) || (strncmp(argv[1], "-psn", 4) == 0);
    if (as_app) {
        char *app_argv[] = {argv[0], script, NULL};
        status = PyConfig_SetBytesArgv(&config, 2, app_argv);
    } else {
        status = PyConfig_SetBytesArgv(&config, argc, argv);
    }
    if (PyStatus_Exception(status)) fail(&config, status);

    status = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(status)) fail(&config, status);
    PyConfig_Clear(&config);
    return Py_RunMain();
}
