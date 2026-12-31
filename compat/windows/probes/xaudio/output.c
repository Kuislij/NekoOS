/* XAudio2 2.8 functional probe for #53 and #76. No device names or user data.
 * Submit silence only. On a missing output never use a spurious success pointer.
 */
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <initguid.h>
#include <mmdeviceapi.h>
#include <xaudio2.h>
#include <stdio.h>

static HRESULT endpoint(void)
{
    IMMDeviceEnumerator *enumerator = NULL;
    IMMDevice *device = NULL;
    HRESULT hr = CoCreateInstance(&CLSID_MMDeviceEnumerator, NULL, CLSCTX_INPROC_SERVER,
                                  &IID_IMMDeviceEnumerator, (void **)&enumerator);
    if (FAILED(hr)) return hr;
    hr = IMMDeviceEnumerator_GetDefaultAudioEndpoint(enumerator, eRender, eConsole, &device);
    if (device) IMMDevice_Release(device);
    IMMDeviceEnumerator_Release(enumerator);
    return hr;
}

static int drain(IXAudio2 *engine)
{
    static const short silence[4800 * 2];
    WAVEFORMATEX fmt = {WAVE_FORMAT_PCM, 2, 48000, 192000, 4, 16, 0};
    IXAudio2SourceVoice *src = NULL;
    XAUDIO2_BUFFER buf = {0};
    XAUDIO2_VOICE_STATE state = {0};
    HRESULT hr = IXAudio2_CreateSourceVoice(engine, &src, &fmt, 0, XAUDIO2_DEFAULT_FREQ_RATIO,
                                            NULL, NULL, NULL);
    if (FAILED(hr)) return 0;
    /* Leave this stream open until GetState samples its cumulative counter. */
    buf.AudioBytes = sizeof(silence);
    buf.pAudioData = (const BYTE *)silence;
    hr = IXAudio2SourceVoice_SubmitSourceBuffer(src, &buf, NULL);
    if (SUCCEEDED(hr)) hr = IXAudio2SourceVoice_Start(src, 0, XAUDIO2_COMMIT_NOW);
    if (SUCCEEDED(hr)) {
        for (int i = 0; i < 250; ++i) {
            Sleep(20);
            IXAudio2SourceVoice_GetState(src, &state, 0);
            if (!state.BuffersQueued) break;
        }
    }
    printf("stream=%08lx queued=%u frames=%llu\n", (unsigned long)hr, state.BuffersQueued,
           (unsigned long long)state.SamplesPlayed);
    IXAudio2SourceVoice_DestroyVoice(src);
    return SUCCEEDED(hr) && !state.BuffersQueued && state.SamplesPlayed == 4800;
}

int main(void)
{
    IXAudio2 *engine = NULL;
    HRESULT missing = HRESULT_FROM_WIN32(ERROR_NOT_FOUND);
    if (FAILED(CoInitializeEx(NULL, COINIT_MULTITHREADED))) return 10;
    HRESULT output = endpoint();
    HRESULT init = XAudio2Create(&engine, 0, XAUDIO2_DEFAULT_PROCESSOR);
    printf("PE%u render=%08lx engine=%08lx\n", (unsigned)(sizeof(void *) * 8),
           (unsigned long)output, (unsigned long)init);
    if (init != S_OK || !engine || (output != S_OK && output != missing)) return 11;
    for (int i = 1; i <= 2; ++i) {
        IXAudio2MasteringVoice *master = NULL;
        HRESULT hr = IXAudio2_CreateMasteringVoice(engine, &master, XAUDIO2_DEFAULT_CHANNELS,
            XAUDIO2_DEFAULT_SAMPLERATE, 0, NULL, NULL, AudioCategory_GameEffects);
        printf("try=%d master=%08lx assigned=%d\n", i, (unsigned long)hr, master != NULL);
        fflush(stdout);
        if (output == missing) {
            if (hr != missing || master != NULL) return 12;
        } else {
            if (hr != S_OK || !master) return 13;
            if (!drain(engine)) return 14;
            IXAudio2MasteringVoice_DestroyVoice(master);
        }
    }
    IXAudio2_Release(engine);
    CoUninitialize();
    return 0;
}
