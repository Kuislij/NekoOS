// Read the original MP4 with Media Foundation. No codec or player is linked into this probe.
#pragma once
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <mfapi.h>
#include <mferror.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <mmsystem.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <utility>
#include <vector>

using Microsoft::WRL::ComPtr;
using Clock = std::chrono::steady_clock;
using Tick = long long;
inline constexpr int Width = 320, Height = 180, Rate = 48000;
inline constexpr Tick Second = 10'000'000;
inline constexpr wchar_t Movie[] = L"Lighthouse.mp4";

inline Tick micros(Clock::time_point start) {
    return std::chrono::duration_cast<std::chrono::microseconds>(Clock::now()-start).count();
}

struct Failure {
    const char* stage;
    HRESULT code;
};

inline void check(HRESULT hr, const char* stage) {
    if (FAILED(hr)) throw Failure{stage, hr};
}

inline void need(bool ok, const char* stage) {
    if (!ok) throw Failure{stage, E_UNEXPECTED};
}

struct Media {
    Media() {
        check(CoInitializeEx(nullptr, COINIT_MULTITHREADED), "com");
        check(MFStartup(MF_VERSION), "startup");
    }
    Media(const Media&) = delete;
    Media& operator=(const Media&) = delete;
    ~Media() {
        MFShutdown();
        CoUninitialize();
    }
};

struct Frame {
    Tick time = 0, duration = 0;
    int number = 0, lamp = 0;
    std::array<int, 8> cells{};
    std::vector<std::uint32_t> bgr;
};

struct Sound {
    Tick time, duration;
    unsigned samples;
};

struct Clip {
    std::vector<Frame> frames;
    std::vector<Sound> chunks;
    std::vector<short> pcm;
    Tick firstPicture = 0, decodeUs = 0, seekUs = 0;
    int seekFirst = -1, seekFinal = -1;
    Tick seekTime = -1;
    void read();
    void seek();
    void report(FILE* file) const;
};

inline WAVEFORMATEX soundFormat() {
    return WAVEFORMATEX{WAVE_FORMAT_PCM, 2, Rate, Rate*4, 4, 16, 0};
}

class Source {
    bool video;
    DWORD stream;
    ComPtr<IMFSourceReader> reader;
    ComPtr<IMFByteStream> bytes;

    void format() {
        ComPtr<IMFMediaType> native, output;
        GUID codec{};
        check(reader->GetNativeMediaType(stream, 0, &native), video ? "video-native" : "audio-native");
        check(native->GetGUID(MF_MT_SUBTYPE, &codec), "subtype");
        need(codec == (video ? MFVideoFormat_H264 : MFAudioFormat_AAC), video ? "h264" : "aac");
        check(MFCreateMediaType(&output), "media-type");
        check(output->SetGUID(MF_MT_MAJOR_TYPE, video ? MFMediaType_Video : MFMediaType_Audio), "major");
        check(output->SetGUID(MF_MT_SUBTYPE, video ? MFVideoFormat_NV12 : MFAudioFormat_PCM), "subtype");
        if (!video) {
            check(output->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, Rate), "frequency");
            check(output->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, 2), "channels");
            check(output->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16), "bits");
        }
        check(reader->SetCurrentMediaType(stream, nullptr, output.Get()), video ? "video-decoder" : "audio-decoder");
        validate();
    }

    void validate() {
        ComPtr<IMFMediaType> actual;
        check(reader->GetCurrentMediaType(stream, &actual), "selected-format");
        GUID type{};
        check(actual->GetGUID(MF_MT_SUBTYPE, &type), "selected-subtype");
        if (video) {
            UINT32 width = 0, height = 0;
            check(MFGetAttributeSize(actual.Get(), MF_MT_FRAME_SIZE, &width, &height), "size");
            need(width == 1280 && height == 720 && type == MFVideoFormat_NV12, "nv12");
            need(MFGetAttributeUINT32(actual.Get(), MF_MT_DEFAULT_STRIDE, width) == width, "stride");
        } else {
            need(type == MFAudioFormat_PCM && MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_NUM_CHANNELS, 0) == 2
                 && MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_SAMPLES_PER_SECOND, 0) == Rate
                 && MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_BITS_PER_SAMPLE, 0) == 16, "pcm");
        }
    }

