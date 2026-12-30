// "Ветер", a small original Windows program built once for both operating systems.
// The reference uses a private desktop or a hidden D3D9 window. The guest uses
// normal Wine windows and receives input only from the VM's keyboard and pointer.
#include "device.hpp"
#include <mmsystem.h>
#include <psapi.h>
#include <sstream>
#include <string_view>

namespace wind {
constexpr unsigned bits = sizeof(void*) * 8;
constexpr char saved[] = "Wind1:lamp=1;right=1\n";
constexpr wchar_t windowClass[] = L"NekoWind.Window.1";

struct Clock {
    LARGE_INTEGER start{}, frequency{};
    Clock() {
        QueryPerformanceFrequency(&frequency);
        QueryPerformanceCounter(&start);
    }
    long long micros() const {
        LARGE_INTEGER now{};
        QueryPerformanceCounter(&now);
        return (now.QuadPart - start.QuadPart) * 1000000 / frequency.QuadPart;
    }
};

struct Output {
    HANDLE handle;
    explicit Output(const std::string& path)
        : handle(CreateFileA(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr, CREATE_NEW,
                             FILE_ATTRIBUTE_NORMAL, nullptr)) {
        if (handle == INVALID_HANDLE_VALUE) throw std::runtime_error("output already exists or inaccessible");
    }
    Output(const Output&) = delete;
    ~Output() { CloseHandle(handle); }
    void write(const void* ptr, size_t count) const {
        DWORD n{};
        if (count > MAXDWORD || !WriteFile(handle, ptr, static_cast<DWORD>(count), &n, nullptr) || n != count)
            throw std::runtime_error("short write");
    }
    void line(const std::string& text) const { write(text.data(), text.size()); }
};

bool previous() {
    HANDLE file = CreateFileW(L"wind-flight.dat", GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING,
                              FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (file == INVALID_HANDLE_VALUE && GetLastError() == ERROR_FILE_NOT_FOUND) return false;
    if (file == INVALID_HANDLE_VALUE) throw std::runtime_error("inaccessible save");
    char bytesRead[sizeof(saved)]{};
    DWORD n{};
    const auto ok = ReadFile(file, bytesRead, sizeof(bytesRead), &n, nullptr);
    CloseHandle(file);
    if (!ok || n != sizeof(saved) - 1 || std::memcmp(bytesRead, saved, sizeof(saved) - 1))
        throw std::runtime_error("invalid save");
    return true;
}

std::string quoted(const std::wstring& text) {
    std::string out = "\"";
    for (wchar_t c : text) {
        char hex[9]{};
        std::snprintf(hex, sizeof(hex), "\\u%04x", static_cast<unsigned>(c));
        out += hex;
    }
    return out + "\"";
}

struct Keys {
    bool quit = false, focus = false, lamp = false;
    bool simulated = false;
    bool wantSize = false, wantFull = false, escape = false;
    int right = 0, clicks = 0, losses = 0, gains = 0;
    std::wstring typed;
};

LRESULT CALLBACK events(HWND window, UINT msg, WPARAM w, LPARAM l) {
    if (msg == WM_NCCREATE) {
        auto* create = reinterpret_cast<CREATESTRUCTW*>(l);
        SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(create->lpCreateParams));
    }
    auto* keys = reinterpret_cast<Keys*>(GetWindowLongPtrW(window, GWLP_USERDATA));
    if (keys) {
        switch (msg) {
        case WM_CLOSE: keys->quit = true; return 0;
        case WM_ACTIVATE: {
            const bool now = LOWORD(w) != WA_INACTIVE;
            if (now && !keys->focus) ++keys->gains;
            if (!now && keys->focus) ++keys->losses;
            keys->focus = now;
            if (keys->simulated) return 0;
            break;
        }
        case WM_KEYDOWN:
            if (l & (1L << 30)) return 0;
            if (w == VK_RIGHT) ++keys->right;
            else if (w == VK_F2) keys->wantSize = true;
            else if (w == VK_F11) keys->wantFull = true;
            else if (w == VK_ESCAPE) keys->escape = true;
            return 0;
        case WM_CHAR:
            if (w >= 32 && w < 65536 && keys->typed.size() < 32)
                keys->typed.push_back(static_cast<wchar_t>(w));
            return 0;
        case WM_LBUTTONDOWN: {
            const auto x = static_cast<short>(LOWORD(l));
            const auto y = static_cast<short>(HIWORD(l));
            if (x >= 20 && x < 620 && y >= 20 && y < 340) {
                ++keys->clicks;
                keys->lamp = !keys->lamp;
            }
            return 0;
        }
        case WM_ERASEBKGND: return 1;
        default: break;
        }
    }
    return DefWindowProcW(window, msg, w, l);
}

void pump(Keys& keys) {
    MSG msg{};
    while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
        if (msg.message == WM_QUIT) keys.quit = true;
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    if (keys.quit) throw std::runtime_error("window closed");
}

constexpr DWORD normalStyle = WS_OVERLAPPEDWINDOW;
RECT outside(LONG w, LONG h) {
    RECT r{0, 0, w, h};
    if (!AdjustWindowRectEx(&r, normalStyle, FALSE, 0)) throw std::runtime_error("AdjustWindowRectEx");
    return {0, 0, r.right - r.left, r.bottom - r.top};
}

void dimensions(HWND window, Keys& keys, unsigned w, unsigned h) {
    for (int i = 0; i < 250; ++i) {
        pump(keys);
        RECT r{};
        if (!GetClientRect(window, &r)) throw std::runtime_error("GetClientRect");
        if (r.right == static_cast<LONG>(w) && r.bottom == static_cast<LONG>(h) && !IsIconic(window)) return;
        Sleep(12);
    }
    throw std::runtime_error("wrong client size");
}

void referenceDesktop() {
    const auto label = L"NekoWind-QA-" + std::to_wstring(GetCurrentProcessId()) + L"-" +
                       std::to_wstring(GetTickCount64());
    // No access to switch desktops or to inject input into another session.
    const DWORD access = DESKTOP_CREATEWINDOW | DESKTOP_CREATEMENU | DESKTOP_READOBJECTS |
                         DESKTOP_WRITEOBJECTS | DESKTOP_ENUMERATE;
    const auto desk = CreateDesktopW(label.c_str(), nullptr, nullptr, 0, access, nullptr);
    if (!desk || !SetThreadDesktop(desk)) throw std::runtime_error("private desktop unavailable");
    // Its handle remains attached to this one thread until process exit.
}

unsigned stereo(bool query) {
    constexpr DWORD rate = 48000;
    WAVEFORMATEX fmt{WAVE_FORMAT_PCM, 2, rate, rate * 4, 4, 16, 0};
    if (query) return waveOutOpen(nullptr, WAVE_MAPPER, &fmt, 0, 0, WAVE_FORMAT_QUERY);
    // Two 120 ms test pulses, 400 ms apart. The input is never opened.
    std::vector<short> samples(rate * 2);
    for (int channel = 0; channel < 2; ++channel) {
        const double hz = channel ? 880 : 440;
        const int offset = 9600 + channel * 19200;
        for (int i = 0; i < 5760; ++i) {
            const double scale = std::min({1., i / 180., (5759 - i) / 180.});
            samples[(offset + i) * 2 + channel] =
                static_cast<short>(6000 * scale * std::sin(i * hz * 6.283185307179586 / rate));
        }
    }
    HWAVEOUT out{};
    MMRESULT status = waveOutOpen(&out, WAVE_MAPPER, &fmt, 0, 0, CALLBACK_NULL);
    if (status) return status;
    WAVEHDR hdr{};
    hdr.lpData = reinterpret_cast<char*>(samples.data());
    hdr.dwBufferLength = static_cast<DWORD>(samples.size() * sizeof(short));
    status = waveOutPrepareHeader(out, &hdr, sizeof(hdr));
    if (!status) {
        status = waveOutWrite(out, &hdr, sizeof(hdr));
        for (int i = 0; i < 600 && !status && !(hdr.dwFlags & WHDR_DONE); ++i) Sleep(10);
        if (!status && !(hdr.dwFlags & WHDR_DONE)) status = MMSYSERR_ERROR;
        if (status) waveOutReset(out);
        const auto unprepare = waveOutUnprepareHeader(out, &hdr, sizeof(hdr));
        if (!status) status = unprepare;
    }
    const auto close = waveOutClose(out);
    return status ? status : close;
}

void play(HINSTANCE instance, bool guest, Target requested, const Clock& started) {
    // Intel's D3D9 HAL returns D3DERR_NOTAVAILABLE on a private desktop.
    // Never show or activate that test window on the interactive desktop.
    const bool hidden = !guest && WIND_API == 9;
    if (!guest && !hidden) referenceDesktop();
    SetProcessDPIAware();
    const bool repeat = previous();
    const std::string prefix = repeat ? "wind-2" : "wind-1";
    Output log(prefix + ".jsonl");
    Keys keys;
    keys.simulated = hidden;
    keys.lamp = repeat;
    keys.right = repeat ? 1 : 0;
    WNDCLASSEXW cls{};
    cls.cbSize = sizeof(cls);
    cls.lpfnWndProc = events;
    cls.lpszClassName = windowClass;
    cls.hInstance = instance;
    cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    if (!RegisterClassExW(&cls)) throw std::runtime_error("RegisterClassEx");
    const auto normal = outside(640, 360);
    const auto window = CreateWindowExW(0, windowClass, L"NekoWind · Ветер", normalStyle,
                                        70, 88, normal.right, normal.bottom, nullptr, nullptr, instance, &keys);
    if (!window) throw std::runtime_error("CreateWindow");
    if (hidden) SendMessageW(window, WM_ACTIVATE, WA_ACTIVE, 0);
    else {
        ShowWindow(window, SW_SHOWNORMAL);
        UpdateWindow(window);
        SetActiveWindow(window);
    }
    dimensions(window, keys, 640, 360);
    const auto init = started.micros();
    Device device(window, 640, 360, requested);
    const auto created = started.micros();
    unsigned w = 640, h = 360;
    Canvas scene(w, h, WIND_API == 9);
    auto render = [&](unsigned frame, Frame* capture = nullptr) {
        scene.draw(frame, keys.lamp, keys.right);
        return device.render(scene.vertices, capture);
    };
    const auto first = render(0);
    const auto firstUs = started.micros();
    const auto& id = device.info;
    std::ostringstream header;
    header << "{\"kind\":\"startup\",\"api\":" << WIND_API << ",\"bits\":" << bits
           << ",\"mode\":\"" << (guest ? "guest" : requested == Target::warp ? "warp" :
                                  requested == Target::nvidia ? "nvidia" : "reference") << "\""
           << ",\"focus_test\":\"" << (guest ? "desktop" : hidden ? "messages" : "private") << "\""
           << ",\"load\":" << int(repeat) << ",\"vendor\":" << id.vendor << ",\"device\":" << id.device
           << ",\"name\":" << quoted(id.name) << ",\"driver\":" << id.driver.QuadPart
           << ",\"feature\":" << id.feature << ",\"software_flag\":" << int(id.software)
           << ",\"init_us\":" << init << ",\"device_us\":" << created - init
           << ",\"first_us\":" << firstUs << ",\"present\":" << first << "}\n";
    log.line(header.str());

    std::ostringstream perf;
    perf << "{\"kind\":\"sequence\",\"interval_us\":[";
    long long t = started.micros();
    unsigned occluded = 0;
    for (unsigned i = 1; i <= 120; ++i) {
        if (render(i) != S_OK) ++occluded;
        pump(keys);
        const auto now = started.micros();
        if (i > 1) perf << ',';
        perf << now - t;
        t = now;
    }
    PROCESS_MEMORY_COUNTERS_EX memory{};
    memory.cb = sizeof(memory);
    if (!GetProcessMemoryInfo(GetCurrentProcess(), reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&memory),
                              sizeof(memory))) throw std::runtime_error("GetProcessMemoryInfo");
    perf << "],\"occluded\":" << occluded << ",\"working_set\":" << memory.WorkingSetSize
         << ",\"private\":" << memory.PrivateUsage << ",\"peak\":" << memory.PeakWorkingSetSize << "}\n";
    log.line(perf.str());

