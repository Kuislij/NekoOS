// An interactive, fixed-duration intro. All rendering and controls stay inside this EXE.
#pragma once
#include "source.hpp"
#include <exception>

class SoundOut {
    HWAVEOUT out{};
    WAVEHDR hdr{};
    bool prepared = false;
    Tick first = 0;
    Clock::time_point changed{};
public:
    SoundOut() = default;
    SoundOut(const SoundOut&) = delete;
    SoundOut& operator=(const SoundOut&) = delete;

    ~SoundOut() { stop(); }

    void stop() {
        if (out) {
            waveOutReset(out);
            if (prepared) waveOutUnprepareHeader(out, &hdr, sizeof(hdr));
            waveOutClose(out);
        }
        prepared = false;
        out = nullptr;
        hdr = {};
    }

    void play(Clip& clip, Tick offset) {
        stop();
        const auto fmt = soundFormat();
        const auto start = std::max<Tick>(0, (offset-clip.chunks.front().time)*Rate/Second);
        need(start*2 < static_cast<Tick>(clip.pcm.size()), "audio-position");
        first = clip.chunks.front().time + (start*Second)/Rate;
        need(waveOutOpen(&out, WAVE_MAPPER, &fmt, 0, 0, CALLBACK_NULL) == MMSYSERR_NOERROR, "audio-device");
        hdr.lpData = reinterpret_cast<char*>(clip.pcm.data() + start*2);
        hdr.dwBufferLength = static_cast<DWORD>((clip.pcm.size()-static_cast<size_t>(start*2))*2);
        need(waveOutPrepareHeader(out, &hdr, sizeof(hdr)) == MMSYSERR_NOERROR, "audio-prepare");
        prepared = true;
        need(waveOutWrite(out, &hdr, sizeof(hdr)) == MMSYSERR_NOERROR, "audio-write");
        changed = Clock::now();
    }

    void pause(bool paused) {
        need((paused ? waveOutPause(out) : waveOutRestart(out)) == MMSYSERR_NOERROR, "audio-pause");
        changed = Clock::now();
    }

    Tick position() const {
        MMTIME clock{};
        clock.wType = TIME_SAMPLES;
        need(waveOutGetPosition(out, &clock, sizeof(clock)) == MMSYSERR_NOERROR, "audio-clock");
        need(clock.wType == TIME_SAMPLES, "sample-counter");
        need(micros(changed) < 15'000'000, "playback-timeout");
        return first + clock.u.sample*Second/Rate;
    }

    bool finished() const { return (hdr.dwFlags & WHDR_DONE) != 0; }
};