public:
    explicit Source(bool requestVideo) : video(requestVideo),
        stream(static_cast<DWORD>(requestVideo ? MF_SOURCE_READER_FIRST_VIDEO_STREAM
                                                : MF_SOURCE_READER_FIRST_AUDIO_STREAM)) {
        ComPtr<IMFAttributes> attrs;
        check(MFCreateAttributes(&attrs, 1), "attributes");
        check(attrs->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, FALSE), "software");
        wchar_t path[1024]{};
        const DWORD length = GetFullPathNameW(Movie, 1024, path, nullptr);
        need(length > 0 && length < 1024, "path");
#if BYTE_STREAM
        check(MFCreateFile(MF_ACCESSMODE_READ, MF_OPENMODE_FAIL_IF_NOT_EXIST, MF_FILEFLAGS_NONE, path, &bytes),
              "open-file");
        check(MFCreateSourceReaderFromByteStream(bytes.Get(), attrs.Get(), &reader), "open-stream");
#else
        check(MFCreateSourceReaderFromURL(path, attrs.Get(), &reader), "open-url");
#endif
        check(reader->SetStreamSelection(static_cast<DWORD>(MF_SOURCE_READER_ALL_STREAMS), FALSE), "deselect");
        check(reader->SetStreamSelection(stream, TRUE), video ? "select-video" : "select-audio");
        format();
    }

    void position(Tick value) {
        PROPVARIANT at{};
        at.vt = VT_I8;
        at.hVal.QuadPart = value;
        check(reader->SetCurrentPosition(GUID_NULL, at), "seek");
    }

    template<typename Receiver> void read(Receiver receive) {
        for (int i = 0; i != 1200; ++i) {
            ComPtr<IMFSample> sample;
            DWORD flags = 0, index = 0;
            Tick pts = 0;
            check(reader->ReadSample(stream, 0, &index, &flags, &pts, &sample), video ? "read-video" : "read-audio");
            need(!(flags & MF_SOURCE_READERF_ERROR), "error-flag");
            if (flags & MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED) validate();
            if (sample) {
                Tick stamp = 0, duration = 0;
                check(sample->GetSampleTime(&stamp), "timestamp");
                check(sample->GetSampleDuration(&duration), "duration");
                need(stamp == pts && duration >= 0, "source-clock");
                ComPtr<IMFMediaBuffer> buffer;
                check(sample->ConvertToContiguousBuffer(&buffer), "buffer");
                BYTE* data = nullptr;
                DWORD length = 0;
                check(buffer->Lock(&data, nullptr, &length), "buffer-lock");
                bool more = false;
                try {
                    more = receive(data, length, pts, duration);
                } catch (...) {
                    buffer->Unlock();
                    throw;
                }
                check(buffer->Unlock(), "buffer-unlock");
                if (!more) return;
            }
            if (flags & MF_SOURCE_READERF_ENDOFSTREAM) return;
        }
        throw Failure{"unbounded-stream", E_UNEXPECTED};
    }
};