    const std::wstring caption = L"NekoWind " + std::to_wstring(WIND_API) + L" x" + std::to_wstring(bits) + L" ";
    auto capture = [&](const std::string& stage) {
        pump(keys);
        dimensions(window, keys, w, h);
        if (hidden && IsWindowVisible(window)) throw std::runtime_error("unexpected visible D3D9 reference");
        Frame result(w, h);
        const auto before = started.micros();
        const auto status = render(0, &result);
        const auto copied = started.micros();
        {
            Output ppm(prefix + "-" + stage + ".ppm");
            ppm.line("P6\n" + std::to_string(w) + " " + std::to_string(h) + "\n255\n");
            ppm.write(result.rgb.data(), result.rgb.size());
        }
        std::ostringstream row;
        row << "{\"kind\":\"frame\",\"stage\":\"" << stage << "\",\"width\":" << w
            << ",\"height\":" << h << ",\"present\":" << status
            << ",\"readback_us\":" << copied - before << ",\"save_us\":" << started.micros() - copied
            << ",\"right\":" << keys.right << ",\"clicks\":" << keys.clicks << ",\"lamp\":" << int(keys.lamp)
            << ",\"text\":" << quoted(keys.typed) << ",\"losses\":" << keys.losses
            << ",\"gains\":" << keys.gains << ",\"active\":" << int(keys.focus) << "}\n";
        log.line(row.str());
        const auto title = caption + std::wstring(stage.begin(), stage.end());
        if (!SetWindowTextW(window, title.c_str())) throw std::runtime_error("SetWindowText");
    };
    auto wait = [&](auto done, const char* label) {
        const auto limit = GetTickCount64() + 120000;
        for (;;) {
            pump(keys);
            if (done()) break;
            if (keys.escape || GetTickCount64() >= limit) throw std::runtime_error(label);
            if (!IsIconic(window) && keys.focus) render(0);
            MsgWaitForMultipleObjectsEx(0, nullptr, 100, QS_ALLINPUT, MWMO_INPUTAVAILABLE);
        }
    };
    auto key = [&](unsigned code) {
        if (guest) return;
        SendMessageW(window, WM_KEYDOWN, code, 1);
        SendMessageW(window, WM_KEYUP, code, static_cast<LPARAM>(0xc0000001u));
    };
    auto resize = [&](RECT where) {
        if (!SetWindowPos(window, nullptr, where.left, where.top, where.right - where.left, where.bottom - where.top,
                          SWP_FRAMECHANGED | SWP_NOZORDER | SWP_NOACTIVATE)) throw std::runtime_error("SetWindowPos");
        dimensions(window, keys, w, h);
        device.resize(w, h);
        scene = Canvas(w, h, WIND_API == 9);
    };

