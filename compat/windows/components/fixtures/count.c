/* Two independently versioned copies expose the same small interface. */
#include <windows.h>
#ifndef VERSION
#error Supply the component version
#endif

__declspec(dllexport) unsigned __cdecl CountWords(const unsigned char *text, unsigned length, unsigned *version) {
    unsigned count = 0;
    int word = 0;
    *version = VERSION;
    for (unsigned i = 0; i < length; ++i) {
        int next = text[i] > ' ';
        if (next && !word) ++count;
        word = next;
    }
    return count;
}
