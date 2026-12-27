// Embed Python in the app process so Cocoa sees the app's bundle and Dock icon.
#include <Python.h>
#include <mach-o/dyld.h>
#include <limits.h>
#include <unistd.h>

int main(void) {
    char exe[PATH_MAX], root[PATH_MAX], python[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) || !realpath(exe, root)) return 1;
    *strrchr(root, '/') = '\0';
    if (chdir(root) || chdir("../Resources") || !getcwd(root, sizeof(root))) return 1;
    if (!realpath("python/bin/python3.12", python) || !realpath("app/gui.py", script)) return 1;
    if (chdir("python") || !getcwd(root, sizeof(root)) || chdir("../app")) return 1;

    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True", 1);
    setenv("VSE_MAC_BUNDLE", "1", 1);
    unsetenv("PYTHONPATH");
    unsetenv("PYTHONHOME");
    unsetenv("__PYVENV_LAUNCHER__");
    PyPreConfig pre;
    PyPreConfig_InitIsolatedConfig(&pre);
    pre.utf8_mode = 1;
    PyStatus status = Py_PreInitialize(&pre);
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.write_bytecode = 0;
    char *args[] = {python, script};
    status = PyConfig_SetBytesArgv(&config, 2, args);
    if (!PyStatus_Exception(status)) status = PyConfig_SetBytesString(&config, &config.home, root);
    if (!PyStatus_Exception(status)) status = PyConfig_SetBytesString(&config, &config.executable, python);
    if (!PyStatus_Exception(status)) status = PyConfig_SetBytesString(&config, &config.run_filename, script);
    if (!PyStatus_Exception(status)) status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
    // Isolated Python omits the script directory, so add just our app resources.
    if (PyRun_SimpleString("import os, sys; sys.path.insert(0, os.getcwd())") != 0) return 1;
    return Py_RunMain();
}