    if (repeat) capture("again");
    else {
        capture("window");
        if (!guest) {
            SendMessageW(window, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(320, 180));
            SendMessageW(window, WM_LBUTTONUP, 0, MAKELPARAM(320, 180));
            key(VK_RIGHT);
            SendMessageW(window, WM_CHAR, L'a', 1);
            SendMessageW(window, WM_CHAR, L'ф', 1);
        }
        wait([&] { return keys.typed.size() >= 2 && keys.clicks && keys.right; }, "input timeout");
        if (keys.typed != L"aф" || keys.clicks != 1 || !keys.lamp || keys.right != 1)
            throw std::runtime_error("wrong mouse/key/text sequence");
        const auto sound = stereo(!guest);
        log.line(std::string("{\"kind\":\"audio\",\"operation\":\"") + (guest ? "write" : "query") +
                 "\",\"result\":" + std::to_string(sound) + "}\n");
        capture("input");
        key(VK_F2);
        wait([&] { return keys.wantSize; }, "resize timeout");
        w = 800;
        h = 450;
        auto larger = outside(800, 450);
        OffsetRect(&larger, 70, 88);
        resize(larger);
        capture("size");
        key(VK_F11);
        wait([&] { return keys.wantFull; }, "fullscreen timeout");
        MONITORINFO screen{};
        screen.cbSize = sizeof(screen);
        if (!GetMonitorInfoW(MonitorFromWindow(window, MONITOR_DEFAULTTONEAREST), &screen))
            throw std::runtime_error("monitor information");
        const auto area = screen.rcMonitor;
        w = static_cast<unsigned>(area.right - area.left);
        h = static_cast<unsigned>(area.bottom - area.top);
        if (w < 640 || h < 360 || w > 8192 || h > 8192) throw std::runtime_error("unexpected display size");
        if (!SetWindowLongPtrW(window, GWL_STYLE, hidden ? WS_POPUP : WS_POPUP | WS_VISIBLE))
            throw std::runtime_error("borderless");
        resize(area);
        capture("full");
        const int before = keys.losses;
        if (hidden) {
            SendMessageW(window, WM_ACTIVATE, WA_INACTIVE, 0);
            SendMessageW(window, WM_ACTIVATE, WA_ACTIVE, 0);
        } else if (!guest) {
            auto second = CreateWindowExW(0, L"STATIC", L"NekoWind focus", WS_OVERLAPPEDWINDOW,
                                         5, 5, 200, 120, nullptr, nullptr, instance, nullptr);
            if (!second) throw std::runtime_error("focus window");
            ShowWindow(second, SW_SHOWNORMAL);
            SetActiveWindow(second);
            pump(keys);
            SetActiveWindow(window);
            DestroyWindow(second);
        }
        wait([&] { return keys.losses > before && keys.focus && !IsIconic(window); }, "focus return timeout");
        capture("back");
    }
    key(VK_ESCAPE);
    wait([&] { return keys.escape; }, "finish timeout");
    if (!repeat) {
        Output state("wind-flight.dat");
        state.write(saved, sizeof(saved) - 1);
    }
    log.line("{\"kind\":\"done\"}\n");
    DestroyWindow(window);
}
} // namespace wind

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, LPWSTR cmd, int) {
    const wind::Clock start;
    SetErrorMode(SEM_NOGPFAULTERRORBOX | SEM_FAILCRITICALERRORS);
    const std::wstring_view mode(cmd);
    if (mode != L"--guest" && mode != L"--reference" && mode != L"--reference-warp" &&
        mode != L"--reference-nvidia") return 2;
    try {
        const auto target = mode == L"--reference-nvidia" ? wind::Target::nvidia :
                            mode == L"--reference-warp" ? wind::Target::warp : wind::Target::system;
        wind::play(instance, mode == L"--guest", target, start);
        return 0;
    } catch (const std::exception& e) {
        try {
            wind::Output("wind-error.txt").line(std::string(e.what()) + "\n");
        } catch (...) {}
        return 1;
    }
}