class Pier {
    int position = 0;
    DWORD previous[2]{};
public:
    void load() {
        HANDLE f = CreateFileW(L"pier.sav", GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
        if (f == INVALID_HANDLE_VALUE) {
            need(GetLastError() == ERROR_FILE_NOT_FOUND, "save-open");
            return;
        }
        DWORD count = 0;
        LARGE_INTEGER size{};
        bool ok = GetFileSizeEx(f, &size) && size.QuadPart == sizeof(previous)
            && ReadFile(f, previous, sizeof(previous), &count, nullptr) && count == sizeof(previous);
        CloseHandle(f);
        need(ok && previous[0] == 0x314b454e && previous[1] > 0 && previous[1] <= 9, "save-invalid");
        position = int(previous[1]);
    }
    int value() const { return position; }

    bool key(WPARAM code) {
        if (code != VK_RIGHT || position >= 9) return false;
        HANDLE f = CreateFileW(L"pier.tmp", GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
        need(f != INVALID_HANDLE_VALUE, "save-create");
        const DWORD data[] = {0x314b454e, static_cast<DWORD>(position+1)};
        DWORD count = 0;
        bool written = WriteFile(f, data, sizeof(data), &count, nullptr) && count == sizeof(data) && FlushFileBuffers(f);
        CloseHandle(f);
        need(written && MoveFileExW(L"pier.tmp", L"pier.sav", MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH),
             "save-replace");
        ++position;
        return true;
    }

    void draw(std::vector<std::uint32_t>& image) const {
        auto bar = [&](int x, int y, int w, int h, std::uint32_t rgb) {
            for (int j = 0; j < h; ++j) std::fill_n(image.data()+(y+j)*Width+x, w, rgb);
        };
        // Lanterns on the pier light up as the cat advances toward the ferry.
        bar(0, 161, Width, 19, 0x101833);
        for (int i = 0; i < 9; ++i) {
            bar(13+33*i, 168, 25, 5, i < position ? 0x53e3ad : 0x39517c);
        }
        const int x = 25+position*30;
        bar(x-4, 161, 8, 4, 0xffc460);
        bar(x-2, 165, 4, 1, 0xffc460);
        bar(301, 169, 11, 3, 0xffefb5);
        for (int i = 0; i < 6; ++i) bar(307+i, 165+i, 2, 11-2*i, 0xffefb5);
    }
};

inline std::uint32_t lampColor(const std::vector<std::uint32_t>& image) {
    return image[170*Width + 24];
}

inline void reference(Clip& clip, Pier& pier, FILE* log) {
    // No calls to the user's speakers, desktop, clipboard or input devices.
    const auto fmt = soundFormat();
    const auto query = waveOutOpen(nullptr, WAVE_MAPPER, &fmt, 0, 0, WAVE_FORMAT_QUERY);
    std::vector<std::uint32_t> image = clip.frames.back().bgr;
    pier.draw(image);
    const auto before = lampColor(image);
    need(pier.key(VK_RIGHT), "reference-action");
    pier.draw(image);
    fprintf(log, "{\"kind\":\"reference\",\"query\":%u,\"before\":%u,\"after\":%u,\"position\":%d}\n",
            query, before, lampColor(image), pier.value());
}

class Player {
    Clip& clip;
    Pier& pier;
    FILE* log;
    Clock::time_point start{};
    HWND window{};
    SoundOut sound;
    std::vector<std::uint32_t> level;
    bool started = false, paused = false, game = false, quit = false;
    bool full = false, active = false;
    int frame = 0;
    std::string label = "ready";
    int losses = 0, gains = 0;
    int paintCount = 0;
    RECT restore{};
    std::exception_ptr failure;

    void paint(HDC dc) {
        RECT client{};
        need(GetClientRect(window, &client) != 0, "client");
        const int scale = std::min(int(client.right)/Width, int(client.bottom)/Height);
        if (!scale) return;
        const int w = Width*scale, h = Height*scale;
        const int x = (int(client.right)-w)/2, y = (int(client.bottom)-h)/2;
        if (x || y) {
            PatBlt(dc, 0, 0, client.right, y, BLACKNESS);
            PatBlt(dc, 0, y+h, client.right, client.bottom-y-h, BLACKNESS);
            PatBlt(dc, 0, y, x, h, BLACKNESS);
            PatBlt(dc, x+w, y, client.right-x-w, h, BLACKNESS);
        }
        const auto& pixels = game ? level : clip.frames.at(frame).bgr;
        BITMAPINFO info{};
        auto& bm = info.bmiHeader;
        bm.biSize = sizeof(bm);
        bm.biWidth = Width;
        bm.biHeight = -Height;
        bm.biBitCount = 32;
        bm.biPlanes = 1;
        bm.biCompression = BI_RGB;
        SetStretchBltMode(dc, COLORONCOLOR);
        const int n = StretchDIBits(dc, x, y, w, h, 0, 0, Width, Height, pixels.data(), &info, DIB_RGB_COLORS, SRCCOPY);
        need(n != 0 && n != -1, "blit");
        ++paintCount;
    }

    void update() {
        need(InvalidateRect(window, nullptr, FALSE) != 0 && UpdateWindow(window) != 0, "redraw");
    }

    void event(const char* name) {
        fprintf(log, "{\"kind\":\"event\",\"name\":\"%s\",\"us\":%lld,\"frame\":%d,\"position\":%d,"
                     "\"losses\":%d,\"gains\":%d,\"paints\":%d,\"full\":%d,\"active\":%d,\"paused\":%d}\n",
                name, micros(start), frame, pier.value(), losses, gains, paintCount,
                int(full), int(active), int(paused));
        fflush(log);
    }

    void stage(const char* name) {
        label = name;
        update();
        std::string title = BYTE_STREAM ? "NekoBeacon x" : "NekoHarbor x";
        title += sizeof(void*) == 8 ? "64 " : "32 ";
        title += name;
        need(SetWindowTextA(window, title.c_str()) != 0, "title");
        event(name);
    }

    void resize() {
        full = !full;
        RECT rect = restore;
        if (full) {
            need(GetWindowRect(window, &restore) != 0, "restore");
            MONITORINFO screen{};
            screen.cbSize = sizeof(screen);
            need(GetMonitorInfoW(MonitorFromWindow(window, MONITOR_DEFAULTTONEAREST), &screen) != 0, "monitor");
            rect = screen.rcMonitor;
        }
        const DWORD style = full ? WS_POPUP : WS_OVERLAPPEDWINDOW;
        need(SetWindowLongPtrW(window, GWL_STYLE, static_cast<LONG_PTR>(style | WS_VISIBLE)) != 0, "style");
        need(SetWindowPos(window, nullptr, rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top,
                          SWP_FRAMECHANGED | SWP_NOZORDER | SWP_SHOWWINDOW) != 0, "place");
        update();
        event(full ? "full" : "window");
    }

    void enter(bool skip) {
        sound.stop();
        started = paused = false;
        level = clip.frames.back().bgr;
        pier.draw(level);
        game = true;
        event(skip ? "skip" : "end");
        stage("game");
    }

    void key(WPARAM code) {
        if (code == VK_ESCAPE) {
            event("quit");
            quit = true;
        } else if (code == VK_F11) {
            resize();
        } else if (game) {
            if (pier.key(code)) {
                pier.draw(level);
                stage("moved");
            }
        } else if (code == VK_SPACE) {
            if (!started) {
                sound.play(clip, 0);
                started = true;
                stage("playing");
                return;
            }
            paused = !paused;
            sound.pause(paused);
            stage(paused ? "paused" : "resumed");
        } else if (code == VK_RIGHT && started && paused) {
            sound.stop();
            clip.seek();
            need(clip.seekFinal == 135 && std::abs(clip.seekTime-Second*9/2) < 10000, "seek-position");
            frame = clip.seekFinal;
            sound.play(clip, clip.seekTime);
            paused = false;
            stage("seek");
        } else if (code == 'K' && started) {
            enter(true);
        }
    }

    void tick() {
        if (!started || paused) return;
        const Tick position = sound.position();
        int next = frame;
        while (next+1 < static_cast<int>(clip.frames.size()) && clip.frames[next+1].time <= position) ++next;
        if (next != frame) {
            frame = next;
            update();
            fprintf(log, "{\"kind\":\"present\",\"frame\":%d,\"audio\":%lld,\"us\":%lld}\n",
                    frame, position, micros(start));
        }
        if (sound.finished()) enter(false);
    }

    static LRESULT CALLBACK proc(HWND hwnd, UINT msg, WPARAM w, LPARAM l) noexcept {
        if (msg == WM_NCCREATE) {
            auto* p = static_cast<Player*>(reinterpret_cast<CREATESTRUCTW*>(l)->lpCreateParams);
            p->window = hwnd;
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(p));
        }
        auto* p = reinterpret_cast<Player*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
        if (p && !p->failure) {
            try {
                switch (msg) {
                case WM_CLOSE: p->quit = true; return 0;
                case WM_KEYDOWN:
                    if (!(l & 0x40000000)) p->key(w);
                    return 0;
                case WM_ERASEBKGND: return 1;
                case WM_PAINT: {
                    PAINTSTRUCT ps{};
                    auto dc = BeginPaint(hwnd, &ps);
                    if (dc) p->paint(dc);
                    EndPaint(hwnd, &ps);
                    return 0;
                }
                case WM_ACTIVATE: {
                    const bool now = LOWORD(w) != WA_INACTIVE;
                    if (now != p->active) {
                        p->active = now;
                        if (now) ++p->gains;
                        else ++p->losses;
                        p->event(now ? "focus" : "blur");
                    }
                    break;
                }
                }
            } catch (...) {
                p->failure = std::current_exception();
                p->quit = true;
                return 0;
            }
        }
        return DefWindowProcW(hwnd, msg, w, l);
    }

public:
    Player(Clip& c, Pier& p, FILE* f) : clip(c), pier(p), log(f) {}
    ~Player() { if (window) DestroyWindow(window); }

    void run() {
        start = Clock::now();
        need(clip.frames.size() == 240 && clip.frames[135].number == 135, "frame-count");
        WNDCLASSW cls{};
        cls.lpfnWndProc = proc;
        cls.lpszClassName = L"NekoHarborWindow";
        cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        cls.hInstance = GetModuleHandleW(nullptr);
        need(RegisterClassW(&cls) != 0, "class");
        RECT r{0, 0, 640, 360};
        need(AdjustWindowRect(&r, WS_OVERLAPPEDWINDOW, FALSE) != 0, "size");
        need(CreateWindowW(cls.lpszClassName, L"Media Foundation", WS_OVERLAPPEDWINDOW, 110, 110,
                           r.right-r.left, r.bottom-r.top, nullptr, nullptr, cls.hInstance, this) != nullptr, "window");
        ShowWindow(window, SW_SHOWNORMAL);
        stage("ready");
        while (!quit) {
            MSG msg{};
            while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
                if (quit) break;
            }
            if (quit) break;
            tick();
            need(micros(start) < 180'000'000, "window-timeout");
            MsgWaitForMultipleObjectsEx(0, nullptr, started && !paused ? 4 : 30, QS_ALLINPUT, MWMO_INPUTAVAILABLE);
        }
        if (failure) std::rethrow_exception(failure);
        need(game && label == "moved", "no-input");
    }
};
