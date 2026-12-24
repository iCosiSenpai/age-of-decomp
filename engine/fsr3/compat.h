// What AMD's sources take from Microsoft's C library and compiler, for every other one (build.py includes it first).
// Age of Decomp's own file.
#pragma once
#include <cmath>
#include <locale>
#include <mutex>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#ifndef _countof
#define _countof(a) (sizeof(a) / sizeof *(a))
#endif
#ifndef _WIN32
#define __declspec(what) __attribute__((visibility("default")))
#define UNREFERENCED_PARAMETER(p) ((void)(p))
template <size_t N> inline void wcscpy_s(wchar_t (&to)[N], const wchar_t* from) { wcsncpy(to, from, N - 1), to[N - 1] = 0; }
inline void wcscpy_s(wchar_t* to, size_t n, const wchar_t* from) { wcsncpy(to, from, n - 1), to[n - 1] = 0; }
inline void strcpy_s(char* to, size_t n, const char* from) { strncpy(to, from, n - 1), to[n - 1] = 0; }
// The names of resources and passes, all ASCII, whatever the locale is.
inline void wcstombs_s(size_t* done, char* to, size_t size, const wchar_t* from, size_t)
{
    size_t n = 0;
    for (; from[n] && n + 1 < size; n++) to[n] = from[n] < 128 ? (char)from[n] : '?';
    to[n] = 0;
    if (done) *done = n + 1;
}
#endif
