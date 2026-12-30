// An independent WinMM clock reader. The entire buffer is silent PCM.
#include <windows.h>
#include <mmsystem.h>
#include <cstdint>
#include <cstdio>

namespace {
constexpr DWORD rate = 48000;
constexpr DWORD total = 2 * rate;
static short silence[2 * total] = {};
LARGE_INTEGER freq{}, zero{};

long long now() {
    LARGE_INTEGER tick{};
    QueryPerformanceCounter(&tick);
    return (tick.QuadPart - zero.QuadPart) * 1000000 / freq.QuadPart;
}

void check(MMRESULT status, const char* op) {
    if (status != MMSYSERR_NOERROR) throw op;
}

class Track {
    HWAVEOUT out{};
    WAVEHDR block{};
    bool prepared{};
    bool first{true};

    void sample(const char* stage) {
        MMTIME stamp{};
        stamp.wType = TIME_SAMPLES;
        const auto before = now();
        check(waveOutGetPosition(out, &stamp, sizeof(stamp)), "position");
        const auto after = now();
        if (stamp.wType != TIME_SAMPLES) throw "position-type";
        std::printf("%s[\"%s\",%lld,%lld,%lu]", first ? "" : ",", stage, before, after, stamp.u.sample);
        first = false;
    }

public:
    ~Track() {
        if (out) {
            waveOutReset(out);
            if (prepared) waveOutUnprepareHeader(out, &block, sizeof(block));
            waveOutClose(out);
        }
    }

    void measure() {
        WAVEFORMATEX fmt{WAVE_FORMAT_PCM, 2, rate, rate * 4, 4, 16, 0};
        check(waveOutOpen(&out, WAVE_MAPPER, &fmt, 0, 0, CALLBACK_NULL), "open");
        block.lpData = reinterpret_cast<LPSTR>(silence);
        block.dwBufferLength = sizeof(silence);
        check(waveOutPrepareHeader(out, &block, sizeof(block)), "prepare");
        prepared = true;
        check(waveOutPause(out), "pause-empty");
        QueryPerformanceCounter(&zero);
        sample("empty");
        check(waveOutWrite(out, &block, sizeof(block)), "write");
        sample("written");
        Sleep(120);
        sample("queued");
        const auto start = now();
        check(waveOutRestart(out), "start");
        do {
            sample("playing");
            Sleep(5);
        } while (now() - start < 550000);

        check(waveOutPause(out), "pause");
        sample("paused");
        Sleep(150);
        sample("still");
        check(waveOutRestart(out), "resume");
        do {
            sample("resumed");
            Sleep(10);
            if (now() > 9000000) throw "timeout";
        } while (!(block.dwFlags & WHDR_DONE));
        sample("done");
        check(waveOutReset(out), "reset");
        sample("reset");
        check(waveOutUnprepareHeader(out, &block, sizeof(block)), "release");
        prepared = false;
        check(waveOutClose(out), "close");
        out = nullptr;
    }
};
}

int main() {
    if (!SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32) || !QueryPerformanceFrequency(&freq)) return 3;
    std::printf("{\"bits\":%u,\"frequency\":%lu,\"length\":%lu,\"observations\":[",
                static_cast<unsigned>(sizeof(void*)*8), rate, total);
    try {
        Track track;
        track.measure();
        std::puts("]}");
        return 0;
    } catch (const char* reason) {
        std::fprintf(stderr, "WinMM failed at %s\n", reason);
        return 1;
    }
}
