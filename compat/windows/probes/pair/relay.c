/* The child has a different working directory and no copy of the input writer. */
#include "pair.h"

void probe_main(void) {
    parse_role();
    CHECK(role == L'H', 101);
    check_directory(L"Pages");
    HANDLE started = OpenEventW(EVENT_MODIFY_STATE, FALSE, event_name(L'H'));
    HANDLE finished = OpenEventW(EVENT_MODIFY_STATE, FALSE, event_name(L'F'));
    CHECK(started && finished && SetEvent(started), 102);
    HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
    DWORD value = 0, got = 0;
    if (!ReadFile(in, &value, sizeof(value), &got, NULL)) {
        CHECK(GetLastError() == ERROR_BROKEN_PIPE, 103);
        stop(38);
    }
    CHECK(got == sizeof(value), 104);
    DWORD unused;
    CHECK(!ReadFile(in, &unused, sizeof(unused), &got, NULL) && GetLastError() == ERROR_BROKEN_PIPE, 105);
    if (!value) stop(74);
    ++value;
    send_data(GetStdHandle(STD_OUTPUT_HANDLE), &value, sizeof(value));
    CHECK(SetEvent(finished) && CloseHandle(started) && CloseHandle(finished), 106);
    stop(37);
}
