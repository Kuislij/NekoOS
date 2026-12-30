#include "player.hpp"

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR args, int) {
    const bool interactive = wcscmp(args, L"--guest") == 0;
    if (!interactive && wcscmp(args, L"--reference") != 0 && wcscmp(args, L"--probe") != 0) return 2;
    SetErrorMode(SEM_NOGPFAULTERRORBOX | SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32);
    FILE* log = nullptr;
    if (_wfopen_s(&log, L"harbor.jsonl", L"wbx") || !log) return 3;
    int result = 1;
    fprintf(log, "{\"kind\":\"start\",\"bits\":%u,\"stream\":%d}\n", unsigned(sizeof(void*)*8), BYTE_STREAM);
    fflush(log);
    try {
        Media session;
        Clip clip;
        clip.read();
        clip.seek();
        clip.report(log);
        Pier pier;
        pier.load();
        if (interactive) {
            Player player(clip, pier, log);
            player.run();
        } else if (wcscmp(args, L"--reference") == 0) {
            reference(clip, pier, log);
        }
        fprintf(log, "{\"kind\":\"done\",\"position\":%d}\n", pier.value());
        result = 0;
    } catch (const Failure& error) {
        fprintf(log, "{\"kind\":\"error\",\"stage\":\"%s\",\"hr\":\"%08lx\"}\n", error.stage,
                static_cast<unsigned long>(error.code));
    } catch (...) {
        fputs("{\"kind\":\"error\",\"stage\":\"unexpected\"}\n", log);
    }
    return fclose(log) ? 4 : result;
}