// The film was drawn on a 320x180 grid, then enlarged four times with nearest sampling.
inline Frame picture(const BYTE* data, DWORD size, Tick time, Tick duration) {
    need(size == 1280*720*3/2, "video-size");
    Frame f;
    f.time = time;
    f.duration = duration;
    auto luma = [&](int x, int y) { return data[(4*y+2)*1280+4*x+2]; };
    f.lamp = luma(244, 48);
    for (int bit = 0; bit < 8; ++bit) {
        f.cells[bit] = luma(15 + bit*8, 173);
        if (f.cells[bit] > 150) f.number |= 1 << bit;
    }
    auto channel = [](int v) { return static_cast<unsigned>(std::clamp((v+128)/256, 0, 255)); };
    f.bgr.resize(Width * Height);
    for (int y = 0; y < Height; ++y) {
        const auto* uv = data + 1280*720 + (y*2+1)*1280;
        for (int x = 0; x < Width; ++x) {
            const int a = (luma(x, y) - 16)*298;
            const int u = uv[4*x+2]-128, v = uv[4*x+3]-128;
            f.bgr[y*Width+x] = (channel(a+459*v) << 16) | (channel(a-55*u-136*v) << 8) | channel(a+541*u);
        }
    }
    return f;
}

inline void Clip::read() {
    const auto start = Clock::now();
    auto video = [&]() {
        Source reader(true);
        reader.read([&](const BYTE* bytes, DWORD size, Tick pts, Tick duration) {
            need(frames.size() < 260, "extra-frames");
            frames.push_back(picture(bytes, size, pts, duration));
            if (frames.size() == 1) firstPicture = micros(start);
            return true;
        });
        need(!frames.empty(), "empty-video");
    };
    auto audio = [&]() {
        Source reader(false);
        reader.read([&](const BYTE* bytes, DWORD size, Tick pts, Tick duration) {
            need(size % 4 == 0 && size <= 4*Rate && pcm.size() + size/2 <= 9*Rate*2, "audio-size");
            if (size) {
                const auto offset = pcm.size();
                pcm.resize(offset + size/2);
                std::memcpy(pcm.data()+offset, bytes, size);
                chunks.push_back(Sound{pts, duration, static_cast<unsigned>(size/4)});
            }
            return true;
        });
        need(!pcm.empty(), "empty-audio");
    };
#if BYTE_STREAM
    audio();
    video();
#else
    video();
    audio();
#endif
    decodeUs = micros(start);
}

// A random access request can land at an earlier key frame. Decode up to frame 135.
inline void Clip::seek() {
    const auto start = Clock::now();
    Source reader(true);
    reader.position(Second*9/2);
    reader.read([&](const BYTE* bytes, DWORD size, Tick pts, Tick duration) {
        Frame f = picture(bytes, size, pts, duration);
        if (seekFirst < 0) seekFirst = f.number;
        seekFinal = f.number;
        seekTime = pts;
        return f.number < 135;
    });
    seekUs = micros(start);
}

inline void Clip::report(FILE* file) const {
    fprintf(file, "{\"kind\":\"clip\",\"first_us\":%lld,\"decode_us\":%lld,\"seek_us\":%lld,"
                  "\"seek\":[%d,%d,%lld],\"frames\":[", firstPicture, decodeUs, seekUs, seekFirst, seekFinal, seekTime);
    bool next = false;
    for (const Frame& f : frames) {
        fprintf(file, "%s[%lld,%lld,%d,%d", next ? "," : "", f.time, f.duration, f.number, f.lamp);
        for (const int v : f.cells) fprintf(file, ",%d", v);
        fputc(']', file);
        next = true;
    }
    fputs("],\"audio\":[", file);
    next = false;
    for (const Sound& c : chunks) {
        fprintf(file, "%s[%lld,%lld,%u]", next ? "," : "", c.time, c.duration, c.samples);
        next = true;
    }
    // One point per millisecond for each channel. Only nonzero points from the decoded asset.
    fputs("],\"peaks\":[", file);
    next = false;
    for (size_t i = 0; i < pcm.size(); i += 96) {
        int peak[2]{};
        for (size_t j = i; j < std::min(pcm.size(), i+96); ++j) {
            peak[j&1] = std::max(peak[j&1], std::abs(int(pcm[j])));
        }
        if (peak[0] || peak[1]) {
            fprintf(file, "%s[%zu,%d,%d]", next ? "," : "", i/96, peak[0], peak[1]);
            next = true;
        }
    }
    fputs("]}\n", file);
    fflush(file);
}
