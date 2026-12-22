// NativeSculpt - GPL-3.0-or-later
// Optional in-place vertex uploads for Blender's OpenGL backend.
//
// Python's gpu module can only create vertex buffers, not update them. Buffers are still created
// and drawn by the gpu module; here we ask OpenGL which buffer a just-drawn batch uses and later
// copy new vertices into it from a persistently mapped ring, filled by all worker threads.
#pragma once
#include "common.h"
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

struct GLUpload {
  using Sync = void *;
  void(APIENTRY *getAttribiv)(unsigned, unsigned, int *) = nullptr;
  void(APIENTRY *bufParam)(unsigned, unsigned, int *) = nullptr;
  void(APIENTRY *createBuffers)(int, unsigned *) = nullptr;
  void(APIENTRY *deleteBuffers)(int, const unsigned *) = nullptr;
  void(APIENTRY *storage)(unsigned, intptr_t, const void *, unsigned) = nullptr;
  void *(APIENTRY *mapRange)(unsigned, intptr_t, intptr_t, unsigned) = nullptr;
  void(APIENTRY *copySub)(unsigned, unsigned, intptr_t, intptr_t, intptr_t) = nullptr;
  Sync(APIENTRY *fence)(unsigned, unsigned) = nullptr;
  unsigned(APIENTRY *waitSync)(Sync, unsigned, uint64_t) = nullptr;
  void(APIENTRY *deleteSync)(Sync) = nullptr;
  unsigned char(APIENTRY *isBuffer)(unsigned) = nullptr;

  static constexpr int SEGS = 6;
  static constexpr size_t SEG = (size_t)32 << 20;
  unsigned ring = 0;
  uint8_t *map = nullptr;
  Sync fences[SEGS]{};
  int seg = 0;
  size_t used = 0;
  bool ok = false;

  bool init() {
    if (ok) return true;
    HMODULE gl = GetModuleHandleA("opengl32.dll");
    if (!gl) return false;
    auto wgl = (PROC(WINAPI *)(LPCSTR))GetProcAddress(gl, "wglGetProcAddress");
    auto ctx = (HGLRC(WINAPI *)())GetProcAddress(gl, "wglGetCurrentContext");
    if (!wgl || !ctx || !ctx()) return false;
    auto get = [&](auto &f, const char *n) {
      f = (std::remove_reference_t<decltype(f)>)(void *)wgl(n);
      return f != nullptr;
    };
    if (!(get(getAttribiv, "glGetVertexAttribiv") && get(bufParam, "glGetNamedBufferParameteriv") &&
          get(createBuffers, "glCreateBuffers") && get(deleteBuffers, "glDeleteBuffers") &&
          get(storage, "glNamedBufferStorage") && get(mapRange, "glMapNamedBufferRange") &&
          get(copySub, "glCopyNamedBufferSubData") && get(fence, "glFenceSync") && get(waitSync, "glClientWaitSync") &&
          get(deleteSync, "glDeleteSync") && get(isBuffer, "glIsBuffer")))
      return false;
    unsigned flags = 0x0002 | 0x0040 | 0x0080;  // WRITE | PERSISTENT | COHERENT
    createBuffers(1, &ring);
    storage(ring, SEG * SEGS, nullptr, flags);
    map = (uint8_t *)mapRange(ring, 0, SEG * SEGS, flags);
    ok = map != nullptr;
    return ok;
  }
  // Buffer behind attribute 0 of the bound vertex array, if it has the expected size.
  unsigned currentVbo(int bytes) {
    if (!init()) return 0;
    int id = 0, size = 0;
    getAttribiv(0, 0x889F, &id);
    if (id <= 0 || !isBuffer(id)) return 0;
    bufParam(id, 0x8764, &size);
    return size == bytes ? (unsigned)id : 0;
  }
  void advance() {
    fences[seg] = fence(0x9117, 0);
    seg = (seg + 1) % SEGS;
    used = 0;
    if (fences[seg]) {
      waitSync(fences[seg], 1, 1000000000ull);
      deleteSync(fences[seg]);
      fences[seg] = nullptr;
    }
  }
  // Uploads n pieces; fill(i, dst) writes piece i. Pieces must be smaller than a segment.
  template <class F> void upload(int n, const unsigned *ids, const int *bytes, F &&fill) {
    int a = 0;
    std::vector<size_t> at(n);
    while (a < n) {
      if (used + bytes[a] > SEG) advance();
      int b = a;
      size_t u = used;
      while (b < n && u + bytes[b] <= SEG) { at[b] = seg * SEG + u; u += bytes[b]; b++; }
      pfor(b - a, 1, [&](int i) { fill(a + i, (float *)(map + at[a + i])); });
      for (int i = a; i < b; i++) copySub(ring, ids[i], (intptr_t)at[i], 0, bytes[i]);
      used = u;
      a = b;
    }
  }
  // Only valid with a current context; otherwise the driver frees it with the context.
  void release() {
    if (ok && ring) deleteBuffers(1, &ring);
    *this = GLUpload();
  }
};
