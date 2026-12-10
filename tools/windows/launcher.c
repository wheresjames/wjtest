/* wjtest.exe: the `wjtest` command of the Windows setup program (tools/windows/wjtest.nsi).
 *
 * <install>\bin\wjtest.exe runs <install>\python\python.exe -m wjtest <its arguments>, the
 * command line passed on as it was typed (no re-quoting), and returns its exit code. Ctrl-C
 * goes to Python (the launcher ignores it and waits). No job object: wjtest starts wjtestd
 * detached, and it must outlive this command.
 *
 * Built with mingw-w64 (tools/windows/build.py): x86_64-w64-mingw32-gcc -municode -O2 -s.
 */
#include <windows.h>
#include <wchar.h>

/* The command line after argv[0], by the rules CommandLineToArgvW uses for it. */
static const wchar_t *after_program(const wchar_t *s) {
    if (*s == L'"') {
        s++;
        while (*s && *s != L'"') s++;
        if (*s) s++;
    } else {
        while (*s && *s != L' ' && *s != L'\t') s++;
    }
    while (*s == L' ' || *s == L'\t') s++;
    return s;
}

static int fail(const wchar_t *what, DWORD err) {
    HANDLE h = GetStdHandle(STD_ERROR_HANDLE);
    wchar_t msg[1200];
    int n = _snwprintf(msg, 1200, L"wjtest: %ls (error %lu)\r\n", what, (unsigned long)err);
    DWORD w;
    if (n > 0 && h && h != INVALID_HANDLE_VALUE) {
        if (!WriteConsoleW(h, msg, (DWORD)n, &w, NULL)) {
            char a[2400];
            int m = WideCharToMultiByte(CP_UTF8, 0, msg, n, a, sizeof a, NULL, NULL);
            WriteFile(h, a, (DWORD)m, &w, NULL);
        }
    }
    return 1;
}

int wmain(void) {
    wchar_t exe[MAX_PATH * 4], python[MAX_PATH * 4];
    DWORD n = GetModuleFileNameW(NULL, exe, MAX_PATH * 4);
    if (n == 0 || n >= MAX_PATH * 4) return fail(L"can't find where wjtest.exe is", GetLastError());
    /* <install>\bin\wjtest.exe -> <install>\python\python.exe */
    wchar_t *slash = wcsrchr(exe, L'\\');
    if (!slash) return fail(L"can't find where wjtest.exe is", 0);
    *slash = 0;
    slash = wcsrchr(exe, L'\\');
    if (!slash) return fail(L"can't find wjtest's folder", 0);
    *slash = 0;
    _snwprintf(python, MAX_PATH * 4, L"%ls\\python\\python.exe", exe);
    if (GetFileAttributesW(python) == INVALID_FILE_ATTRIBUTES) return fail(L"wjtest's Python is missing: install wjtest again", GetLastError());

    const wchar_t *args = after_program(GetCommandLineW());
    size_t len = wcslen(python) + wcslen(args) + 32;
    wchar_t *cmd = HeapAlloc(GetProcessHeap(), 0, len * sizeof(wchar_t));
    if (!cmd) return fail(L"out of memory", 0);
    _snwprintf(cmd, len, L"\"%ls\" -m wjtest%ls%ls", python, *args ? L" " : L"", args);

    SetConsoleCtrlHandler(NULL, TRUE);     /* Ctrl-C: Python handles it; we wait for it */
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si);
    si.cb = sizeof si;
    if (!CreateProcessW(python, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi))
        return fail(L"can't start wjtest's Python", GetLastError());
    CloseHandle(pi.hThread);
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess);
    return (int)code;
}
